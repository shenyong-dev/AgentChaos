"""Assistant advice, owned chat receipts and explicitly requested platform test tasks."""

from functools import lru_cache
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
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
    if service.settings.copilot_official_references_enabled and getattr(
        request.state, "browser_session", False
    ):
        data["official_references"] = list(official_references.TOPICS.values())
    return Envelope(data=data, request_id=request.state.request_id)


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


@router.get("/sessions/{session_id}/messages/{request_id}")
def receipt(
    session_id: UUID, request_id: UUID, request: Request, owner: Identity, service: Service
) -> Envelope[dict]:
    return Envelope(
        data=service.read_turn(owner, binding(request, owner), session_id, request_id),
        request_id=request.state.request_id,
    )
