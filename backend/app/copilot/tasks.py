"""Execute explicit chat requests through the existing owner-scoped Workbench."""

import asyncio
import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.copilot.sources import is_development_run
from app.core.member_targets import accessible_target_filter
from app.executors.service import RunService
from app.hosted import is_hosted, personal_case
from app.hosted.cases import save_case
from app.hosted.conversations import owned_conversation
from app.hosted.schemas import SaveCase
from app.models import Target, TargetVersion, TestCase
from app.schemas.workflow import CommitPlan
from app.workbench.trials import PreviewTrial, SuggestTrial, TrialCards
from app.workbench.workflow import WorkflowService

REQUEST = (
    r"(?:(?:请|你|可以|能不能|能否|能|可不可以)*\s*(?:帮我|替我|为我|给我)\s*|请\s*)?"
)
CASE_ID = r"[A-Z][A-Z0-9]{0,15}-(?=[A-Z0-9-]*[0-9])[A-Z0-9-]{2,40}"
CASE_KEY = re.compile(rf"(?<![A-Z0-9-]){CASE_ID}(?![A-Z0-9-])", re.IGNORECASE | re.ASCII)
CURRENT_CASE = (
    r"(?:(?:当前|这[条个]|此)(?:选中(?:的)?)?|(?:已)?选中(?:的)?|所选(?:的)?)(?:测试)?用例"
)
VERSION_ID = r"版本\s*(?:ID\s*|#\s*|编号\s*)?([0-9]{1,10})(?![0-9])"
USE_VERSION = rf"(?:用|在)\s*{VERSION_ID}(?:上|的)?\s*"
RUN_PREFIX = REQUEST + r"(?:我想(?:要)?\s*)?"
RUN_VERB = r"(?:运行(?:测试)?|执行|跑|测试|做)(?:一下|一次|一遍)?"
ENDING = r"\s*(?:吧|可以吗|行吗|好吗|吗)?\s*[？?。！!]*"
RUN_REQUEST = re.compile(
    rf"{RUN_PREFIX}(?:{USE_VERSION})?{RUN_VERB}\s*(?:用例\s*{CASE_ID}|{CASE_ID}|{CURRENT_CASE})"
    rf"\s*(?:{USE_VERSION})?{ENDING}",
    re.IGNORECASE | re.ASCII,
)
DOMAINS = {
    "langgraph_booking": r"场地(?:预约|预订)?|预约(?:场地)?",
    "reference_refund": r"模拟(?:订单(?:与退款)?|退款)|退款|售后",
}
DOMAIN = "(?:" + "|".join(DOMAINS.values()) + ")"
SELECT_TARGET = re.compile(
    rf"{REQUEST}选(?:取|择|定|一下)?\s*{DOMAIN}(?:的|这个)?(?:测试|实验)?(?:对象|Agent)?"
    rf"(?:[，,、。]\s*(?:我想(?:要)?|然后|再|并(?:且)?)\s*"
    rf"(?P<run>{RUN_VERB}\s*(?:一[条个])?(?:测试)?用例"
    rf"(?:\s*{CASE_ID})?))?{ENDING}",
    re.IGNORECASE | re.ASCII,
)
START_RUN = re.compile(
    rf"{RUN_PREFIX}(?:{USE_VERSION})?{RUN_VERB}\s*"
    rf"(?:(?:{DOMAIN})?(?:一[条个])?(?:测试)?用例|{DOMAIN})"
    rf"\s*(?:{USE_VERSION})?{ENDING}"
    rf"|{RUN_PREFIX}(?:运行|执行|跑)(?:一下|一次|一遍)?{ENDING}"
    rf"|{REQUEST}找\s*(?:一[条个])?(?:{DOMAIN})?(?:测试)?用例\s*(?:并|然后){RUN_VERB}{ENDING}",
    re.IGNORECASE | re.ASCII,
)
UUID_TEXT = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
CANCEL_RUN = re.compile(
    rf"{REQUEST}取消\s*(?:当前运行|(?:运行\s*)?({UUID_TEXT})){ENDING}", re.IGNORECASE
)
DISMISS = re.compile(
    rf"(?:取消(?:这次|这个)?任务|算了|不用了|不用啦|先不用|先放一放|换个话题|"
    rf"(?:先|暂|暂时)?(?:别|不|不用|不要)(?:运行|跑|执行|保存|推荐|取消)(?:了|用例)?){ENDING}"
)
CONFIRM_PENDING = re.compile(
    rf"(?:(?:好|好的)[，,\s]*)?(?:"
    rf"(?P<run>确认(?:运行|执行)|就(?:这么|这样)?(?:跑|执行)|开始(?:运行|跑|执行)|跑这条|执行这条)|"
    rf"(?P<save_case>确认保存(?:用例)?|就(?:这么|这样)?保存)|"
    rf"(?P<cancel>确认取消(?:运行)?|就(?:这么|这样)?取消)|(?P<plain>确认|确定)){ENDING}"
)
EXPECTED = (
    r"(?:期望\s*(?:最后一轮\s*)?(?:回复|回答)?|(?:最后一轮\s*)?(?:回复|回答))"
    r'\s*包含\s*[「“"]([^」”"]{0,300})[」”"]'
)
SAVE_REQUEST = re.compile(
    rf"{REQUEST}(?:把|将)(?:这段|当前|本段|这个)(?:自建 Agent )?(?:对话|会话)"
    rf"(?:保存|存|整理)(?:为|成)(?:一个|一条)?(?:测试)?用例(?:[，,]\s*{EXPECTED})?{ENDING}"
)
READ_ONLY = (
    r"怎么|怎样|如何|哪一(?:种|步)|"
    r"不(?:要|用|必|能)?\s*(?:执行|运行|跑|测试|调用|创建|保存)|先别|只看|以外"
)


