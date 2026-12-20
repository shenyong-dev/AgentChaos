"""Explicit human calibration and independent judge API; no model labels accepted as human."""

from functools import lru_cache
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.security import HTTPBasicCredentials
from redis import Redis
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.api.booking import get_booking_engine, security
from app.api.calibration_runs import RunBatchRequest, preview_run
from app.api.calibration_templates import (
    TemplateRequest,
    create_from_template,
    list_batches,
    templates,
)
from app.core.config import get_settings
from app.judging.assistant import DEFAULT_RUBRIC, assistant_authorization
from app.judging.assistant.executions import AssistantExecutionService
from app.judging.budget import (
    LOCAL_BATCH_CAP,
    dev_open_judge,
    local_batch_scope,
)
from app.judging.budget import authorization as judge_authorization
from app.judging.engine import manifest as judge_manifest
from app.judging.executions import ExecutionJudgeService
from app.judging.service import JudgeService, load_dataset
from app.schemas.common import Envelope, ErrorEnvelope
from app.schemas.judging import (
    ApproveLocalBatch,
    DisagreementReview,
    ExecutionJudgeRequest,
    ExecutionJudgeReview,
    HumanLabel,
    RequestID,
    RunAssistantJudgeRequest,
    SealLabels,
)

router = APIRouter(
    prefix="/api/v1/judging",
    tags=["semantic-judging"],
    responses={s: {"model": ErrorEnvelope} for s in (400, 401, 403, 404, 409, 429, 503)},
)


@lru_cache
def get_judge_service():
    s = get_settings()
    return JudgeService(
        get_booking_engine(),
        Redis.from_url(s.redis_url, socket_timeout=15),
        s,
        dataset_task="T17B",
    )


Service = Annotated[JudgeService, Depends(get_judge_service)]


def identity(
    request: Request,
    service: Service,
    credentials: Annotated[HTTPBasicCredentials | None, Depends(security)],
):
    if credentials is None:
        if not request.cookies and not request.headers.get("x-ac-origin"):
            raise AgentError("judge_authentication_required", "请登录评价或审核账号。", 401)
        from app.auth.service import browser_identity

        return browser_identity(request)
    return service.authenticate(credentials.username, credentials.password)


Identity = Annotated[int, Depends(identity)]


@router.get("/access")
def access(request: Request, user: Identity, service: Service) -> Envelope[dict]:
    with Session(service.engine) as s:
        account = service.role(s, user)
        value = {
            "username": account.username,
            "role": account.role,
            "judge_enabled": (
                service.settings.judge_allow_paid_model_calls or dev_open_judge(service.settings)
            ),
        }
    try:
        assistant_authorization(service.settings)
        if not service.settings.deepseek_api_key.get_secret_value():
            raise AgentError("model_key_missing", "AI裁判的模型密钥尚未配置。", 503)
    except AgentError as exc:
        value.update(assistant_enabled=False, assistant_reason=exc.message)
    else:
        value.update(assistant_enabled=True, assistant_reason=None)
    return Envelope(data=value, request_id=request.state.request_id)


@router.get("/rubric")
def default_rubric(request: Request, user: Identity) -> Envelope[list]:
    return Envelope(data=DEFAULT_RUBRIC, request_id=request.state.request_id)


@router.get("/runs/{run_id}/assistant-summary")
def run_assistant_summary(
    run_id: UUID, request: Request, user: Identity, service: Service,
    rubric_hash: Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")] = None,
) -> Envelope[dict]:
    evaluator = AssistantExecutionService(service.engine, service.redis, service.settings)
    return Envelope(
        data=evaluator.run_assistant_summary(
            user, run_id, rubric_hash=rubric_hash, include_latest_job=True,
        ),
        request_id=request.state.request_id,
    )


@router.post("/runs/{run_id}/assistant-evaluate")
def run_assistant_evaluate(
    run_id: UUID,
    body: RunAssistantJudgeRequest,
    request: Request,
    user: Identity,
    service: Service,
) -> Envelope[dict]:
    evaluator = AssistantExecutionService(service.engine, service.redis, service.settings)
    return Envelope(
        data=evaluator.evaluate_run_assistant(user, run_id, body),
        request_id=request.state.request_id,
    )


