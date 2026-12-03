import logging
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app import __version__
from app.agents.errors import AgentError
from app.api.admin import router as admin_router
from app.api.agent import router as agent_router
from app.api.auth import router as auth_router
from app.api.booking import router as booking_router
from app.api.cases import router as cases_router
from app.api.copilot import router as copilot_router
from app.api.datasets import router as datasets_router
from app.api.evaluation import router as evaluation_router
from app.api.evidence import router as evidence_router
from app.api.external_agents import router as external_agents_router
from app.api.faults import router as faults_router
from app.api.guidance import router as guidance_router
from app.api.hosted_agents import router as hosted_agents_router
from app.api.interactive import router as interactive_router
from app.api.judging import router as judging_router
from app.api.metamorphic import router as metamorphic_router
from app.api.reductions import router as reductions_router
from app.api.refund_interactive import router as refund_interactive_router
from app.api.reports import router as reports_router
from app.api.routes import router
from app.api.runs import router as runs_router
from app.api.workbench import router as workbench_router
from app.core.config import get_settings
from app.evidence.streaming import SSESendDeadlineMiddleware
from app.services.booking import BookingError

logger = logging.getLogger("agentchaos")


def create_app() -> FastAPI:
    app = FastAPI(
        title="AgentChaos API",
        version=__version__,
        description="预约Agent、持久批量执行、故障注入、只读证据与独立规则断言。",
    )
    app.include_router(judging_router)
    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(datasets_router)
    app.include_router(workbench_router)
    app.include_router(external_agents_router)
    app.include_router(hosted_agents_router)
    app.include_router(reports_router)
    app.include_router(reductions_router)
    app.include_router(interactive_router)
    app.include_router(refund_interactive_router)
    app.include_router(guidance_router)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        supplied = request.headers.get("x-request-id", "")
        try:
            request_id = str(UUID(supplied))
        except ValueError:
            request_id = str(uuid4())
        request.state.request_id = request_id
        try:
            response = await call_next(request)
        except Exception:
            # Keep credentials/driver details out of both the response and routine logs.
            logger.error("Unhandled request failure; request_id=%s", request_id)
            response = JSONResponse(
                status_code=500,
                content={
                    "error": {"code": "internal_error", "message": "服务内部错误。", "details": []},
                    "request_id": request_id,
                },
            )
        response.headers["X-Request-ID"] = request_id
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": f"http_{exc.status_code}",
                    "message": "请求的资源不可用。",
                    "details": [],
                },
                "request_id": request.state.request_id,
            },
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Do not echo rejected inputs, which can contain credentials or user data.
        details = [
            {"location": list(error["loc"]), "type": error["type"]} for error in exc.errors()
        ]
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "请求参数不符合契约。",
                    "details": details,
                },
                "request_id": request.state.request_id,
            },
        )

    @app.exception_handler(BookingError)
    async def booking_error(request: Request, exc: BookingError):
        detail = {"retryable": exc.retryable, "commit_state": exc.commit_state}
        if exc.request_key is not None:
            detail["request_key"] = str(exc.request_key)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {"code": exc.code, "message": exc.message, "details": [detail]},
                "request_id": request.state.request_id,
            },
            headers={"WWW-Authenticate": "Basic"} if exc.status_code == 401 else None,
        )

    app.include_router(router)
    app.include_router(booking_router)
    app.include_router(agent_router)
    app.include_router(runs_router)
    app.include_router(evidence_router)
    app.include_router(faults_router)
    app.include_router(evaluation_router)
    app.include_router(metamorphic_router)
    app.include_router(cases_router)
    app.include_router(copilot_router)

    @app.exception_handler(AgentError)
    async def agent_error(request: Request, exc: AgentError):
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {"code": exc.code, "message": exc.message, "details": []},
                "request_id": request.state.request_id,
            },
        )

    app.add_middleware(SSESendDeadlineMiddleware, timeout=get_settings().sse_send_timeout_seconds)
    return app


app = create_app()