def intent(question):
    question = re.sub(r"^小狐狸[，,：:\s]*", "", question)
    if SAVE_REQUEST.fullmatch(question):
        return "save_case"
    if re.search(READ_ONLY, question):
        return None
    if RUN_REQUEST.fullmatch(question):
        return "run"
    if re.match(REQUEST + r"(?:建议|推荐|找)", question) and "用例" in question:
        return "suggest"
    if re.match(REQUEST + RUN_VERB, question):
        return "suggest"
    return None


@dataclass(frozen=True)
class TaskRequest:
    kind: str
    goal: str
    adapter: str | None = None
    version_id: int | None = None
    invalid_version: bool = False
    case_key: str | None = None
    current_case: bool = False
    expected: str | None = None
    chat_id: str | None = None
    run_id: str | None = None
    needs_run_command: bool = False
    needs_confirmation: bool = False
    confirmation_id: str | None = None
    plan_id: str | None = None
    plan_request_id: str | None = None
    source_turn: int | None = None
    confirmation_scope: str | None = None
    target_focus: list[str | None] | None = None


def domain(question):
    matches = [name for name, pattern in DOMAINS.items() if re.search(pattern, question)]
    return matches[0] if len(matches) == 1 else None


def task_request(question, pending=None, *, chat_id=None, confirmation_id=None):
    text = re.sub(r"^小狐狸[，,：:\s]*", "", question)
    saved = SAVE_REQUEST.fullmatch(text)
    if saved:
        return TaskRequest("save_case", question, expected=saved[1], chat_id=chat_id)
    if pending and DISMISS.fullmatch(text):
        return TaskRequest("dismiss", question)
    if confirm := CONFIRM_PENDING.fullmatch(text):
        if pending and pending.confirmation_id:
            if pending.kind == confirm.lastgroup and pending.confirmation_id == confirmation_id:
                return replace(pending, needs_confirmation=False)
        elif (
            pending and pending.kind == "run" and pending.needs_run_command
            and not pending.needs_confirmation and confirm.lastgroup in {"run", "plain"}
        ):
            return replace(pending, needs_run_command=False)
        return TaskRequest("confirm_missing", question)
    if pending and pending.confirmation_id:
        pending = None
    cancellation = CANCEL_RUN.fullmatch(text)
    if cancellation:
        return TaskRequest("cancel", question, run_id=cancellation[1])
    if re.search(READ_ONLY + r"|哪里|在哪|入口", text):
        return None
    kind = intent(text)
    selection = SELECT_TARGET.fullmatch(text)
    if selection or START_RUN.fullmatch(text):
        kind = "suggest" if selection and not selection["run"] else "run"
    if kind == "suggest" and not selection and not re.match(REQUEST + r"(?:建议|推荐|找)", text):
        kind = None
    if kind in {"run", "suggest"}:
        keys = {key.upper() for key in CASE_KEY.findall(text)}
        versions = {int(identifier) for identifier in re.findall(VERSION_ID, text, re.I)}
        request = TaskRequest(
            kind,
            question,
            adapter=domain(text),
            version_id=next(iter(versions)) if len(versions) == 1 else None,
            invalid_version=len(versions) > 1 or 0 in versions,
            case_key=next(iter(keys)) if len(keys) == 1 else None,
            current_case=bool(re.search(CURRENT_CASE, text)),
        )
        if (
            kind == "run"
            and pending
            and pending.kind in {"run", "suggest"}
            and not request.adapter
            and request.version_id is None
            and not request.invalid_version
            and not request.current_case
        ):
            return replace(
                pending, kind="run", case_key=request.case_key or pending.case_key,
                needs_run_command=False,
            )
        return request
    if pending is None:
        return None
    if pending.kind == "save_case":
        match = re.fullmatch(rf"{EXPECTED}{ENDING}", text)
        if match:
            return replace(pending, expected=match[1], chat_id=pending.chat_id or chat_id)
        return None
    if pending.kind == "cancel":
        identifier = re.fullmatch(rf"(?:运行编号\s*)?({UUID_TEXT}){ENDING}", text, re.I)
        return replace(pending, run_id=str(UUID(identifier[1]))) if identifier else None
    if pending.kind not in {"run", "suggest"}:
        return None
    target = re.fullmatch(
        rf"(?:就)?\s*(?:用|选(?:择)?|测试对象(?:是|为)?\s*[：:]?)?\s*{DOMAIN}{ENDING}", text
    )
    version = re.fullmatch(rf"(?:用|选)?\s*{VERSION_ID}{ENDING}", text, re.I)
    if not version and not pending.version_id:
        version = re.fullmatch(rf"([0-9]{{1,10}}){ENDING}", text)
    key = re.fullmatch(rf"(?:用|选)?\s*(?:用例\s*)?({CASE_ID}){ENDING}", text, re.I | re.ASCII)
    if target:
        adapter = domain(text)
        if adapter == pending.adapter:
            return pending
        return replace(pending, adapter=adapter, version_id=None, case_key=None, current_case=False)
    if version:
        identifier = int(version[1])
        return replace(pending, version_id=identifier, invalid_version=identifier < 1)
    if key:
        return replace(pending, case_key=key[1].upper(), current_case=False)
    return None