@router.post("/runs/{run_id}/assistant-evaluate/async", status_code=202)
def run_assistant_evaluate_async(
    run_id: UUID,
    body: RunAssistantJudgeRequest,
    request: Request,
    user: Identity,
    service: Service,
) -> Envelope[dict]:
    evaluator = AssistantExecutionService(service.engine, service.redis, service.settings)
    return Envelope(
        data=evaluator.start_async_batch(user, run_id, body),
        request_id=request.state.request_id,
    )


@router.get("/runs/{run_id}/assistant-jobs/{job_id}")
def run_assistant_job_status(
    run_id: UUID,
    job_id: UUID,
    request: Request,
    user: Identity,
    service: Service,
) -> Envelope[dict]:
    evaluator = AssistantExecutionService(service.engine, service.redis, service.settings)
    return Envelope(
        data=evaluator.get_async_batch(user, run_id, job_id),
        request_id=request.state.request_id,
    )


@router.get("/calibration-runs/{run_id}")
def preview_run_samples(
    run_id: UUID, request: Request, user: Identity, service: Service,
    cursor: Annotated[int, Query(ge=0)] = 0,
) -> Envelope[dict]:
    with Session(service.engine) as session:
        service.role(session, user, "operator")
        data = preview_run(session, service.settings, user, run_id, cursor)
    return Envelope(data=data, request_id=request.state.request_id)


@router.post("/calibration-runs", status_code=201)
def create_run_batch(
    body: RunBatchRequest, request: Request, user: Identity, service: Service
) -> Envelope[dict]:
    return Envelope(
        data=create_from_template(service, user, body), request_id=request.state.request_id
    )


@router.get("/calibration-templates")
def preview_templates(request: Request, user: Identity, service: Service) -> Envelope[dict]:
    with Session(service.engine) as session:
        service.role(session, user, "operator")
    catalog = templates()
    catalog["scientific"] = {
        **load_dataset("T12"), "preflight_notice": service.scientific_preflight()
    }
    return Envelope(data=catalog, request_id=request.state.request_id)


@router.post("/calibration-templates", status_code=201)
def create_template_batch(
    body: TemplateRequest, request: Request, user: Identity, service: Service
) -> Envelope[dict]:
    return Envelope(
        data=create_from_template(service, user, body), request_id=request.state.request_id
    )


@router.get("/calibrations")
def page(request: Request, user: Identity, service: Service) -> Envelope[list]:
    return Envelope(data=list_batches(service, user), request_id=request.state.request_id)


@router.get("/executions/{execution}")
def execution_read(
    execution: UUID, request: Request, user: Identity, service: Service
) -> Envelope[dict]:
    reader = ExecutionJudgeService(service.engine, service.redis, service.settings)
    return Envelope(data=reader.read(user, execution), request_id=request.state.request_id)


@router.post("/executions/{execution}")
def execution_evaluate(
    execution: UUID, body: ExecutionJudgeRequest, request: Request, user: Identity, service: Service
) -> Envelope[dict]:
    evaluator_class = (
        AssistantExecutionService if body.mode == "assistant" else ExecutionJudgeService
    )
    evaluator = evaluator_class(service.engine, service.redis, service.settings)
    return Envelope(
        data=evaluator.evaluate(user, execution, body), request_id=request.state.request_id
    )


@router.post("/executions/{execution}/review")
def execution_review(
    execution: UUID, body: ExecutionJudgeReview, request: Request, user: Identity, service: Service
) -> Envelope[dict]:
    evaluator = ExecutionJudgeService(service.engine, service.redis, service.settings)
    with Session(service.engine) as session:
        JudgeService.role(session, user, "reviewer")
    if any(
        row.get("judge_mode") == "assistant" and row["result_hash"] == body.ai_result_hash
        for row in evaluator.read(user, execution)["items"]
    ):
        raise AgentError(
            "judge_review_requires_calibration", "此复核表适用于科研校准结果，请切换评判模式。", 409
        )
    return Envelope(
        data=evaluator.review(user, execution, body), request_id=request.state.request_id
    )


