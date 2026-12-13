"""Assistant advice, owned chat receipts and explicitly requested platform test tasks."""

import asyncio
import json
from functools import lru_cache
from threading import BoundedSemaphore
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from redis import Redis

from app.agents.errors import AgentError
from app.api.booking import get_booking_engine
from app.api.cases import case_identity
from app.copilot import official_references
from app.copilot.service import CopilotService
from app.core.config import get_settings
from app.schemas.common import Envelope, ErrorEnvelope
from app.schemas.copilot import (
    CopilotAsk,
    CopilotCreate,
    ExecutionAnalysisRequest,
    OfficialReferenceRequest,
)

router = APIRouter(
    prefix="/api/v1/copilot",
    tags=["platform-copilot"],
    responses={code: {"model": ErrorEnvelope} for code in (400, 401, 403, 404, 409, 429, 503, 504)},
)
_stream_slots = BoundedSemaphore(8)


@lru_cache
def get_copilot_service():
    settings = get_settings()
    return CopilotService(
        get_booking_engine(), Redis.from_url(settings.redis_url, socket_timeout=5), settings
    )


Service = Annotated[CopilotService, Depends(get_copilot_service)]
Identity = Annotated[int, Depends(case_identity)]


def binding(request, owner):
    from app.auth.service import digest, get_session_service

    return (
        digest(get_session_service().cookie(request))
        if getattr(request.state, "browser_session", False)
        else f"basic:{owner}"
    )


def check_browser_session(request):
    if getattr(request.state, "browser_session", False):
        from app.auth.service import get_session_service

        get_session_service().resolve(request, touch=False)


@router.get("/access")
def access(request: Request, owner: Identity, service: Service) -> Envelope[dict]:
    data = service.access(owner)
    if (
        service.settings.copilot_official_references_enabled
        and getattr(request.state, "browser_session", False)
        and getattr(request.state, "browser_role", None) != "user"
    ):
        data["official_references"] = list(official_references.TOPICS.values())
    return Envelope(data=data, request_id=request.state.request_id)


@router.get("/alerts")
def proactive_alerts(request: Request, owner: Identity, service: Service) -> Envelope[dict]:
    return Envelope(
        data=service.proactive_alerts(owner),
        request_id=request.state.request_id,
    )


@router.post("/official-references")
def lookup_official_reference(
    body: OfficialReferenceRequest, request: Request, owner: Identity, service: Service
) -> Envelope[dict]:
    if not service.settings.copilot_official_references_enabled:
        raise AgentError("copilot_official_disabled", "当前入口未启用官方资料查询。", 503)
    if not getattr(request.state, "browser_session", False) or body.page in {"judging", "semantic"}:
        raise AgentError("copilot_official_forbidden", "当前页面无法查询外部资料。", 403)
    if body.topic not in official_references.TOPICS:
        raise AgentError("copilot_official_topic_unknown", "请从列表选择公开资料主题。", 400)
    cooldown = f"{service.prefix}:official-reference:{owner}"
    if not service.redis.set(cooldown, "1", nx=True, ex=4):
        raise AgentError("copilot_official_busy", "查询太频繁，请稍等再试。", 429)
    result = official_references.lookup(body.topic)
    check_browser_session(request)
    return Envelope(data=result, request_id=request.state.request_id)


@router.get("/runs/{run_id}/executions/{execution_id}/analysis")
def analysis_context(
    run_id: UUID, execution_id: UUID, request: Request, owner: Identity, service: Service
) -> Envelope[dict]:
    return Envelope(
        data=service.execution_analysis(owner, binding(request, owner), run_id, execution_id),
        request_id=request.state.request_id,
    )


@router.post("/runs/{run_id}/executions/{execution_id}/analysis")
def analyze_execution(
    run_id: UUID,
    execution_id: UUID,
    body: ExecutionAnalysisRequest,
    request: Request,
    owner: Identity,
    service: Service,
) -> Envelope[dict]:
    return Envelope(
        data=service.execution_analysis(
            owner,
            binding(request, owner),
            run_id,
            execution_id,
            expected_hash=body.evidence_hash,
            check=lambda: check_browser_session(request),
        ),
        request_id=request.state.request_id,
    )