def recent_target(history):
    for item in reversed(history):
        if item.get("scope") != "platform" or DISMISS.fullmatch(item["question"]):
            break
        previous = task_request(item["question"])
        if (
            previous and previous.kind in {"run", "suggest"} and not previous.invalid_version
            and (previous.adapter or previous.version_id)
        ):
            # Reuse only the target from past user messages. Executing a previous case
            # still requires a currently requested case or a case selected for this task.
            return replace(previous, case_key=None, current_case=False)
    return None


def response(kind, summary, *, state="needs_input", **fields):
    return {"kind": kind, "state": state, "summary": summary, "active": False, **fields}


class CopilotTasks:
    def __init__(self, engine, settings):
        self.workflow = WorkflowService(engine, settings)
        self.trials = TrialCards(self.workflow)
        self.engine, self.settings = engine, settings

    def handle(self, owner, request, record, body, remember, check):
        context = record["context"]
        command = request.kind
        if command == "dismiss":
            return response(command, "已结束这次待补充的任务。", state="dismissed"), None
        if command == "confirm_missing":
            return response(
                "dismiss", "这次确认未匹配到待执行的操作，请告诉我想做哪一步。", state="dismissed"
            ), None
        request_id = uuid5(
            NAMESPACE_URL, f"copilot:{record['session_id']}:{body.request_id}:{command}"
        )
        if check:
            check()
        # Every write, including an exact command or a selected candidate, needs a bound proposal.
        if command in {"run", "save_case", "cancel"} and not request.confirmation_id:
            request = replace(request, needs_confirmation=True)
        if command == "run" and request.confirmation_id and not request.needs_confirmation:
            commit = CommitPlan(request_id=request.plan_request_id, plan_id=request.plan_id)
            return asyncio.run(self._commit(owner, commit, remember, check)), None
        if command == "cancel":
            identifier = request.run_id
            if not identifier and context.get("object_kind") == "run":
                identifier = context["object_id"]
            if not identifier:
                return response(command, "请提供要取消的完整运行编号。"), request
            identifier = str(UUID(identifier))
            current_status = self.cancellation_status(owner, identifier)
            if request.needs_confirmation:
                if current_status["state"] in {"cancelled", "failed", "completed"}:
                    return current_status, None
                pending_cancel = replace(
                    request, run_id=identifier, confirmation_id=str(body.request_id)
                )
                return response(
                    command,
                    f"将取消运行 {identifier}。请回复「确认取消」或「暂不取消」。",
                    state="confirm",
                    run_id=identifier,
                ), pending_cancel
            if check:
                check()
            remember({"kind": "cancel", "run_id": identifier})
            RunService(self.engine, self.settings).cancel(owner, identifier)
            return self.cancellation_status(owner, identifier), None
        with Session(self.engine) as db:
            actor = self.trials.workbench._identity(db, owner)
            chat_id = request.chat_id if command == "save_case" else body.hosted_session_id
            pending_chat = (record.get("pending_task") or {}).get("chat_id")
            from_pending = command == "save_case" and (
                chat_id == pending_chat or request.confirmation_id is not None
            )
            chat = (
                owned_conversation(db, owner, str(chat_id))
                if chat_id and (context["page"] == "interactive" or from_pending)
                else None
            )
            if chat_id and chat is None:
                raise AgentError("hosted_chat_not_found", "当前账号下找不到这段对话。", 404)
            if command == "save_case":
                if chat and (not request.expected or not request.expected.strip()):
                    question = "请补充检查项，例如最后一轮回复包含「预约成功」。"
                    return response(command, question), request
                if chat and request.needs_confirmation:
                    if not chat.turns_json or any(
                        turn["status"] != "received" for turn in chat.turns_json
                    ):
                        message = "对话回执还未齐全，可在查证后再交给我保存。"
                        return response(command, message), request
                    expected_text = request.expected.strip()
                    pending_save = replace(
                        request,
                        expected=expected_text,
                        chat_id=str(chat.id),
                        confirmation_id=str(body.request_id),
                        source_turn=len(chat.turns_json),
                    )
                    return response(
                        command,
                        f"将保存这段对话的前 {pending_save.source_turn} 轮，"
                        f"检查末轮回复包含「{expected_text}」。请回复「确认保存」或「暂不保存」。",
                        state="confirm",
                    ), pending_save
                return self._save(
                    owner, request.expected, chat, request_id, remember, check,
                    source_turn=request.source_turn,
                ), None
            cases = self.trials.workbench.visible_cases(db, owner)
            case = None
            if request.case_key:
                case = db.scalar(cases.where(TestCase.case_key == request.case_key))
            elif request.current_case:
                if context.get("object_kind") != "case":
                    return response(command, "请先选中一条开发用例，或告诉我用例编号。"), request
                case = db.scalar(cases.where(TestCase.id == int(context["object_id"])))
            if (request.case_key or request.current_case) and case is None:
                return response(command, "没有找到这条可运行的开发用例，请提供用例编号。"), request
            version_id, blocked = self._select_version(db, actor, request, context, chat, case)
            if blocked:
                return response(command, blocked), request
            case_id = case.id if case else None
            if command == "suggest" and case:
                return response(
                    command,
                    f"已找到开发用例 {case.case_key}。要执行时，请告诉我「运行 {case.case_key}」。",
                    state="suggested",
                    case_id=case_id,
                ), None
        if not case_id:
            suggestions = self.trials.suggest(
                owner, SuggestTrial(version_id=version_id, goal=request.goal[:1200])
            )
            ranked = set(suggestions["recommended"])
            matches = [row for row in suggestions["cases"] if row["id"] in ranked]
            candidates = [
                {"id": row["id"], "key": row["key"], "title": row["title"]}
                for row in (matches or suggestions["cases"])[:3]
            ]
            message = (
                f"已选定{suggestions['name']}（版本 {version_id}）。请选一条开发用例，或回复编号。"
                if candidates
                else f"版本 {version_id} 暂无可推荐的开发用例。请告诉我已有用例编号。"
            )
            state = "suggested" if command == "suggest" and candidates else "needs_input"
            pending = request if request.adapter else replace(request, version_id=version_id)
            return response(command, message, state=state, candidates=candidates), pending
        plan = asyncio.run(
            self._preview(owner, request.goal[:1200], version_id, case_id, request_id)
        )
        if not plan["ready"]:
            return self.blocked_plan(plan), replace(
                request,
                version_id=version_id,
                case_key=case.case_key,
                current_case=False,
                needs_run_command=True,
            )
        pending_run = replace(
            request,
            version_id=version_id,
            case_key=case.case_key,
            current_case=False,
            needs_run_command=True,
        )
        message = (
            f"版本 {version_id} 的用例 {case.case_key}（修订 {case.revision}）已通过预检。"
            "被测模型可能计费，请在预检有效期内回复「确认运行」，也可以回复「暂不运行」。"
        )
        return response(
            command,
            message,
            state="confirm",
            case_id=case_id,
        ), replace(
            pending_run, confirmation_id=str(body.request_id),
            plan_id=plan["plan_id"], plan_request_id=str(request_id),
        )

    def _select_version(self, db, actor, request, context, chat, case):
        if request.invalid_version:
            return None, "请提供一个有效的版本编号。"
        adapter = request.adapter
        if case:
            fixture = case.fixture_json
            case_adapter = {
                "booking-default-v1": "langgraph_booking",
                "refund-reference-v1": "reference_refund",
            }.get(fixture.get("fixture"), fixture.get("adapter_type"))
            if adapter and case_adapter != adapter:
                return None, "这个用例与已选测试对象不一致，请给我该对象的用例编号。"
            adapter = case_adapter
        chosen = request.version_id
        if chosen is None and not request.adapter:
            if chat:
                chosen = chat.target_version_id
            elif context.get("object_kind") == "version":
                chosen = int(context["object_id"])
        if chosen is None and not adapter:
            return None, "请告诉我测试对象，例如场地预约、模拟退款，或直接给我版本编号。"
        if chosen is not None:
            try:
                version, target = self.trials.target(db, actor.id, chosen)
            except AgentError as exc:
                if exc.code != "trial_target_unavailable":
                    raise
                return None, "找不到可访问的这个版本，请核对版本编号。"
            if adapter and target.adapter_type != adapter:
                return None, "所选版本和用例的测试对象不一致，请核对版本编号。"
            return version.id, None
        statement = (
            select(TargetVersion.id, Target.id)
            .join(Target)
            .where(
                accessible_target_filter(actor),
                Target.archived_at.is_(None),
                Target.adapter_type == adapter,
            )
            .order_by(TargetVersion.id.desc())
        )
        if not is_hosted(adapter):
            digest = RunService(self.engine, self.settings, adapter_type=adapter).current_manifest(
                owner=actor.id
            )["config_hash"]
            statement = statement.where(TargetVersion.config_hash == digest)
        matches = db.execute(statement).all()
        if not matches:
            return None, "找不到与你的用例匹配的可运行版本。请在对象与版本中核对版本编号。"
        if len({target_id for _, target_id in matches}) > 1:
            return None, "有多个对象可运行这条用例，请告诉我使用哪个版本编号。"
        return matches[0][0], None

    def _save(self, owner, expected, chat, request_id, remember, check, *, source_turn=None):
        if not chat:
            return response(
                "save_case", "请打开要保存的自建 Agent 对话，再告诉我最后一轮回复应包含什么。"
            )
        turns = chat.turns_json[:source_turn]
        if not turns or (source_turn and len(turns) != source_turn) or any(
            turn["status"] != "received" for turn in turns
        ):
            return response("save_case", "这段对话还有回执待核对，确认结果后我才能保存用例。")
        if check:
            check()
        remember(
            {
                "kind": "save_case",
                "request_id": str(request_id),
                "source": {"session_id": chat.id, "turn": len(turns)},
            }
        )
        row = save_case(
            self.engine,
            self.settings,
            owner,
            SaveCase(
                request_id=request_id,
                version_id=chat.target_version_id,
                title=turns[0]["user"][:90],
                turns=[turn["user"] for turn in turns],
                assertions=[{"type": "reply_literals", "contains": [expected.strip()]}],
                source_session_id=chat.id,
                source_turn=len(turns),
            ),
        )
        return self.saved(row["id"], row["case_key"])

    @staticmethod
    def saved(identifier, case_key):
        return response(
            "save_case",
            f"已保存个人用例 {case_key}。最后一轮会检查指定内容。",
            state="saved",
            case_id=identifier,
        )

    def saved_status(self, owner, operation, created_at):
        case_key = "HA-" + UUID(operation["request_id"]).hex.upper()
        with Session(self.engine) as db:
            row = db.scalar(select(TestCase).where(TestCase.case_key == case_key))
            if (
                row
                and personal_case(row, owner)
                and row.fixture_json.get("origin_conversation") == operation["source"]
            ):
                return self.saved(row.id, case_key)
        if (datetime.now(UTC) - datetime.fromisoformat(created_at)).total_seconds() < 60:
            return {
                **response("save_case", "正在核对用例的保存回执。", state="checking"),
                "active": True,
            }
        return response(
            "save_case", f"保存结果待核对，请在开发用例库查找 {case_key}。", state="unknown"
        )

    def cancellation_status(self, owner, identifier):
        run = RunService(self.engine, self.settings).read(owner, identifier)
        if not is_development_run(run["manifest"]):
            raise AgentError("copilot_protected_dataset", "助手仅处理开发集运行。", 403)
        status = run["status"]
        messages = {
            "cancelled": "这次运行已取消，取消前的证据可以继续查看。",
            "cancelling": "正在取消这次运行，请查看运行状态。",
            "failed": "这次运行已经失败，可查看停止前的证据。",
            "completed": "这次运行已经结束，可查看保存的结果。",
        }
        return response(
            "cancel",
            messages.get(status, "取消回执待核对，请查看原运行。"),
            state=status if status in messages else "unknown",
            run_id=identifier,
        )

    async def _preview(self, owner, goal, version_id, case_id, request_id):
        return await self.trials.preview(
            owner,
            PreviewTrial(
                request_id=request_id,
                version_id=version_id,
                goal=goal,
                case_ids=[case_id],
            ),
            chat_request=True,
        )
    @staticmethod
    def blocked_plan(plan):
        checks = [row["label"] for row in plan["checks"] if row["id"] in plan["blockers"]]
        return response(
            "run", "预检未通过，请检查" + "、".join(checks or plan["blockers"]) + "。",
            state="blocked",
        )

    async def _commit(self, owner, commit, remember, check):
        if check:
            check()
        remember({"kind": "run", **commit.model_dump(mode="json")})
        await self.workflow.commit(owner, commit, trial_approved=True, authorize=check)
        return self.run_status(owner, commit)

    def run_status(self, owner, commit):
        try:
            run = self.trials.result(owner, commit.request_id, chat_plan=commit.plan_id)
        except AgentError as exc:
            if exc.code != "run_not_found":
                raise
            state = self.workflow.resolve_trial(owner, commit)["state"]
            if state == "created":
                run = self.trials.result(owner, commit.request_id, chat_plan=commit.plan_id)
            elif state == "expired":
                return response("run", "原预检已过期，未创建运行。", state="blocked")
            else:
                return {
                    **response("run", "正在核对这次运行的创建回执。", state="checking"),
                    "active": True,
                }
        waiting = any(item["status"] == "waiting_input" for item in run["items"])
        status = "waiting_input" if waiting else run["status"]
        if status == "completed" and any(item["status"] == "error" for item in run["items"]):
            status = "error"
        summary = {
            "queued": "运行已创建，正在等待执行器。",
            "running": "执行器正在运行用例，我会在这里更新结果。",
            "waiting_input": "测试已暂停，等待业务操作确认。请打开运行证据核对当前请求。",
            "cancelling": "运行正在取消，可查看已保存的证据。",
            "cancelled": "运行已取消，可查看取消前保留的证据。",
            "failed": "运行已停止，请打开证据核对失败或未知结果。",
            "error": "运行已结束，执行过程发生错误。请查看原运行证据。",
            "completed": "运行已结束，可打开证据查看各条断言。",
        }.get(status, "运行已创建，可以打开证据查看当前状态。")
        if status in {"error", "failed"} and any(
            item["code"] == "model_budget_exhausted" for item in run["items"]
        ):
            summary = "有模型请求受运行预算或用量上限拦截。打开原运行证据核对发生在哪一步。"
        return {
            **response("run", summary, state=status, run_id=run["id"], items=run["items"]),
            "active": not run["terminal"],
        }
