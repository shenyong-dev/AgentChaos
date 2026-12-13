"""Independent T17E cap using the existing durable reservation/settlement protocol."""

from app.agents.errors import AgentError
from app.core.cloud import authorized as cloud_authorized
from app.core.cloud import root_key
from app.core.config import PROJECT_ROOT
from app.core.model_routing import (
    dev_budget_microusd,
    dev_ledger_key,
    dev_open_access,
    ensure_dev_ledger,
    resolve_role_model,
    valid_model_name,
)
from app.interactive.budget import LOCAL_RESERVE as CLOUD_RESERVE
from app.interactive.budget import InteractionBudget

AUTHORIZATION = "T17E-20261104-copilot-1"
CALL_LIMIT = 60
SESSION_CALL_LIMIT = 12
TURN_CALL_LIMIT = 6
SESSION_LIMIT = 100_000
COPILOT_CONTEXT_BYTES = 65_536

# Only request counts are uncapped. Original global/session money reservations
# and unknown usage remain binding; this script never initializes a ledger.
LOCAL_RESERVE = """
local cap=tonumber(redis.call('HGET',KEYS[1],'limit') or '0')
local requested=tonumber(ARGV[3])
if cap<=0 or requested<=0 or redis.call('HGET',KEYS[1],'protocol_overrun') then return -1 end
for i=1,3 do
 for _,field in ipairs({'charged_estimate','held_upper','calls_started','token_upper'}) do
  if tonumber(redis.call('HGET',KEYS[i],field) or '0')<0 then return -1 end
 end
end
local upper=tonumber(ARGV[1]); local tokens=tonumber(ARGV[2])
local function used(key)
 return tonumber(redis.call('HGET',key,'charged_estimate') or '0')+
        tonumber(redis.call('HGET',key,'held_upper') or '0')
end
if used(KEYS[1])+upper>math.min(cap,requested) or
   used(KEYS[2])+upper>tonumber(ARGV[4]) then return 0 end
for i=1,3 do
 redis.call('HINCRBY',KEYS[i],'held_upper',upper)
 redis.call('HINCRBY',KEYS[i],'calls_started',1)
 redis.call('HINCRBY',KEYS[i],'token_upper',tokens)
end
redis.call('HSET',KEYS[4],'state','reserved','upper',upper,'tokens',tokens)
return 1
"""


def unlimited_calls(settings):
    return not dev_open_copilot(settings) and (
        (
        settings.app_env == "development" and settings.copilot_local_unlimited_calls
        ) or cloud_authorized(settings, "copilot")
    )


def _explicit_copilot_authorized(settings):
    return settings.copilot_allow_paid_model_calls and (
        cloud_authorized(settings, "copilot")
        or (
            settings.copilot_budget_authorization_id == AUTHORIZATION
            and 0 < settings.copilot_budget_usd <= 1
        )
    )


def dev_open_copilot(settings):
    return dev_open_access(settings) and not _explicit_copilot_authorized(settings)


def authorized(settings):
    return (
        (_explicit_copilot_authorized(settings) or dev_open_access(settings))
        and valid_model_name(resolve_role_model(settings, "copilot"))
        and settings.model_timeout_seconds <= 120
        and 1 <= settings.copilot_max_output_tokens <= 4096
    )


class CopilotBudget(InteractionBudget):
    def __init__(self, redis, settings, session_id, *, directory=None):
        self.redis, self.settings = redis, settings
        self.dev_open = dev_open_copilot(settings)
        self.key = (
            dev_ledger_key("copilot")
            if self.dev_open
            else root_key(settings, "copilot")
            or f"ac:t17e:budget:{settings.copilot_budget_authorization_id}:copilot"
        )
        self.session_key = self.key + ":session:" + str(session_id)
        self.calls_key = self.session_key + ":calls"
        self.directory = directory or PROJECT_ROOT / ".local/t17e/budget-tickets" / str(session_id)

    def amount(self):
        if self.dev_open:
            return dev_budget_microusd(self.settings)
        if cloud_authorized(self.settings, "copilot"):
            return -1
        return int(self.settings.copilot_budget_usd * 1_000_000)

    def session_cap(self):
        return self.amount() if self.dev_open else SESSION_LIMIT

    def reserve(self, prompt_bytes, max_output):
        from uuid import uuid4

        from app.agents.budget import peak_estimate_microusd
        from app.executors.budget import RESERVE

        if not authorized(self.settings):
            raise AgentError("copilot_not_authorized", "助手调用开关或独立预算尚未启用。", 403)
        if not (
            0 <= prompt_bytes <= COPILOT_CONTEXT_BYTES
            and 1 <= max_output <= self.settings.copilot_max_output_tokens
        ):
            raise AgentError("copilot_input_limit", "助手请求超过上下文或输出上限。", 400)
        if self.dev_open and not ensure_dev_ledger(self.redis, self.settings, "copilot"):
            raise AgentError("copilot_budget_unavailable", "开发账本缺少有效上限。", 503)
        tokens = prompt_bytes * 2 + 8192
        ticket = {
            "call_id": str(uuid4()),
            "input_token_upper": tokens,
            "max_output_tokens": max_output,
            "upper_microusd": peak_estimate_microusd(tokens, max_output),
        }
        ticket["key"] = self.calls_key + ":" + ticket["call_id"]
        result = self.redis.eval(
            CLOUD_RESERVE
            if (not self.dev_open and cloud_authorized(self.settings, "copilot"))
            else LOCAL_RESERVE
            if unlimited_calls(self.settings)
            else RESERVE,
            4,
            *self.keys(ticket),
            ticket["upper_microusd"],
            tokens + max_output,
            self.amount(),
            self.session_cap(),
            SESSION_CALL_LIMIT,
            1_000_000,
            CALL_LIMIT,
        )
        if result != 1:
            raise AgentError(
                "copilot_budget_unavailable", "助手账本缺失或金额/请求额度已到，未调用模型。", 429
            )
        try:
            self.record(ticket, "reserved")
        except OSError:
            self.unknown(ticket)
            raise AgentError(
                "copilot_ticket_unavailable", "调用票据无法保存，未发送请求，预留保留。", 503
            ) from None
        return ticket
