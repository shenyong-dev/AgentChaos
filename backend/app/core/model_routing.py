"""Tiered model routing, endpoint checks and unified local-dev budget helpers (S01/A02)."""

import re
from ipaddress import IPv4Address, ip_address
from socket import inet_aton
from urllib.parse import urlparse

DEFAULT_MODEL = "deepseek-flash"
DEV_OPEN_AUTHORIZATION = "DEV-OPEN-LOCAL"
MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}$")
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})

ROLE_PREFIXES = {
    "agent": "agent",
    "case_generator": "casegen",
    "judge": "judge",
    "copilot": "copilot",
}
ROLE_TIERS = {
    "agent": "fast",
    "copilot": "fast",
    "case_generator": "reasoning",
    "judge": "reasoning",
}
INIT_DEV_LEDGER = """
if redis.call('EXISTS',KEYS[1])==0 then
 redis.call('HSET',KEYS[1],'limit',ARGV[1])
 return 1
end
local limit=tonumber(redis.call('HGET',KEYS[1],'limit') or '0')
return limit and limit>0 and 1 or 0
"""


def valid_model_name(name: str | None) -> bool:
    return isinstance(name, str) and bool(MODEL_NAME_RE.fullmatch(name.strip()))


def normalize_base_url(value: str, *, app_env: str = "development") -> str:
    raw = value.strip().rstrip("/")
    parsed = urlparse(raw)
    if (
        not raw
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw)
        or any(ch in raw for ch in "\\?#")
        or parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Model base URL must be a clean http(s) URL without credentials or query.")
    port = parsed.port  # Validate the port before giving the URL to the SDK.
    if port == 0:
        raise ValueError("Model base URL port must be positive.")
    host = parsed.hostname.lower().rstrip(".")
    if app_env == "production":
        if parsed.scheme != "https":
            raise ValueError("Production model base URL must use HTTPS.")
        try:
            address = ip_address(host)
        except ValueError:
            try:
                address = IPv4Address(inet_aton(host))
            except OSError:
                address = None
        if (
            host in LOOPBACK_HOSTS
            or host.endswith(".localhost")
            or address is not None and (not address.is_global or address.is_multicast)
        ):
            raise ValueError(
                "Production model base URL must not target local or private addresses."
            )
    return raw


def is_deepseek_base_url(base_url: str) -> bool:
    return (urlparse(base_url).hostname or "").lower().rstrip(".") == "api.deepseek.com"


def model_provider_label(base_url: str) -> str:
    return "DeepSeek 官方 API" if is_deepseek_base_url(base_url) else "OpenAI 兼容 API"


def _route(settings, role: str) -> tuple[str, str]:
    if role not in ROLE_PREFIXES:
        raise ValueError(f"Unsupported role: {role}")
    prefix = ROLE_PREFIXES[role]
    field = f"{prefix}_model"
    tier = ROLE_TIERS[role]
    raw = str(getattr(settings, field, "") or "").strip()
    fast = str(getattr(settings, "model_fast", "") or "").strip()
    reasoning = str(getattr(settings, "model_reasoning", "") or "").strip()
    if raw == "auto:fast":
        return "fast", fast or DEFAULT_MODEL
    if raw == "auto:reasoning":
        return "reasoning", reasoning or DEFAULT_MODEL
    tier_model = fast if tier == "fast" else reasoning
    if raw in ("", "auto") or field not in getattr(settings, "model_fields_set", ()) and tier_model:
        return tier, tier_model or DEFAULT_MODEL
    return tier, raw


def resolve_role_model(settings, role: str) -> str:
    return _route(settings, role)[1]


def resolve_role_config(settings, role: str) -> dict:
    tier, model = _route(settings, role)
    prefix = ROLE_PREFIXES[role]
    return {
        "role": role,
        "tier": tier,
        "model": model,
        "thinking": getattr(settings, f"{prefix}_thinking"),
        "max_output_tokens": getattr(settings, f"{prefix}_max_output_tokens"),
        "base_url": settings.deepseek_base_url,
        "max_retries": settings.model_max_retries,
    }


def dev_open_access(settings) -> bool:
    """Unified local-development opt-in with finite ledger cap; inert in production/cloud."""
    return bool(
        settings.app_env == "development"
        and not settings.cloud_deployment_id
        and settings.dev_open_model_access
        and int(settings.dev_budget_usd * 1_000_000) > 0
    )


def dev_budget_microusd(settings) -> int:
    return int(settings.dev_budget_usd * 1_000_000) if dev_open_access(settings) else 0


def dev_ledger_key(role: str) -> str:
    if role not in ROLE_PREFIXES:
        raise ValueError(f"Unsupported role: {role}")
    return f"ac:dev-open:budget:{role}"


def ensure_dev_ledger(redis, settings, role: str) -> bool:
    """Atomically initialize the isolated dev-open ledger once; never resets existing spend."""
    if not dev_open_access(settings):
        return False
    cap = dev_budget_microusd(settings)
    if cap <= 0:
        return False
    return redis.eval(INIT_DEV_LEDGER, 1, dev_ledger_key(role), cap) == 1
