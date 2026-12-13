"""LLM-assisted natural task intent recognition with strict human-in-the-loop confirmation."""

import json
import re
from typing import Literal
from uuid import UUID

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agents.json_output import parse_json_object
from app.copilot import public_search
from app.copilot.tasks import CASE_KEY, READ_ONLY, VERSION_ID, TaskRequest

TASK_CUE = re.compile(
    r"(?:运行|执行|跑一[下次遍个条]|跑[这那]?[个条]|测一[下测次]|试跑|测试一[下次]|过一遍|验一[下遍]|"
    r"推荐|挑[一几]?[条个]|找[一几]?[条个].{0,12}用例|"
    r"(?:保存|存|整理)[成为]?.{0,12}用例|"
    r"取消.{0,12}运行|停掉|中止运行|停止运行)",
    re.I,
)
EXPLANATORY_ONLY = re.compile(
    READ_ONLY + r"|为什么|为何|为啥|失败在哪|证据在哪|哪里|在哪|入口|测什么|什么意思|介绍一下"
)
UUID_RE = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$", re.I)

INTENT_SYSTEM_PROMPT = (
    "你是 AgentChaos 测试助手的任务意图识别器。只判断用户当前发言是否在交办平台测试任务，"
    "不要编造对象、版本、用例编号或运行编号。"
    "支持的 intent：none（普通问答/排查/了解功能）、suggest（推荐或查找开发用例）、"
    "run（发起一次开发运行）、save_case（把当前自建 Agent 对话保存为个人用例）、"
    "cancel（取消本人某次开发运行）、dismiss（结束或放弃当前待补充任务）。"
    "如果用户只是询问原理、排查失败原因、查看证据或不确定要不要执行，一律返回 intent=none。"
    "只有在明确交办任务时才给 confidence=high；信息含糊或只是提问时给 confidence=low。"
    "adapter 仅可为 null、langgraph_booking（场地预约）或 reference_refund（模拟退款）。"
    "只输出严格 JSON 对象，包含字段：intent, adapter, version_id, case_key, "
    "current_case, expected_contains, run_id, confidence。"
)


class TaskIntentDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent: Literal["none", "suggest", "run", "save_case", "cancel", "dismiss"]
    adapter: Literal["langgraph_booking", "reference_refund"] | None = None
    version_id: int | None = Field(default=None, ge=1, le=2_147_483_647)
    case_key: str | None = Field(default=None, max_length=60)
    current_case: bool = False
    expected_contains: str | None = Field(default=None, max_length=300)
    run_id: str | None = Field(default=None, max_length=36)
    confidence: Literal["high", "low"] = "low"


def looks_like_task_request(question: str, pending: TaskRequest | None) -> bool:
    text = re.sub(r"^小狐狸[，,：:\s]*", "", question.strip())
    if not text or len(text) > 500:
        return False
    if EXPLANATORY_ONLY.search(text) or public_search.CAPABILITY_INTRO.fullmatch(text):
        return False
    if pending and pending.kind == "save_case" and re.match(
        r"(?:期望|回复|回答|末轮|最后一轮)", text
    ):
        return True
    return bool(TASK_CUE.search(text))


def build_intent_messages(question: str, context: dict, pending: TaskRequest | None):
    payload = {
        "question": question[:500],
        "page": context.get("page"),
        "selected": {
            "kind": context.get("object_kind"),
            "id": context.get("object_id"),
        }
        if context.get("object_kind")
        else None,
        "pending_task": {
            "kind": pending.kind,
            "adapter": pending.adapter,
            "version_id": pending.version_id,
            "case_key": pending.case_key,
        } if pending else None,
    }
    return [
        SystemMessage(INTENT_SYSTEM_PROMPT),
        HumanMessage(json.dumps(payload, ensure_ascii=False)),
    ]


def decision_to_request(
    decision: TaskIntentDecision,
    question: str,
    pending: TaskRequest | None,
    *,
    chat_id: str | None = None,
) -> TaskRequest | None:
    if decision.intent == "none" or decision.confidence != "high":
        return None
    if decision.intent == "dismiss":
        return TaskRequest("dismiss", question) if pending else None

    case_key = None
    if decision.case_key:
        found = CASE_KEY.search(decision.case_key.strip())
        if found and found[0].upper() in {key.upper() for key in CASE_KEY.findall(question)}:
            case_key = found.group(0).upper()

    run_id = None
    if (
        decision.run_id and UUID_RE.fullmatch(decision.run_id.strip())
        and decision.run_id.strip().casefold() in question.casefold()
    ):
        run_id = str(UUID(decision.run_id.strip()))

    expected = decision.expected_contains.strip() if decision.expected_contains else None
    if expected and expected not in question:
        expected = None

    if decision.intent == "save_case":
        prior_chat = pending.chat_id if pending and pending.kind == "save_case" else None
        base_chat = prior_chat or chat_id
        return TaskRequest(
            "save_case",
            question,
            expected=expected or (pending.expected if prior_chat else None),
            chat_id=base_chat,
            needs_confirmation=True,
        )

    if decision.intent == "cancel":
        return TaskRequest(
            "cancel",
            question,
            run_id=run_id,
            needs_confirmation=True,
        )

    # suggest or run
    base = pending if pending and pending.kind in {"run", "suggest"} else None
    adapter = decision.adapter
    versions = {int(value) for value in re.findall(VERSION_ID, question, re.I)}
    version_id = next(iter(versions)) if len(versions) == 1 else None
    current_case = bool(decision.current_case)
    if base and not adapter and version_id is None:
        adapter = base.adapter
        version_id = base.version_id
    if base and not case_key and not current_case:
        case_key = base.case_key
    return TaskRequest(
        decision.intent,
        question,
        adapter=adapter,
        version_id=version_id,
        invalid_version=len(versions) > 1 or 0 in versions,
        case_key=case_key,
        current_case=current_case,
        needs_confirmation=(decision.intent == "run"),
    )


def parse_intent_response(
    raw_content: str,
    question: str,
    pending: TaskRequest | None,
    *,
    chat_id: str | None = None,
) -> TaskRequest | None:
    try:
        parsed = parse_json_object(raw_content, strict_keys=True)
        decision = TaskIntentDecision.model_validate(parsed)
    except (ValidationError, ValueError):
        return None
    return decision_to_request(decision, question, pending, chat_id=chat_id)
