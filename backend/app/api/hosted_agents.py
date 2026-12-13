"""Personal model connection, version, chat and private case endpoints."""

from functools import lru_cache
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.api.booking import get_booking_engine
from app.api.cases import case_identity
from app.core.config import get_settings
from app.executors.service import RunService
from app.hosted import is_hosted
from app.hosted.cases import save_case
from app.hosted.conversations import HostedConversations, conversation_view, owned_conversation
from app.hosted.schemas import (
    ConnectionChange,
    PublishVersion,
    QuickTestVersion,
    RevokeConnection,
    SaveCase,
    SendTurn,
)
from app.hosted.service import HostedService, actor
from app.schemas.common import Envelope

router = APIRouter(prefix="/api/v1/hosted-agents", tags=["hosted-agents"])
Identity = Annotated[int, Depends(case_identity)]


@lru_cache
def get_hosted_service():
    return HostedService(get_booking_engine(), get_settings())


Service = Annotated[HostedService, Depends(get_hosted_service)]


def envelope(request, data):
    return Envelope(data=data, request_id=request.state.request_id)


@router.get("")
def overview(request: Request, owner: Identity, service: Service):
    return envelope(request, service.overview(owner))


@router.put("/connection")
def connect(body: ConnectionChange, request: Request, owner: Identity, service: Service):
    return envelope(request, service.connect(owner, body))


@router.post("/connection/revoke")
def revoke(body: RevokeConnection, request: Request, owner: Identity, service: Service):
    return envelope(request, service.revoke(owner, body))


@router.get("/versions/{identifier}")
def version(identifier: int, request: Request, owner: Identity, service: Service):
    return envelope(request, service.detail(owner, identifier))


@router.post("/versions")
def publish(body: PublishVersion, request: Request, owner: Identity, service: Service):
    return envelope(request, service.publish(owner, body))


@router.delete("/targets/{target_id}")
def archive_target(target_id: int, request: Request, owner: Identity, service: Service):
    return envelope(request, service.archive_target(owner, target_id))


@router.post("/quick-test")
def quick_test(body: QuickTestVersion, request: Request, owner: Identity, service: Service):
    return envelope(request, service.quick_test(owner, body))


@router.get("/chats")
def histories(request: Request, owner: Identity, service: Service):
    chats = HostedConversations(service.engine, service.settings)
    return envelope(request, chats.history(owner))


@router.get("/chats/{identifier}")
def chat(identifier: UUID, request: Request, owner: Identity, service: Service):
    chats = HostedConversations(service.engine, service.settings)
    return envelope(request, chats.read(owner, str(identifier)))


@router.post("/turns")
def send(body: SendTurn, request: Request, owner: Identity, service: Service):
    chats = HostedConversations(service.engine, service.settings)
    return envelope(request, chats.send(owner, body))


@router.post("/cases")
def case(body: SaveCase, request: Request, owner: Identity, service: Service):
    return envelope(request, save_case(service.engine, service.settings, owner, body))


@router.get("/runs/{run_id}/executions/{execution_id}/receipt")
def run_receipt(
    run_id: UUID, execution_id: UUID, request: Request, owner: Identity, service: Service
):
    run = RunService(service.engine, service.settings).read(owner, run_id)
    item = next((e for e in run["executions"] if e["execution_id"] == str(execution_id)), None)
    if not item or not is_hosted(run["manifest"].get("adapter_type")):
        raise AgentError("hosted_receipt_not_found", "找不到此个人模型回执。", 404)
    with Session(service.engine) as db:
        actor(db, owner)
        row = owned_conversation(db, owner, item["session_id"], batch=True)
        return envelope(request, conversation_view(row) if row else None)