@router.get("/sessions")
def list_sessions(
    request: Request,
    owner: Identity,
    service: Service,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> Envelope[dict]:
    return Envelope(
        data=service.list_sessions(owner, limit=limit),
        request_id=request.state.request_id,
    )


@router.post("/sessions", status_code=201)
def create(
    body: CopilotCreate, request: Request, owner: Identity, service: Service
) -> Envelope[dict]:
    return Envelope(
        data=service.create(owner, binding(request, owner), body),
        request_id=request.state.request_id,
    )


@router.get("/sessions/{session_id}")
def read(session_id: UUID, request: Request, owner: Identity, service: Service) -> Envelope[dict]:
    return Envelope(
        data=service.read_discussion(owner, binding(request, owner), session_id),
        request_id=request.state.request_id,
    )


@router.post("/sessions/{session_id}/messages")
def ask(
    session_id: UUID, body: CopilotAsk, request: Request, owner: Identity, service: Service
) -> Envelope[dict]:
    return Envelope(
        data=service.ask(
            owner,
            binding(request, owner),
            session_id,
            body,
            check=lambda: check_browser_session(request),
        ),
        request_id=request.state.request_id,
    )


@router.post(
    "/sessions/{session_id}/messages/stream",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
)
async def ask_stream(
    session_id: UUID, body: CopilotAsk, request: Request, owner: Identity, service: Service
) -> StreamingResponse:
    binding_id = binding(request, owner)
    req_id = request.state.request_id
    await run_in_threadpool(
        service.load, owner, binding_id, session_id, discussion=body.context is not None
    )
    if not _stream_slots.acquire(blocking=False):
        raise AgentError("copilot_stream_busy", "小狐狸正在处理较多问题，请稍后发送。", 429)

    loop = asyncio.get_running_loop()
    events = asyncio.Queue(maxsize=32)
    detached = False

    def enqueue(event_type, payload):
        if detached:
            return
        if events.full():
            if event_type not in ("done", "error"):
                return
            events.get_nowait()
        events.put_nowait((event_type, payload))

    def emit(event_type, payload):
        if not loop.is_closed():
            loop.call_soon_threadsafe(enqueue, event_type, payload)

    def worker():
        try:
            turn = service.ask(
                owner,
                binding_id,
                session_id,
                body,
                check=lambda: check_browser_session(request),
                progress=emit,
            )
            emit("done", {"data": turn, "request_id": req_id})
        except AgentError as exc:
            emit("error", {"code": exc.code, "message": exc.message, "status": exc.status_code})
        except Exception:
            emit("error", {
                "code": "copilot_stream_error",
                "message": "助手暂不可用，请保留原请求并核对回执。",
                "status": 503,
            })
        finally:
            _stream_slots.release()

    # A disconnected browser stops receiving progress. An accepted turn keeps its receipt.
    try:
        loop.run_in_executor(None, worker)
    except RuntimeError:
        _stream_slots.release()
        raise AgentError(
            "copilot_stream_busy", "小狐狸暂时无法接收问题，请稍后发送。", 503
        ) from None

    async def stream_events():
        nonlocal detached
        try:
            while True:
                try:
                    event_type, payload = await asyncio.wait_for(events.get(), timeout=5)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                serialized = json.dumps(payload, ensure_ascii=False, default=str)
                yield f"event: {event_type}\ndata: {serialized}\n\n"
                if event_type in ("done", "error"):
                    return
        finally:
            detached = True

    return StreamingResponse(
        stream_events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/sessions/{session_id}/messages/{request_id}")
def receipt(
    session_id: UUID, request_id: UUID, request: Request, owner: Identity, service: Service
) -> Envelope[dict]:
    return Envelope(
        data=service.read_turn(owner, binding(request, owner), session_id, request_id),
        request_id=request.state.request_id,
    )
