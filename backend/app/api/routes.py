from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from app import __version__
from app.cases.budget import casegen_policy
from app.copilot.budget import dev_open_copilot
from app.core.config import Settings, get_settings
from app.core.model_probe import historical_observation
from app.core.model_routing import (
    dev_open_access,
    model_provider_label,
    resolve_role_config,
)
from app.executors.budget import executor_policy
from app.interactive.budget import authorized as interactive_authorized
from app.interactive.budget import dev_open_interactive
from app.interactive.budget import limits as interactive_limits
from app.judging.budget import dev_open_judge
from app.schemas.common import Envelope
from app.schemas.health import HealthReport, ModelRoleConfig, PublicConfig
from app.schemas.readiness import ReadinessReport
from app.services.health import collect_health
from app.services.readiness import collect_readiness

router = APIRouter(prefix="/api/v1")
SettingsDependency = Annotated[Settings, Depends(get_settings)]


@router.get("/health/live", tags=["health"])
def liveness(request: Request) -> Envelope[dict[str, str]]:
    return Envelope(
        data={"status": "alive", "version": __version__}, request_id=request.state.request_id
    )


@router.get(
    "/health",
    response_model=Envelope[HealthReport],
    tags=["health"],
    responses={503: {"model": Envelope[HealthReport], "description": "依赖未就绪"}},
)
async def health(
    request: Request, response: Response, settings: SettingsDependency
) -> Envelope[HealthReport]:
    report = await collect_health(settings)
    if report.status == "degraded":
        response.status_code = 503
    return Envelope(data=report, request_id=request.state.request_id)


@router.get("/system/readiness", response_model=Envelope[ReadinessReport], tags=["system"])
async def readiness(request: Request, settings: SettingsDependency) -> Envelope[ReadinessReport]:
    return Envelope(data=await collect_readiness(settings), request_id=request.state.request_id)


@router.get("/system/config", response_model=Envelope[PublicConfig], tags=["system"])
def public_config(request: Request, settings: SettingsDependency) -> Envelope[PublicConfig]:
    exec_policy = executor_policy(settings)
    cg_policy = casegen_policy(settings)
    dev_open = dev_open_access(settings)
    judge_dev = dev_open_judge(settings)
    amounts = {
        "agent": (
            settings.dev_budget_usd if dev_open_interactive(settings) else settings.agent_budget_usd
        ),
        "case_generator": (
            settings.dev_budget_usd if cg_policy["dev_open"] else settings.casegen_budget_usd
        ),
        "judge": settings.dev_budget_usd if judge_dev else settings.judge_budget_usd,
        "copilot": (
            settings.dev_budget_usd if dev_open_copilot(settings) else settings.copilot_budget_usd
        ),
    }
    roles = []
    for role, amount in amounts.items():
        config = resolve_role_config(settings, role)
        roles.append(ModelRoleConfig(
            role=role, tier=config["tier"], model=config["model"],
            thinking=config["thinking"], max_output_tokens=config["max_output_tokens"],
            budget_usd=amount,
        ))
    return Envelope(
        data=PublicConfig(
            app_version=__version__,
            environment=settings.app_env,
            model_provider=model_provider_label(settings.deepseek_base_url),
            model_key_configured=bool(settings.deepseek_api_key.get_secret_value()),
            model_connectivity="historically_verified"
            if historical_observation(settings)
            else "not_probed",
            paid_calls_enabled=settings.allow_paid_model_calls or interactive_authorized(settings),
            interactive_budget_unlimited=interactive_limits(settings)["local_unlimited"],
            run_concurrency=settings.run_concurrency,
            executor_paid_calls_enabled=exec_policy["enabled"],
            executor_agent_budget_usd=(
                settings.dev_budget_usd
                if exec_policy["dev_open"]
                else settings.executor_agent_budget_usd
            ),
            executor_agent_budget_unlimited=exec_policy["unlimited"],
            casegen_paid_calls_enabled=cg_policy["enabled"],
            judge_paid_calls_enabled=(
                settings.judge_allow_paid_model_calls or judge_dev
            ),
            judge_budget_unlimited=settings.judge_budget_unlimited and not judge_dev,
            casegen_budget_unlimited=cg_policy["limit_microusd"] < 0,
            dev_open_model_access=dev_open,
            model_max_retries=settings.model_max_retries,
            roles=roles,
        ),
        request_id=request.state.request_id,
    )