@router.post("/calibrations", status_code=201)
def create(body: RequestID, request: Request, user: Identity, service: Service) -> Envelope[dict]:
    return Envelope(data=service.create(user, body), request_id=request.state.request_id)


def _attach_local_approval_hint(service: JudgeService, user: int, data: dict) -> dict:
    access = data.get("evaluation_access")
    seal = data.get("seal")
    frozen = data.get("frozen") or {}
    schema = (frozen.get("dataset") or {}).get("schema_version", "")
    if (
        not isinstance(access, dict)
        or access.get("allowed")
        or access.get("code") != "judge_task_authorization"
        or not seal
        or data.get("owner_id") != user
        or data.get("results")
        or not schema.startswith("T17B")
        or frozen.get("mode") != "real_provider"
        or not local_batch_scope(service.settings)
        or not service.settings.deepseek_api_key.get_secret_value()
    ):
        return data
    try:
        with Session(service.engine) as session:
            service.role(session, user, "operator")
        judge_authorization(service.settings, schema, local_approval=True)
    except AgentError:
        return data
    if not service._protocol_compatible(frozen.get("manifest"), judge_manifest(service.settings)):
        return data
    access["can_approve_local"] = True
    access["local_cap_microusd"] = LOCAL_BATCH_CAP
    return data


@router.get("/calibrations/{batch}")
def read(batch: UUID, request: Request, user: Identity, service: Service) -> Envelope[dict]:
    data = _attach_local_approval_hint(service, user, service.read(user, batch))
    return Envelope(data=data, request_id=request.state.request_id)


@router.post("/calibrations/{batch}/local-approval")
def approve_local_batch(
    batch: UUID,
    body: ApproveLocalBatch,
    request: Request,
    user: Identity,
    service: Service,
) -> Envelope[dict]:
    if not local_batch_scope(service.settings):
        raise AgentError("judge_local_only", "仅限本机开发环境授权。", 403)
    if body.cap_microusd != LOCAL_BATCH_CAP:
        raise AgentError("judge_cap_changed", "本批上限已变化，请刷新后核对。", 409)
    current = service.read(user, batch)
    if (current["seal"] or {}).get("labels_hash") != body.labels_hash:
        raise AgentError("judge_approval_mismatch", "封存标签不匹配，请刷新后核对。", 409)
    access = _attach_local_approval_hint(service, user, current)["evaluation_access"]
    if not access.get("can_approve_local"):
        if current["owner_id"] == user and (access.get("authorization") or {}).get(
            "scope"
        ) == "local_batch":
            return Envelope(data=current, request_id=request.state.request_id)
        raise AgentError("judge_local_unavailable", "此批次不满足本机授权条件。", 403)
    service.approve_local_batch(user, batch, body.labels_hash)
    data = _attach_local_approval_hint(service, user, service.read(user, batch))
    return Envelope(data=data, request_id=request.state.request_id)


@router.post("/calibrations/{batch}/samples/{sample}/label")
def label(
    batch: UUID, sample: str, body: HumanLabel, request: Request, user: Identity, service: Service
) -> Envelope[dict]:
    return Envelope(
        data=service.label(user, batch, sample, body), request_id=request.state.request_id
    )


@router.post("/calibrations/{batch}/seal")
def seal(
    batch: UUID, body: SealLabels, request: Request, user: Identity, service: Service
) -> Envelope[dict]:
    return Envelope(data=service.seal(user, batch, body), request_id=request.state.request_id)


@router.post("/calibrations/{batch}/samples/{sample}/evaluate")
def evaluate(
    batch: UUID, sample: str, body: RequestID, request: Request, user: Identity, service: Service
) -> Envelope[dict]:
    return Envelope(
        data=service.evaluate(user, batch, sample, body), request_id=request.state.request_id
    )


@router.post("/calibrations/{batch}/samples/{sample}/review")
def review(
    batch: UUID,
    sample: str,
    body: DisagreementReview,
    request: Request,
    user: Identity,
    service: Service,
) -> Envelope[dict]:
    return Envelope(
        data=service.review(user, batch, sample, body), request_id=request.state.request_id
    )
