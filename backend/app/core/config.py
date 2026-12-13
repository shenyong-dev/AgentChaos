from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

from app.core.model_routing import normalize_base_url

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    app_env: Literal["development", "test", "production"] = "development"
    external_agent_registry_path: str = ""
    external_agent_web_policy_path: str = ""
    external_agent_calls_enabled: bool = False
    external_agent_self_service_key: SecretStr = SecretStr("")
    hosted_model_encryption_key: SecretStr = SecretStr("")
    cloud_deployment_id: str = Field(default="", pattern=r"^$|^[0-9a-f]{32}$")
    cloud_approval_sha256: str = Field(default="", pattern=r"^$|^[0-9a-f]{64}$")
    cloud_open_model_budget: bool = False
    session_idle_seconds: int = Field(default=1800, ge=60, le=3600)
    session_absolute_seconds: int = Field(default=28800, ge=3600, le=86400)
    login_geoip_db_path: str = ".local/geoip/dbip-city-lite.mmdb"
    mysql_host: str = "127.0.0.1"
    mysql_port: int = Field(default=13306, ge=1, le=65535)
    mysql_database: str = "agentchaos"
    mysql_user: str = "agentchaos"
    mysql_password: SecretStr = SecretStr("")
    demo_seed_password: SecretStr = SecretStr("")
    redis_host: str = "127.0.0.1"
    redis_port: int = Field(default=16379, ge=1, le=65535)
    redis_db: int = Field(default=0, ge=0, le=15)
    redis_password: SecretStr = SecretStr("")
    dependency_timeout_seconds: int = Field(default=2, ge=1, le=10)
    deepseek_api_key: SecretStr = SecretStr("")
    deepseek_base_url: str = "https://api.deepseek.com"
    model_fast: str = ""
    model_reasoning: str = ""
    agent_model: str = "deepseek-flash"
    casegen_model: str = "deepseek-flash"
    judge_model: str = "deepseek-flash"
    agent_thinking: Literal["enabled", "disabled"] = "disabled"
    agent_tool_policy: Literal["baseline", "single_call_v1"] = "baseline"
    casegen_thinking: Literal["enabled", "disabled"] = "disabled"
    judge_thinking: Literal["enabled", "disabled"] = "disabled"
    model_timeout_seconds: int = Field(default=30, ge=1, le=300)
    model_max_retries: int = Field(default=1, ge=0, le=3)
    agent_max_output_tokens: int = Field(default=1024, ge=1)
    casegen_max_output_tokens: int = Field(default=2048, ge=1)
    judge_max_output_tokens: int = Field(default=1024, ge=1)
    copilot_model: str = "deepseek-flash"
    copilot_thinking: Literal["enabled", "disabled"] = "disabled"
    copilot_max_output_tokens: int = Field(default=1536, ge=1, le=4096)
    copilot_allow_paid_model_calls: bool = False
    copilot_official_references_enabled: bool = False
    copilot_web_search_provider: Literal["auto", "bing_rss"] = "auto"
    copilot_web_search_api_key: SecretStr = SecretStr("")
    copilot_local_unlimited_calls: bool = False
    copilot_budget_authorization_id: str = ""
    copilot_budget_usd: float = Field(default=0, ge=0, le=1, allow_inf_nan=False)
    # Unified local development opt-in with finite USD ledger cap; inert in production/cloud.
    dev_open_model_access: bool = False
    dev_budget_usd: float = Field(default=5.0, ge=0, le=100, allow_inf_nan=False)
    allow_paid_model_calls: bool = False
    interactive_local_unlimited: bool = False
    model_budget_authorization_id: str = ""
    agent_budget_usd: float = Field(default=0, ge=0, allow_inf_nan=False)
    casegen_budget_usd: float = Field(default=0, ge=0, allow_inf_nan=False)
    casegen_allow_paid_model_calls: bool = False
    casegen_budget_authorization_id: str = ""
    casegen_budget_unlimited: bool = False
    judge_budget_usd: float = Field(default=0, ge=0, allow_inf_nan=False)
    judge_allow_paid_model_calls: bool = False
    judge_budget_authorization_id: str = ""
    judge_budget_unlimited: bool = False
    run_concurrency: int = Field(default=1, ge=1, le=5)
    executor_allow_paid_model_calls: bool = False
    executor_budget_authorization_id: str = ""
    executor_agent_budget_usd: float = Field(default=0, ge=0, le=1, allow_inf_nan=False)
    executor_agent_budget_unlimited: bool = False
    executor_queue: str = "agentchaos"
    executor_namespace: str = "ac:t05"
    executor_lease_seconds: int = Field(default=45, ge=10, le=120)
    sse_max_seconds: int = Field(default=30, ge=5, le=60)
    sse_send_timeout_seconds: float = Field(default=5, ge=0.01, le=30)
    sse_max_backlog: int = Field(default=1000, ge=100, le=10000)

    @model_validator(mode="after")
    def _validate_model_endpoint(self) -> "Settings":
        self.deepseek_base_url = normalize_base_url(self.deepseek_base_url, app_env=self.app_env)
        return self

    @property
    def mysql_url(self) -> URL:
        return URL.create(
            "mysql+pymysql",
            username=self.mysql_user,
            password=self.mysql_password.get_secret_value(),
            host=self.mysql_host,
            port=self.mysql_port,
            database=self.mysql_database,
            query={"charset": "utf8mb4"},
        )

    @property
    def redis_url(self) -> str:
        password = self.redis_password.get_secret_value()
        auth = f":{quote(password, safe='')}@" if password else ""
        return f"redis://{auth}{self.redis_host}:{self.redis_port}/{self.redis_db}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
