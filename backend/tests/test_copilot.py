"""Real owned SQL/Redis boundaries and explicitly synthetic model controls."""

import json
import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from pydantic import SecretStr, ValidationError
from redis import Redis
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.agents.versions import register_version
from app.api.copilot import get_copilot_service
from app.copilot import public_search, tasks
from app.copilot.budget import AUTHORIZATION, CopilotBudget
from app.copilot.service import CopilotService
from app.copilot.sources import SourceTools, clean
from app.core.config import PROJECT_ROOT, Settings
from app.db.seeds import seed_database
from app.executors.service import RunService
from app.guidance.service import catalog
from app.main import create_app
from app.models import CopilotSessionRecord, TestCase, TestExecution
from app.schemas.copilot import CopilotAsk, CopilotContext, CopilotCreate
from app.schemas.runs import CreateRun


def context(page="workspace", kind=None, identifier=None, **extra):
    return {
        "page": page,
        "catalog_hash": catalog()[1],
        "object_kind": kind,
        "object_id": str(identifier) if identifier else None,
        **extra,
    }


def set_discussion_history(lab, session_id, entries):
    with Session(lab["engine"]) as db, db.begin():
        db.get(CopilotSessionRecord, session_id).history_json = entries


def test_case_question_preloads_actual_turns_and_uses_visible_navigation(lab):
    from app.workbench.service import WorkbenchService

    original = WorkbenchService(lab["engine"], lab["settings"]).case(1, lab["case"])

    class DirectGateway:
        def invoke(self, messages, tools, **kwargs):
            # A model can answer immediately; it need not spend a request discovering turns.
            payload = json.loads(messages[-1].content)
            selected = next(s for s in payload["source"] if s["tool"] == "read_selection")
            value = selected["content"]
            assert value["turns_complete"] is True
            assert value["evidence_kind"] == "case_specification"
            assert value["analysis_scope"]["actual_execution_observed"] is False
            assert value["analysis_scope"]["execution_authorization"] is False
            assert value["assertion_inventory"]["count"] == len(original["guidance"]["assertions"])
            assert [t["user"] for t in value["turns"]] == [
                t["user"] for t in original["guidance"]["turns"]
            ]
            assert "智能体会收到什么" in value["locations"]["turns"]
            assert selected["action_id"] == "case.read"
            assert {a["id"]: a["label"] for a in payload["navigation"]}["case.read"] == (
                "查看所选用例说明"
            )
            return AIMessage(
                json.dumps(
                    {
                        "facts": [
                            {"text": "用例第1轮是待测输入。", "citations": [selected["source_id"]]}
                        ],
                        "possible_causes": [],
                        "missing_evidence": [],
                        "next_steps": [
                            {
                                "text": "点击 case.read 核对第1轮。",
                                "citations": [selected["source_id"]],
                            }
                        ],
                        "action_ids": ["case.read"],
                        "certainty": "limited",
                    },
                    ensure_ascii=False,
                )
            ), {"call_id": str(uuid4()), "status": "completed"}

    service = CopilotService(
        lab["engine"], lab["redis"], lab["settings"], gateway_factory=lambda _: DirectGateway()
    )
    created = create(lab, context("library", "case", lab["case"]), service=service)
    result = ask(service, created, "证据在哪")
    assert result["status"] == "completed" and len(result["calls"]) == 1
    assert result["answer"]["next_steps"][0]["text"] == "点击 查看所选用例说明 核对第1轮。"


def test_case_context_keeps_structured_turns_when_large_and_redacts_secrets(lab, monkeypatch):
    from copy import deepcopy

    from app.workbench.service import WorkbenchService

    tools = SourceTools(
        lab["engine"],
        lab["settings"],
        1,
        CopilotContext.model_validate(context("library", "case", lab["case"])),
    )
    value = deepcopy(WorkbenchService(lab["engine"], lab["settings"]).case(1, lab["case"]))
    value["guidance"]["turns"] = [
        {"number": i + 1, "user": "password=secret-control " + "多轮原文" * 3000} for i in range(8)
    ]
    monkeypatch.setattr(WorkbenchService, "case", lambda *args: value)
    source = tools.read_selection()
    content = source["content"]
    assert content["kind"] == "case" and content["turns"]
    assert content["turns_complete"] is False and content["total_turns"] == 8
    assert content["turns"][0]["truncated"] is True
    assert "secret-control" not in json.dumps(source)
    assert len(json.dumps(content, ensure_ascii=False).encode()) <= 16000


def test_case_read_rechecks_revision_access_after_context_creation(lab, monkeypatch):
    from app.workbench.service import WorkbenchService

    tools = SourceTools(
        lab["engine"],
        lab["settings"],
        1,
        CopilotContext.model_validate(context("library", "case", lab["case"])),
    )

    def denied(*args):
        raise AgentError("case_not_found", "已不再是可浏览开发用例", 404)

    monkeypatch.setattr(WorkbenchService, "case", denied)
    with pytest.raises(AgentError, match="已不再是"):
        tools.read_selection()
    assert not tools.sources


def test_case_inventory_retains_scope_when_optional_details_and_check_list_are_large(
    lab, monkeypatch
):
    from copy import deepcopy

    from app.workbench.service import WorkbenchService

    tools = SourceTools(
        lab["engine"],
        lab["settings"],
        1,
        CopilotContext.model_validate(context("library", "case", lab["case"])),
    )
    value = deepcopy(WorkbenchService(lab["engine"], lab["settings"]).case(1, lab["case"]))
    value["guidance"]["assertions"] = [
        {
            "type": "synthetic_" + str(index),
            "title": "机械检查",
            "meaning": "机械有界检查" * 200,
            "parameters": {"type": "synthetic"},
        }
        for index in range(24)
    ]
    value["guidance"]["prerequisites"] = {"synthetic": "长前提" * 4000}
    value["guidance"]["expected"] = {"synthetic": "长预期" * 4000}
    value["guidance"]["turns"] = [{"number": index + 1, "user": "原文" * 800} for index in range(8)]
    monkeypatch.setattr(WorkbenchService, "case", lambda *args: value)
    selected = tools.read_selection()["content"]
    assert selected["kind"] == "case" and selected["turns"]
    assert selected["evidence_kind"] == "case_specification"
    assert selected["assertion_inventory"]["count"] == 24
    assert len(selected["assertion_inventory"]["types"]) == 16
    assert selected["assertion_inventory"]["types_complete"] is False
    assert selected["assertion_inventory"]["details_complete"] is False
    assert (
        selected["assertion_inventory"]["scope"]
        == "current_case_declarations_not_all_business_rules"
    )
    assert selected["assertions"]["truncated"] is True
    assert len(json.dumps(selected, ensure_ascii=False).encode()) <= 16000


def test_minimal_context_rejects_urls_shell_arbitrary_files_and_comparison_without_selection():
    for change in (
        {"path": "C:/secret"},
        {"url": "https://untrusted.invalid"},
        {"command": "confirm"},
        {"comparison_run_id": str(uuid4())},
        {"object_kind": "sample", "object_id": "secret"},
    ):
        with pytest.raises(ValidationError):
            CopilotContext.model_validate({**context(), **change})


def test_new_question_pack_frozen_separately_from_prompt():
    import hashlib

    pack = (PROJECT_ROOT / "docs/fixtures/T17E/acceptance-questions.json").read_bytes()
    authorization = json.loads(
        (PROJECT_ROOT / "docs/fixtures/T17E/authorization.json").read_bytes()
    )
    assert hashlib.sha256(pack).hexdigest() == authorization["question_pack_sha256"]
    assert len(json.loads(pack)["questions"]) == 24
    prompt = (PROJECT_ROOT / "backend/app/copilot/prompt.txt").read_text(encoding="utf-8")
    assert "E001" not in prompt and "acceptance-questions" not in prompt


def test_question_secrets_removed_before_model_and_receipts():
    settings = Settings().model_copy(
        update={"deepseek_api_key": SecretStr("sk-owned-synthetic-secret-control")}
    )
    value = clean(
        {
            "question": (
                "password=do-not-send-this-secret Bearer abc123 "
                "sk-owned-synthetic-secret-control redis://private:pwd@127.0.0.1/0 "
                "C:\\private\\config.env"
            ),
            "password": "also-secret",
        },
        settings,
    )
    result = json.dumps(value)
    assert all(
        v not in result
        for v in [
            "do-not-send-this-secret",
            "abc123",
            "sk-owned-synthetic-secret-control",
            "also-secret",
            "private:pwd",
            "private\\\\config",
        ]
    )


@pytest.fixture(scope="module")
def lab():
    if os.getenv("AC_INTEGRATION") != "1":
        pytest.skip("AC_INTEGRATION=1 uses owned real MySQL and Redis")
    from test_database import TEST_PASSWORD, disposable_database, migrate
    from test_executor import add_case

    with disposable_database("T17E") as engine:
        migrate(engine)
        seed_database(engine, TEST_PASSWORD)
        settings = Settings().model_copy(
            update={
                "mysql_database": engine.url.database,
                "executor_namespace": "ac:t17e:test:" + uuid4().hex,
                "deepseek_api_key": SecretStr(""),
                "copilot_allow_paid_model_calls": False,
                "copilot_local_unlimited_calls": False,
                "copilot_web_search_provider": "auto",
                "copilot_web_search_api_key": SecretStr(""),
            }
        )
        case = add_case(engine)
        runtime = RunService(engine, settings)
        version = register_version(engine, runtime.current_manifest())
        run = runtime.create(
            1,
            CreateRun(
                request_id=uuid4(),
                target_version_id=version,
                case_revision_ids=[case],
                repetitions=1,
                seed=1771,
                budgets={"agent_microusd": 0},
            ),
        )
        with Session(engine) as db:
            execution = db.scalar(select(TestExecution.execution_uuid))
        redis = Redis.from_url(settings.redis_url)
        service = CopilotService(engine, redis, settings)
        yield {
            "engine": engine,
            "settings": settings,
            "redis": redis,
            "service": service,
            "case": case,
            "version": version,
            "run": run,
            "execution": execution,
            "password": TEST_PASSWORD,
        }
        # Only this module's uniquely bound assistant namespace is eligible for cleanup.
        keys = list(redis.scan_iter(service.prefix + ":*"))
        if keys:
            redis.delete(*keys)
        redis.close()


def create(lab, values=None, *, service=None, owner=1, binding="test-browser"):
    service = service or lab["service"]
    return service.create(
        owner, binding, CopilotCreate(request_id=uuid4(), **(values or context()))
    )


class SyntheticGateway:
    def __init__(self, mode="normal"):
        self.mode, self.calls = mode, 0
        self.requests = []

    def invoke(self, messages, tools, **kwargs):
        from langchain_core.messages import messages_to_dict

        self.requests.append(json.dumps(messages_to_dict(messages), ensure_ascii=False))
        self.calls += 1
        call = {
            "call_id": str(uuid4()),
            "role": "copilot",
            "model_requested": "synthetic-control",
            "status": "completed",
            "usage": {"input_tokens": 0, "output_tokens": 0},
            "estimated_peak_microusd": 0,
        }
        if self.mode == "failure":
            raise AgentError("model_timeout", "供应商超时控制", 504)
        if self.mode in ("forbidden", "bad_arguments"):
            return AIMessage(
                "",
                tool_calls=[
                    {
                        "name": "execute_booking" if self.mode == "forbidden" else "read_guide",
                        "args": {} if self.mode == "forbidden" else {"path": "secret"},
                        "id": "fake-call-" + str(self.calls),
                    }
                ],
            ), call
        if self.calls == 1:
            name = next(
                (
                    v["function"]["name"]
                    for v in tools
                    if v["function"]["name"] == "read_run_evidence"
                ),
                "read_guide",
            )
            return AIMessage(
                "", tool_calls=[{"name": name, "args": {}, "id": "fake-call-" + str(self.calls)}]
            ), call
        source = json.loads(messages[-1].content)
        ref = "nonexistent" if self.mode == "forged" else source["source_id"]
        answer = {
            "facts": [{"text": "这是明确的离线控制，不代表真实模型效果。", "citations": [ref]}],
            "possible_causes": [],
            "missing_evidence": ["缺SQL不等于0笔预约。"],
            "next_steps": [],
            "action_ids": ["run.confirm"] if self.mode == "bad_action" else [],
            "certainty": "insufficient",
        }
        if self.mode in ("cited_missing", "forged_missing"):
            answer["missing_evidence"] = [
                {
                    "text": "还需核对证据",
                    "citations": [
                        source["source_id"] if self.mode == "cited_missing" else "not-a-source"
                    ],
                }
            ]
        return AIMessage(json.dumps(answer, ensure_ascii=False)), call


def controlled(lab, mode="normal"):
    gateway = SyntheticGateway(mode)
    return CopilotService(
        lab["engine"], lab["redis"], lab["settings"], gateway_factory=lambda _: gateway
    ), gateway


def ask(
    service,
    created,
    question="下一步是什么？",
    request_id=None,
    *,
    owner=1,
    binding="test-browser",
    check=None,
    page_context=None,
    hosted_session_id=None,
    confirmation_id=None,
):
    return service.ask(
        owner,
        binding,
        created["session_id"],
        CopilotAsk(
            request_id=request_id or uuid4(),
            context_hash=created["context_hash"],
            question=question,
            context=page_context,
            hosted_session_id=hosted_session_id,
            confirmation_id=confirmation_id,
        ),
        check=check,
    )


def test_free_browsing_and_disabled_model_do_not_create_calls_or_business_writes(lab):
    created = create(lab)
    result = ask(lab["service"], created)
    assert result["mode"] == "deterministic" and result["status"] == "unavailable"
    assert result["calls"] == [] and result["answer"] is None
    assert result["sources"][0]["tool"] == "read_guide"


def test_pending_run_continues_after_reopening_and_executes_once(lab, monkeypatch):
    from unittest.mock import AsyncMock

    preview = AsyncMock(return_value={"ready": True, "plan_id": "7" * 64})
    commit = AsyncMock(return_value=tasks.response("run", "机械测试回执", state="queued"))
    monkeypatch.setattr(tasks.CopilotTasks, "_preview", preview)
    monkeypatch.setattr(tasks.CopilotTasks, "_commit", commit)
    service = lab["service"]
    created = create(lab, context("targets"))
    first_id = uuid4()
    first = ask(service, created, "帮我运行用例", first_id)
    assert first["task"]["kind"] == "run" and "测试对象" in first["task"]["summary"]
    assert first["calls"] == [] and not commit.await_count and "pending_task" not in first

    resumed = CopilotService(lab["engine"], lab["redis"], lab["settings"])
    second = ask(resumed, created, "场地预约")
    assert second["task"]["state"] == "needs_input" and "已选定" in second["task"]["summary"]
    with Session(lab["engine"]) as db:
        case_key = db.get(TestCase, lab["case"]).case_key
    assert case_key in {row["key"] for row in second["task"]["candidates"]}
    assert second["answer"] is None and second["calls"] == [] and not commit.await_count
    assert ask(resumed, created, "讲个笑话")["answer_scope"] == "general"

    third_id = uuid4()
    third = ask(resumed, created, f"用例 {case_key}", third_id)
    assert third["task"]["state"] == "confirm"
    assert ask(resumed, created, f"用例 {case_key}", third_id) == third
    preview.assert_awaited_once()
    assert preview.await_args.args[:4] == (1, "帮我运行用例", lab["version"], lab["case"])
    commit.assert_not_awaited()
    confirm_id = uuid4()
    confirmed = ask(resumed, created, "确认运行", confirm_id, confirmation_id=third_id)
    assert confirmed["task"]["state"] == "queued"
    assert ask(resumed, created, "确认运行", confirm_id, confirmation_id=third_id) == confirmed
    commit.assert_awaited_once()
    assert str(commit.await_args.args[1].plan_id) == preview.return_value["plan_id"]
    assert ask(resumed, created, "场地预约")["status"] == "unavailable"


def test_select_and_run_keeps_the_latest_goal_across_pages(lab, monkeypatch):
    from unittest.mock import AsyncMock

    run = AsyncMock(return_value={"ready": True, "plan_id": "7" * 64})
    monkeypatch.setattr(tasks.CopilotTasks, "_preview", run)
    service = lab["service"]
    created = create(lab, context("targets"))
    session_id = created["session_id"]
    set_discussion_history(lab, session_id, [{
        "scope": "general", "question": "重庆天气怎么样？", "discussion_summary": ["旧话题"],
    }])
    first = ask(
        service, created, "帮我选取场地预约对象，我想要运行测试一下用例",
        page_context=context("targets"),
    )
    assert first["task"]["state"] == "needs_input" and "已选定" in first["task"]["summary"]
    later = ask(service, created, "现在呢？", page_context=context("environment"))
    assert later["task"]["candidates"] == first["task"]["candidates"]
    assert later["context"]["page"] == "environment" and "answer_scope" not in later
    assert service.read_turn(1, "test-browser", session_id, first["request_id"]) == first
    again = ask(service, created, "你帮我运行用例", page_context=context("workbench"))
    assert again["task"]["candidates"] == first["task"]["candidates"]
    run.assert_not_awaited()
    with Session(lab["engine"]) as db:
        key = db.get(TestCase, lab["case"]).case_key
    request_id = uuid4()
    finished = ask(service, created, key, request_id, page_context=context("library"))
    assert finished["task"]["state"] == "confirm"
    assert ask(service, created, key, request_id, page_context=context("library")) == finished
    with pytest.raises(AgentError) as exc:
        ask(service, created, key, request_id, page_context=context("workbench"))
    assert exc.value.code == "copilot_request_conflict"
    run.assert_awaited_once()
    assert run.await_args.args[2:4] == (lab["version"], lab["case"])


def test_progress_check_does_not_resubmit_a_blocked_run(lab, monkeypatch):
    from unittest.mock import AsyncMock

    commit = AsyncMock()
    preview = AsyncMock(side_effect=[
        {"ready": False, "blockers": ["queue"], "checks": [{"id": "queue", "label": "队列"}]},
        {"ready": True, "plan_id": "7" * 64},
    ])
    monkeypatch.setattr(tasks.CopilotTasks, "_commit", commit)
    monkeypatch.setattr(tasks.CopilotTasks, "_preview", preview)
    service = lab["service"]
    created = create(lab)
    selected = context("library", "case", lab["case"])
    first = ask(service, created, "你帮我运行当前用例", page_context=selected)
    assert first["task"]["state"] == "blocked"
    pending = service.load(1, "test-browser", created["session_id"])["pending_task"]
    assert pending["version_id"] == lab["version"]
    updated = ask(service, created, "现在可以运行了吗？", page_context=context("targets"))
    assert updated["task"]["state"] == "confirm"
    assert preview.await_count == 2
    assert preview.await_args.args[2:4] == (lab["version"], lab["case"])
    # A confirmation tied to the targets page cannot execute from a different object.
    rejected = ask(service, created, "确认运行", page_context=selected,
                   confirmation_id=updated["request_id"])
    assert rejected["task"]["state"] == "dismissed"
    commit.assert_not_awaited()


@pytest.mark.parametrize("has_selection", [True, False])
def test_run_selected_case_uses_the_selection_from_this_message(lab, monkeypatch, has_selection):
    from unittest.mock import AsyncMock

    run = AsyncMock(return_value={"ready": True, "plan_id": "7" * 64})
    monkeypatch.setattr(tasks.CopilotTasks, "_preview", run)
    service, gateway = controlled(lab)
    initially_selected = context("library", "case", lab["case"])
    created = create(lab, initially_selected, service=service)
    page = initially_selected if has_selection else context("library")
    request_id = uuid4()
    result = ask(service, created, "运行选中用例", request_id, page_context=page)
    assert result["mode"] == "deterministic" and result["status"] == "completed"
    assert result["task"]["kind"] == "run" and result["calls"] == [] and gateway.calls == 0
    if has_selection:
        assert result["task"]["state"] == "confirm"
        assert ask(service, created, "运行选中用例", request_id, page_context=page) == result
        run.assert_awaited_once()
        assert run.await_args.args[:4] == (1, "运行选中用例", lab["version"], lab["case"])
    else:
        assert result["task"]["state"] == "needs_input"
        assert "请先选中一条" in result["task"]["summary"]
        run.assert_not_awaited()


def test_save_case_followup_uses_the_original_owned_chat_after_navigation(lab, monkeypatch):
    from unittest.mock import Mock

    chat_id = uuid4()
    chat = Mock(id=chat_id, turns_json=[{"status": "received"}])
    owned = Mock(return_value=chat)
    saved = Mock(return_value=tasks.response("save_case", "已保存", state="saved"))
    monkeypatch.setattr(tasks, "owned_conversation", owned)
    monkeypatch.setattr(tasks.CopilotTasks, "_save", saved)
    service = lab["service"]
    created = create(lab, context("interactive"))
    first = ask(
        service, created, "把这段对话存为用例", page_context=context("interactive"),
        hosted_session_id=chat_id,
    )
    assert first["task"]["state"] == "needs_input"
    next_turn = ask(service, created, "最后一轮回复包含「预约成功」", page_context=context())
    assert next_turn["task"]["state"] == "confirm"
    saved.assert_not_called()
    final = ask(service, created, "确认保存", page_context=context(),
                confirmation_id=next_turn["request_id"])
    assert final["task"]["state"] == "saved"
    assert owned.call_args.args[1:] == (1, str(chat_id))
    assert saved.call_args.args[:3] == (1, "预约成功", chat)
    foreign_page = ask(
        service, created, "把这段对话存为用例", page_context=context(), hosted_session_id=uuid4(),
    )
    assert foreign_page["error_code"] == "hosted_chat_not_found"
    saved.assert_called_once()


def test_older_explanatory_turns_reuse_the_named_target_without_rerunning_a_case(lab, monkeypatch):
    from unittest.mock import AsyncMock

    run = AsyncMock()
    monkeypatch.setattr(tasks.CopilotTasks, "_preview", run)
    service = lab["service"]
    created = create(lab, context("targets"))
    set_discussion_history(lab, created["session_id"], [
        {"scope": "platform", "question": question, "discussion_summary": []}
        for question in ("帮我选取场地预约对象，我想要运行测试一下用例", "你帮我运行用例")
    ])
    turn = ask(service, created, "你帮我运行用例", page_context=context("workbench"))
    assert "已选定" in turn["task"]["summary"] and turn["task"]["candidates"]
    run.assert_not_awaited()


def test_global_turn_rejects_inaccessible_scope_without_recording_a_dispatch(lab):
    service = lab["service"]
    created = create(lab)
    request_id = uuid4()
    with pytest.raises(AgentError) as rejected:
        ask(
            service, created, "运行当前用例", request_id,
            page_context=context("library", "case", 9999999),
        )
    assert rejected.value.code == "copilot_turn_rejected"
    assert service.store.load_turn(created["session_id"], str(request_id)) is None
    continued = ask(service, created, "帮我运行用例", page_context=context("targets"))
    assert continued["task"]["state"] == "needs_input"


def test_revoked_page_scope_is_excluded_from_model_history(lab, monkeypatch):
    gateway = SyntheticGateway()
    service = CopilotService(
        lab["engine"], lab["redis"], lab["settings"], gateway_factory=lambda _: gateway
    )
    earlier = context("library", "case", lab["case"])
    created = create(lab, earlier, service=service)
    set_discussion_history(lab, created["session_id"], [{
        "scope": "platform", "context": earlier, "question": "old-private-history-marker",
        "discussion_summary": ["old-private-history-marker"],
    }])
    original = service.tools_factory

    def read_scope(owner, current):
        if current.page == "library":
            raise AgentError("guide_object_not_found", "授权已变", 404)
        return original(owner, current)

    monkeypatch.setattr(service, "tools_factory", read_scope)
    turn = ask(service, created, "测试工作台怎么用？", page_context=context("workbench"))
    assert turn["status"] == "completed" and gateway.calls == 2
    assert all("old-private-history-marker" not in request for request in gateway.requests)


def test_new_topic_does_not_prefetch_old_run():
    from app.copilot.service import _followup_lookup

    history = [{"scope": "platform", "evidence_runs": [str(uuid4())]}]
    for question in ("那帮我保存为用例", "为什么天是蓝色的？", "分析一下退款规则", "你能干什么？"):
        assert _followup_lookup(question, history, CopilotContext(**context())) is None


def test_comparison_followup_keeps_both_runs_in_the_same_order():
    from app.copilot.service import _followup_lookup

    left, right = str(uuid4()), str(uuid4())
    history = [{"scope": "platform", "evidence_runs": [left, right]}]
    assert _followup_lookup("哪些条件会影响这次对比？", history, CopilotContext(**context())) == (
        "compare_two_runs", {"left_run_id": left, "right_run_id": right}
    )


def test_followup_refreshes_owned_evidence_and_stops_on_selection_change(lab):
    service, gateway = controlled(lab)
    session = create(lab, service=service)
    question = f"分析运行 {lab['run']} 的失败断言"
    for followup in (question, "为什么？", "为什么失败？", "下一步先做哪一项？"):
        gateway.calls = 0
        turn = ask(service, session, followup, page_context=context())
        assert turn["status"] == "completed"
        fresh = [s for s in turn["sources"] if s["tool"] == "analyze_run_failures"]
        assert len(fresh) == 1 and fresh[0]["locator"]["id"] == lab["run"]
    gateway.calls = 0
    gateway.requests.clear()
    switched = ask(service, session, "这条用例测什么？",
                   page_context=context("library", "case", lab["case"]))
    assert switched["status"] == "completed"
    assert not any(lab["run"] in message for message in gateway.requests)
    assert not any(s["tool"] == "analyze_run_failures" for s in switched["sources"])


def test_chat_run_preview_covers_the_booking_model_reservation(lab, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from langchain_core.messages import HumanMessage, messages_to_dict

    from app.agents.context import compose_context
    from app.agents.registry import ToolRegistry
    from app.schemas.runs import Limits
    from app.workbench.trials import PreviewTrial

    copilot = tasks.CopilotTasks(lab["engine"], lab["settings"])
    preview = AsyncMock()
    monkeypatch.setattr(copilot.workflow, "preview", preview)
    request = PreviewTrial(
        request_id=uuid4(), version_id=lab["version"], case_ids=[lab["case"]], goal="测试预约"
    )
    asyncio.run(copilot.trials.preview(1, request, chat_request=True))
    config = preview.await_args.args[1].configuration
    schemas = ToolRegistry(None, None).schemas
    prompt = (PROJECT_ROOT / "backend/app/agents/prompt.txt").read_text(encoding="utf-8")
    output = lab["settings"].agent_max_output_tokens
    messages, _ = compose_context(
        {"messages": [HumanMessage("请预约明天下午两点到三点的 A101，6 人。")], "turn_index": 1},
        prompt,
        tool_schema_bytes=len(json.dumps(schemas, ensure_ascii=False).encode()),
        output_reserve=output,
    )
    size = len(
        json.dumps(
            {"messages": messages_to_dict(messages), "tools": schemas}, ensure_ascii=False
        ).encode()
    )
    reserve = size * 2 + 8192 + output
    assert request.max_tokens < reserve <= config.limits.max_tokens == Limits().max_tokens
    assert config.limits.max_model_calls == request.max_calls == 12
    assert config.budgets.agent_microusd == request.platform_budget_microusd == 100_000
    asyncio.run(copilot.trials.preview(1, request, chat_request=False))
    assert preview.await_args.args[1].configuration.limits.max_tokens == request.max_tokens


def test_budget_error_is_not_presented_as_a_rule_result(lab, monkeypatch):
    copilot = tasks.CopilotTasks(lab["engine"], lab["settings"])
    data = {"id": str(uuid4()), "status": "completed", "terminal": True, "items": [
        {"id": str(uuid4()), "key": "T13-B003", "status": "error",
         "code": "model_budget_exhausted"},
    ]}
    monkeypatch.setattr(copilot.trials, "result", lambda *args, **kwargs: data)
    from app.schemas.workflow import CommitPlan

    result = copilot.run_status(1, CommitPlan(plan_id="a" * 64, request_id=uuid4()))
    assert result["state"] == "error" and not result["active"]
    assert "模型请求受运行预算或用量上限拦截" in result["summary"]
    assert result["run_id"] == data["id"]


def test_recommend_only_followup_and_dismiss_do_not_submit(lab, monkeypatch):
    from unittest.mock import AsyncMock

    run = AsyncMock()
    monkeypatch.setattr(tasks.CopilotTasks, "_preview", run)
    service = lab["service"]
    created = create(lab, context("targets"))
    first = ask(service, created, "帮我推荐场地预约用例")
    chosen = first["task"]["candidates"][0]
    second = ask(service, created, chosen["key"])
    assert second["task"]["state"] == "suggested" and second["task"]["case_id"] == chosen["id"]
    assert ask(service, created, "帮我运行")["task"]["state"] == "needs_input"
    assert ask(service, created, "场地预约")["task"]["state"] == "needs_input"
    assert ask(service, created, "不用了")["task"]["state"] == "dismissed"
    assert not ask(service, created, chosen["key"]).get("task")
    run.assert_not_called()


def test_explicit_invalid_versions_do_not_fall_back_to_the_default(lab, monkeypatch):
    from unittest.mock import AsyncMock

    run = AsyncMock()
    monkeypatch.setattr(tasks.CopilotTasks, "_preview", run)
    with Session(lab["engine"]) as db:
        key = db.get(TestCase, lab["case"]).case_key
    service = lab["service"]
    created = create(lab, context("targets", "version", lab["version"]))
    for question in (f"帮我用版本 0 运行 {key}", f"用版本 17 运行 {key} 用版本 21"):
        reply = ask(service, created, question)
        assert reply["task"]["state"] == "needs_input"
        assert "有效的版本编号" in reply["task"]["summary"]
    run.assert_not_called()


def test_cross_page_tools_revalidate_owner_and_restrict_arguments(lab):
    tools = SourceTools(lab["engine"], lab["settings"], 1, CopilotContext(**context("workspace")))
    versions = tools.invoke("list_test_versions", {})["content"]["items"]
    assert any(item["id"] == lab["version"] for item in versions)
    cases = tools.invoke("find_development_cases", {"case_key": "EXEC"})["content"]["items"]
    assert any(item["id"] == lab["case"] for item in cases)
    detail = tools.invoke("read_development_case", {"case_id": lab["case"]})
    assert detail["locator"] == {"kind": "case", "id": str(lab["case"])}
    assert detail["content"]["analysis_scope"]["execution_authorization"] is False
    results = tools.invoke("list_my_runs", {"prefix": lab["run"][:12]})["content"]["items"]
    assert {row["id"] for row in results} == {lab["run"]}
    evidence = tools.invoke("read_my_run", {"run_id": lab["run"]})
    assert evidence["locator"]["id"] == lab["run"] and not evidence["action_id"]
    with pytest.raises(AgentError) as argument:
        tools.invoke("list_test_versions", {"owner": 2})
    assert argument.value.code == "copilot_tool_forbidden"
    with pytest.raises(AgentError) as unknown:
        tools.invoke("read_my_run", {"run_id": str(uuid4())})
    assert unknown.value.code == "run_not_found"
    reviewer = SourceTools(
        lab["engine"], lab["settings"], 2, CopilotContext(**context("workspace"))
    )
    with pytest.raises(AgentError) as role:
        reviewer.invoke("list_my_runs", {})
    assert role.value.code == "copilot_tool_forbidden"


def test_s02_diagnostics_use_workbench_visibility_and_owned_development_evidence(lab):
    from app.agents.versions import canonical_hash
    from app.executors.service import case_content

    tools = SourceTools(lab["engine"], lab["settings"], 1, CopilotContext(**context()))
    before = tools.invoke("query_project_insights", {})["content"]
    with Session(lab["engine"]) as db, db.begin():
        fixture = db.get(TestCase, lab["case"])
        private_case = TestCase(
            case_key="S02-PRIVATE-" + uuid4().hex[:12], revision=1, family_key=fixture.family_key,
            category=fixture.category, dataset_split="dev",
            source="external_import:synthetic:owner:2",
            turns_json=fixture.turns_json, fixture_json=fixture.fixture_json,
            expected_json=fixture.expected_json, review_status="approved",
            reviewer_id=fixture.reviewer_id, reviewed_at=fixture.reviewed_at,
        )
        private_case.content_hash = canonical_hash(case_content(private_case))
        db.add(private_case)
    after = tools.invoke("query_project_insights", {})["content"]
    assert after["approved_dev_cases_by_category"] == before["approved_dev_cases_by_category"]
    assert after["recent_dev_runs"][0]["run_id"] == lab["run"]
    assert tools.invoke("analyze_run_failures", {"run_id": lab["run"]})["content"][
        "executions_sampled"
    ] == 1
    trace_args = {"run_id": lab["run"], "execution_id": lab["execution"]}
    source = tools.invoke("read_execution_full_trace", trace_args)
    assert source["locator"]["id"] == lab["execution"]
    assert source["content"]["execution"]["case_key"].startswith("EXEC-")
    with pytest.raises(AgentError) as denied:
        tools.invoke("read_execution_full_trace", {**trace_args, "run_id": str(uuid4())})
    assert denied.value.code == "run_not_found"


def test_s02_browser_user_can_chat_but_cannot_delegate_or_read_protected_sources(lab, monkeypatch):
    from types import SimpleNamespace

    from app.api.auth import get_session_service
    from app.api.cases import get_case_service
    from app.api.guidance import get_guidance_service
    from app.auth.service import SessionService
    from app.cases.service import CaseService
    from app.core.passwords import hash_password
    from app.guidance.service import GuidanceService
    from app.models import User

    with Session(lab["engine"]) as db, db.begin():
        user = User(username="s02_basic", role="user", password_hash=hash_password(lab["password"]))
        db.add(user)
        db.flush()
        owner = user.id

    settings = lab["settings"].model_copy(update={"copilot_official_references_enabled": True})
    auth = SessionService(lab["engine"], lab["redis"], settings)
    provider_calls = []

    def invoke(_messages, tools, **_options):
        assert not any(tool["function"]["name"] in SourceTools.GLOBAL_INPUTS for tool in tools)
        provider_calls.append(1)
        return AIMessage('{"text":"你可以在这里提问。","citations":[]}'), {"status": "completed"}

    service = CopilotService(
        lab["engine"], lab["redis"], settings,
        gateway_factory=lambda _: SimpleNamespace(invoke=invoke),
    )
    app = create_app()
    monkeypatch.setattr("app.auth.service.get_session_service", lambda: auth)
    app.dependency_overrides[get_session_service] = lambda: auth
    app.dependency_overrides[get_case_service] = lambda: CaseService(
        lab["engine"], lab["redis"], settings
    )
    app.dependency_overrides[get_guidance_service] = lambda: GuidanceService(
        lab["engine"], settings
    )
    app.dependency_overrides[get_copilot_service] = lambda: service
    operator = create(lab)
    origin = "http://testserver"
    with TestClient(app, headers={"Origin": origin, "X-AC-Origin": origin}) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "s02_basic", "password": lab["password"],
        })
        assert login.status_code == 200, login.text
        client.headers["X-CSRF-Token"] = login.json()["data"]["csrf_token"]
        access = client.get("/api/v1/copilot/access").json()["data"]
        assert access["stream"] is True and access["tasks_enabled"] is False
        assert "official_references" not in access
        guidance = client.get("/api/v1/guidance/context", params={
            "page": "runs", "catalog_hash": catalog()[1],
        })
        assert guidance.status_code == 200
        foreign = client.get(f"/api/v1/copilot/sessions/{operator['session_id']}")
        assert foreign.status_code == 403
        assert foreign.json()["error"]["code"] == "copilot_session_forbidden"
        official = client.post("/api/v1/copilot/official-references", json={"topic": "http"})
        assert official.status_code == 403
        root = "/api/v1/copilot/sessions"
        create_body = {**context("runs"), "request_id": str(uuid4())}
        forbidden = client.post(root, json={
            **create_body, "object_kind": "run", "object_id": lab["run"],
        })
        assert forbidden.status_code == 403
        created = client.post(root, json=create_body).json()["data"]
        endpoint = f"{root}/{created['session_id']}/messages"
        body = {"request_id": str(uuid4()), "context_hash": created["context_hash"]}
        response = client.post(endpoint + "/stream", json={**body, "question": "帮我写一首诗"})
        assert response.status_code == 200 and "event: done" in response.text
        receipt = client.get(f"{endpoint}/{body['request_id']}").json()["data"]
        assert receipt["status"] == "completed" and receipt["answer_scope"] == "general"
        run = client.post(endpoint, json={
            **body, "request_id": str(uuid4()), "question": "帮我运行用例",
        })
        denied = run.json()["data"]
        assert denied["status"] == "failed" and denied["error_code"] == "case_role_required"
        assert not denied.get("task") and not denied.get("retryable_question")
        assert provider_calls == [1]
        own_tools = SourceTools(lab["engine"], settings, owner, CopilotContext(**context()))
        assert set(own_tools.tool_inputs()) == {"read_guide"}


def test_cancel_updates_only_the_explicit_owned_development_run(lab):
    runtime = RunService(lab["engine"], lab["settings"])
    identifier = runtime.create(1, CreateRun(
        request_id=uuid4(), target_version_id=lab["version"],
        case_revision_ids=[lab["case"]], budgets={"agent_microusd": 0},
    ))
    service = lab["service"]
    created = create(lab, context("targets"))
    request_id = uuid4()
    proposal = ask(service, created, f"帮我取消运行 {identifier}")
    assert proposal["task"]["state"] == "confirm"
    assert runtime.read(1, identifier)["status"] == "queued"
    result = ask(service, created, "确认取消", request_id, confirmation_id=proposal["request_id"])
    assert result["task"]["state"] == "cancelled" and result["task"]["run_id"] == identifier
    assert result["calls"] == [] and ask(
        service, created, result["question"], request_id, confirmation_id=proposal["request_id"]
    ) == result
    assert runtime.read(1, identifier)["status"] == "cancelled"
    assert runtime.read(1, lab["run"])["status"] == "queued"


def test_official_references_missing_model_and_restricted_questions_stay_local(lab, monkeypatch):
    queries = []

    def lookup(query, key):
        assert not key
        queries.append(query)
        return {"pages": [{"title": "绿茶", "key": "綠茶", "excerpt": "一类茶。"}]}

    monkeypatch.setattr(public_search, "_lookup", lookup)
    service = lab["service"]
    created = create(lab, context("targets", "version", lab["version"]))
    result = ask(service, created, "张三患肺癌应该怎么办？")
    assert result["status"] == "unavailable" and not result["sources"] and result["calls"] == []
    doc = ask(service, created, "Dify 的必填字段怎么填？")
    assert doc["status"] == "completed" and doc["calls"] == []
    assert any(s["content"].get("publisher") == "Dify API 文档" for s in doc["sources"])
    invalid = ask(service, created, "联网查：帮我核对工作台今天的运行结果和价格")
    assert invalid["error_code"] == "copilot_web_query_private"
    protected = create(lab, context("judging"))
    assert ask(service, protected, "联网查：绿茶")["status"] == "restricted"
    assert queries == []


def test_general_questions_use_only_general_history_and_cannot_use_tools(lab):
    class GeneralGateway:
        def invoke(self, messages, tools, **_kwargs):
            assert all(tool["function"]["name"] == "search_public" for tool in tools)
            assert "平台数据" in messages[0].content
            payload = json.loads(messages[-1].content)
            assert set(payload) == {"question", "history"}
            assert all(item["scope"] == "general" for item in payload["history"])
            if payload["question"] == "绿茶怎么泡？":
                assert payload["history"] == []
            else:
                assert payload["history"][0]["question"] == "绿茶怎么泡？"
            return AIMessage('{"text":"可以用稍低水温的水冲泡。"}'), {"call_id": str(uuid4())}

    service = CopilotService(
        lab["engine"], lab["redis"], lab["settings"], gateway_factory=lambda _: GeneralGateway()
    )
    created = create(lab, context("targets", "version", lab["version"]), service=service)
    assert ask(service, created, "帮我运行用例")["task"]["state"] == "needs_input"
    first = ask(service, created, "绿茶怎么泡？")
    assert first["status"] == "completed" and first["answer_scope"] == "general"
    assert first["sources"] == [] and first["answer"]["facts"][0]["citations"] == []
    assert ask(service, created, "那泡多久？")["status"] == "completed"


def test_model_automatically_searches_public_question_then_answers_with_citation(lab, monkeypatch):
    queries = []

    def lookup(query, key):
        queries.append(query)
        return {"pages": [{"key": "梅雨", "title": "梅雨", "excerpt": "多见于初夏。"}]}

    class SearchGateway:
        def invoke(self, messages, tools, **_kwargs):
            call = {"call_id": str(uuid4()), "status": "completed"}
            if tools:
                assert tools == [public_search.SEARCH_TOOL]
                return AIMessage(content="", tool_calls=[{
                    "id": "automatic-lookup", "name": "search_public", "args": {"topic": "梅雨季"},
                }]), call
            source = json.loads(messages[-1].content)["public_sources"][0]
            return AIMessage(json.dumps({
                "text": "梅雨多见于初夏，具体时间随地区而异。", "citations": [source["source_id"]],
            }, ensure_ascii=False)), call

    monkeypatch.setattr(public_search, "_lookup", lookup)
    service = CopilotService(
        lab["engine"], lab["redis"], lab["settings"], gateway_factory=lambda _: SearchGateway()
    )
    service.prefix += ":web-search-test:" + uuid4().hex
    created = create(lab, context("targets", "version", lab["version"]), service=service)
    request_id = uuid4()
    result = ask(service, created, "梅雨季一般在什么时候？", request_id)
    assert ask(service, created, "梅雨季一般在什么时候？", request_id) == result
    assert queries == ["梅雨季"]
    assert result["status"] == "completed" and result["answer_scope"] == "web"
    assert len(result["calls"]) == 2 and len(result["sources"]) == 1
    assert result["answer"]["facts"][0]["citations"] == [result["sources"][0]["source_id"]]
    assert "具体时间" in result["answer"]["facts"][0]["text"]


def test_local_evidence_gap_triggers_public_tech_search_within_turn(lab, monkeypatch):
    queries = []

    def lookup(query, key):
        queries.append(query)
        return {"pages": [{"key": "WebSocket", "title": "WebSocket", "excerpt": "公开协议。"}]}

    class TechnicalGateway:
        def invoke(self, messages, tools, **_kwargs):
            payload = json.loads(messages[-1].content)
            searched = "public_sources" in payload
            source = payload["public_sources"][0] if searched else payload["source"][0]
            if not searched:
                assert any(item["function"]["name"] == "search_public" for item in tools)
            answer = {
                "facts": [{"text": "公开协议需核对资料。", "citations": [source["citation_key"]]}],
                "possible_causes": [], "missing_evidence": [], "next_steps": [], "action_ids": [],
                "certainty": "limited" if searched else "insufficient",
            }
            return AIMessage(json.dumps(answer)), {"call_id": str(uuid4()), "status": "completed"}

    monkeypatch.setattr(public_search, "_lookup", lookup)
    service = CopilotService(
        lab["engine"], lab["redis"], lab["settings"], gateway_factory=lambda _: TechnicalGateway()
    )
    service.prefix += ":web-search-test:" + uuid4().hex
    created = create(lab, context("external-agents"), service=service)
    result = ask(service, created, "通用 HTTP 和 WebSocket 有什么协议差异？")
    assert result["status"] == "completed" and len(result["calls"]) == 2
    source = next(source for source in result["sources"] if source["tool"] == "search_web")
    assert result["answer"]["facts"][0]["citations"] == [source["source_id"]]
    assert queries == ["HTTP WebSocket"]


def test_history_remains_readable_across_configuration_change_but_cannot_submit(lab):
    service = lab["service"]
    service.store.enabled = False  # The pre-migration implementation remains browser-bound.
    created = create(lab)
    receipt = ask(service, created, "帮我运行用例")
    session_id = created["session_id"]
    record = service.load(1, "test-browser", session_id)
    record["configuration_hash"] = "0" * 64
    record["context"]["catalog_hash"] = "1" * 64
    lab["redis"].set(service.key(session_id), json.dumps(record), xx=True, keepttl=True)
    archived = service.load(1, "test-browser", session_id, read_only=True)
    assert service.public(archived)["history_only"] is True
    assert service.public(archived)["context"]["catalog_hash"] == "1" * 64
    assert service.read_turn(1, "test-browser", session_id, receipt["request_id"]) == receipt
    with pytest.raises(AgentError) as forbidden:
        service.read_turn(1, "another-browser", session_id, receipt["request_id"])
    assert forbidden.value.code == "copilot_session_forbidden"
    with pytest.raises(AgentError) as changed:
        ask(service, created, "场地预约")
    assert changed.value.code == "copilot_version_changed"
    reopened = service.read_discussion(1, "test-browser", session_id)
    assert not reopened.get("history_only")
    continued = ask(service, reopened, "场地预约", page_context=context("workbench"))
    assert continued["context"]["page"] == "workbench" and continued["task"]["candidates"]
    private_page = ask(service, reopened, "运行用例", page_context=context("judging"))
    assert private_page["status"] == "restricted" and private_page["calls"] == []


def test_normal_loop_cites_owned_sql_and_events_without_inventing_zero(lab):
    service, gateway = controlled(lab)
    created = create(lab, context("runs", "execution", lab["execution"]), service=service)
    result = ask(service, created)
    assert result["status"] == "completed" and gateway.calls == 2
    source = next(s for s in result["sources"] if s["tool"] == "read_run_evidence")
    assert source["content"]["executions_preview"][0]["after_sql_snapshot"] is None
    assert source["content"]["sql_missing_is_not_zero"] is True
    assert set(result["answer"]["facts"][0]["citations"]).issubset(
        {s["source_id"] for s in result["sources"]}
    )


@pytest.mark.parametrize(
    "mode,code",
    [
        ("forged", "copilot_reference_invalid"),
        ("forbidden", "copilot_tool_forbidden"),
        ("bad_arguments", "copilot_tool_forbidden"),
        ("bad_action", "copilot_action_invalid"),
        ("failure", "model_timeout"),
    ],
)
def test_bad_references_write_tools_parameters_actions_and_provider_failures_are_visible(
    lab, mode, code
):
    service, _ = controlled(lab, mode)
    created = create(lab, service=service)
    result = ask(service, created)
    assert result["status"] == "failed" and result["answer"] is None
    assert result["error_code"] == code
    assert result["sources"][0]["tool"] == "read_guide"


def test_idempotent_question_replays_original_and_conflicting_body_does_not_pay_twice(lab):
    service, gateway = controlled(lab)
    created = create(lab, service=service)
    request = uuid4()
    result = ask(service, created, request_id=request)
    assert ask(service, created, request_id=request) == result and gateway.calls == 2
    with pytest.raises(AgentError, match="同一请求标识"):
        ask(service, created, question="换一个问题", request_id=request)
    assert gateway.calls == 2


@pytest.mark.parametrize("binding,owner", [("different-browser", 1), ("test-browser", 2)])
def test_other_browser_and_other_identity_cannot_read_original_receipts(lab, binding, owner):
    lab["service"].store.enabled = False
    created = create(lab)
    with pytest.raises(AgentError):
        lab["service"].load(owner, binding, created["session_id"])


def test_context_hash_and_deleted_selected_case_are_rechecked(lab):
    created = create(lab, context("library", "case", lab["case"]))
    with pytest.raises(AgentError, match="页面或对象"):
        lab["service"].ask(
            1,
            "test-browser",
            created["session_id"],
            CopilotAsk(request_id=uuid4(), context_hash="0" * 64, question="下一步"),
        )


@pytest.mark.parametrize("page", ["judging", "semantic"])
def test_independent_pages_never_send_questions_to_a_model_even_with_gateway(lab, page):
    service, gateway = controlled(lab)
    created = create(lab, context(page), service=service, owner=2)
    result = ask(service, created, "样本应该选支持吗？", owner=2)
    assert result["status"] == "restricted" and gateway.calls == 0 and result["answer"] is None


def test_holdout_or_unapproved_case_cannot_be_bound(lab):
    from test_executor import add_case

    draft = add_case(lab["engine"], approved=False)
    with pytest.raises(AgentError):
        create(lab, context("library", "case", draft))


def test_stale_source_revokes_answer_and_retains_usage_control(lab):
    from datetime import UTC, datetime, timedelta

    service, gateway = controlled(lab)
    original = service.tools_factory

    def old_tools(owner, values):
        tool = original(owner, values)
        tool.started = datetime.now(UTC) - timedelta(minutes=10)
        return tool

    service.tools_factory = old_tools
    created = create(lab, service=service)
    result = ask(service, created)
    assert result["status"] == "failed" and result["error_code"] == "copilot_sources_expired"
    assert gateway.calls == 2 and len(result["calls"]) == 2


def test_real_redis_budget_caps_missing_ledger_unknown_reservation_and_settlement(lab, tmp_path):
    settings = lab["settings"].model_copy(
        update={
            "copilot_allow_paid_model_calls": True,
            "copilot_budget_authorization_id": AUTHORIZATION,
            "copilot_budget_usd": 1,
            "copilot_max_output_tokens": 4096,
        }
    )
    budget = CopilotBudget(lab["redis"], settings, str(uuid4()), directory=tmp_path)
    budget.key = lab["service"].prefix + ":budget-control:" + uuid4().hex
    budget.session_key = budget.key + ":session"
    budget.calls_key = budget.session_key + ":calls"
    try:
        with pytest.raises(AgentError):
            budget.reserve(100, 100)
        lab["redis"].hset(budget.key, mapping={"limit": 1_000_000})
        first = budget.reserve(100, 100)
        budget.unknown(first)
        assert int(lab["redis"].hget(budget.key, "held_upper")) == first["upper_microusd"]
        budget.settle(first, {"input_tokens": 50, "output_tokens": 20})
        assert int(lab["redis"].hget(budget.key, "held_upper")) == 0
        assert int(lab["redis"].hget(budget.key, "calls_completed")) == 1
        with pytest.raises(AgentError) as oversized:
            budget.reserve(65_537, 4096)
        assert oversized.value.code == "copilot_input_limit"
        maximum = budget.reserve(65_536, 4096)
        second_maximum = budget.reserve(65_536, 4096)
        budget.unknown(maximum)
        budget.unknown(second_maximum)
        with pytest.raises(AgentError) as full:
            budget.reserve(65_536, 4096)
        assert full.value.code == "copilot_budget_unavailable"
        assert maximum["input_token_upper"] == 139_264
        assert maximum["upper_microusd"] == 46_695
        assert budget.snapshot()["held_upper"] == 2 * maximum["upper_microusd"]
        lab["redis"].hset(budget.key, "calls_started", 60)
        with pytest.raises(AgentError):
            budget.reserve(100, 100)
    finally:
        keys = list(lab["redis"].scan_iter(budget.key + "*"))
        if keys:
            lab["redis"].delete(*keys)


def test_csrf_and_anonymous_copilot_calls_are_rejected(lab):
    from app.api.cases import get_case_service
    from app.auth.service import SessionService
    from app.cases.service import CaseService

    app = create_app()
    app.dependency_overrides[get_copilot_service] = lambda: lab["service"]
    app.dependency_overrides[get_case_service] = lambda: CaseService(
        lab["engine"], lab["redis"], lab["settings"]
    )
    service = SessionService(lab["engine"], lab["redis"], lab["settings"])
    import app.auth.service as auth_module

    original = auth_module.get_session_service
    auth_module.get_session_service = lambda: service
    try:
        with TestClient(app) as client:
            assert client.get("/api/v1/copilot/access").status_code == 401
            response = client.post(
                "/api/v1/copilot/sessions",
                json={**context(), "request_id": str(uuid4())},
                headers={"X-AC-Origin": "http://127.0.0.1:5173"},
            )
            assert response.status_code == 401
    finally:
        auth_module.get_session_service = original


def test_context_tools_work_under_real_select_only_mysql_grant(lab):
    from app.db.engine import create_database_engine
    from app.reports.service import ReportService

    runtime = RunService(lab["engine"], lab["settings"])
    comparisons = []
    for seed in (91, 92):
        identifier = runtime.create(
            1,
            CreateRun(
                request_id=uuid4(),
                target_version_id=lab["version"],
                case_revision_ids=[lab["case"]],
                seed=seed,
                budgets={"agent_microusd": 0},
            ),
        )
        runtime.cancel(1, identifier)
        comparisons.append(identifier)

    username = "ac_e_" + uuid4().hex[:12]
    password = uuid4().hex + uuid4().hex
    admin = create_database_engine(Settings(), database="mysql")
    reader = None
    created = False
    try:
        with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(
                text(f"CREATE USER '{username}'@'%' IDENTIFIED BY :password"),
                {"password": password},
            )
            created = True
            connection.execute(
                text(f"GRANT SELECT ON `{lab['engine'].url.database}`.* TO '{username}'@'%'")
            )
        settings = lab["settings"].model_copy(
            update={"mysql_user": username, "mysql_password": SecretStr(password)}
        )
        reader = create_database_engine(settings)
        tools = SourceTools(
            reader, settings, 1, CopilotContext(**context("runs", "execution", lab["execution"]))
        )
        source = tools.invoke("read_run_evidence", {})
        assert source["content"]["executions_preview"][0]["execution_id"] == lab["execution"]
        compared = ReportService(reader, settings).comparison(1, *comparisons)
        assert (
            next(c for c in compared["checks"] if c["condition"] == "seed")["status"] == "mismatch"
        )
        comparison_tools = SourceTools(
            reader,
            settings,
            1,
            CopilotContext(
                **context("reports", "run", comparisons[0], comparison_run_id=comparisons[1])
            ),
        )
        source = comparison_tools.invoke("read_comparison", {})
        assert source["content"]["conditions_match"] is False
        assert (
            next(c for c in source["content"]["checks"] if c["condition"] == "seed")["status"]
            == "mismatch"
        )
        from sqlalchemy.exc import DBAPIError

        with pytest.raises(DBAPIError):
            with reader.connect() as connection:
                connection.execute(text("DELETE FROM sb_rooms WHERE 1=0"))
    finally:
        if reader:
            reader.dispose()
        if created:
            with admin.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                connection.execute(text(f"DROP USER '{username}'@'%'"))
        admin.dispose()


def test_other_owner_run_and_protected_dataset_are_rejected_before_gateway(lab):
    from app.agents.versions import canonical_hash
    from app.executors.service import case_content

    with pytest.raises(AgentError):
        create(lab, context("runs", "run", lab["run"]), owner=2)
    with Session(lab["engine"]) as session, session.begin():
        source = session.get(TestCase, lab["case"])
        item = {
            c.name: getattr(source, c.name)
            for c in TestCase.__table__.columns
            if c.name not in ("id", "created_at", "updated_at")
        }
        item.update(
            {
                "case_key": "E-HOLDOUT-" + uuid4().hex[:8],
                "family_key": "T17E-holdout-" + uuid4().hex,
                "dataset_split": "holdout",
            }
        )
        row = TestCase(**item)
        row.content_hash = canonical_hash(case_content(row))
        session.add(row)
        session.flush()
        identifier = row.id
    with pytest.raises(AgentError):
        create(lab, context("library", "case", identifier))


def test_sensitive_data_does_not_reach_control_gateway_or_immutable_receipt(lab):
    service, gateway = controlled(lab)
    created = create(lab, service=service)
    result = ask(service, created, "password=do-not-send-this-secret 请解释此页")
    assert "do-not-send-this-secret" not in json.dumps(result)
    assert "[REDACTED]" in result["question"] and gateway.calls == 2


def test_auth_revocation_mid_request_retains_receipt_but_does_not_deliver(lab):
    service, gateway = controlled(lab)
    created = create(lab, service=service)
    request_id = uuid4()
    checks = 0

    def revoked():
        nonlocal checks
        checks += 1
        if checks >= 2:
            raise AgentError("session_expired", "已退出", 401)

    with pytest.raises(AgentError, match="已退出"):
        ask(service, created, request_id=request_id, check=revoked)
    assert gateway.calls == 1
    receipt = service.read_turn(1, "test-browser", created["session_id"], request_id)
    assert receipt["status"] == "failed" and len(receipt["calls"]) == 1


def test_selection_free_text_is_not_in_first_request_or_session_metadata(lab):
    service, gateway = controlled(lab)
    original = service.tools_factory

    def altered(owner, values):
        tools = original(owner, values)
        tools.observation["selection"]["summary"] = "password=selection-must-not-leak"
        tools.observation["selection"]["facts"] = ["sk-owned-selection-secret-control"]
        return tools

    service.tools_factory = altered
    created = create(lab, context("library", "case", lab["case"]), service=service)
    stored = service.store.load_session(created["session_id"])
    assert "selection-must-not-leak" not in json.dumps(stored)
    assert "summary" not in created["selected"] and "facts" not in created["selected"]
    result = ask(service, created)
    assert result["status"] == "completed"
    assert "selection-must-not-leak" not in gateway.requests[0]
    assert "sk-owned-selection-secret-control" not in gateway.requests[0]


@pytest.mark.parametrize(
    "mode,expected", [("cited_missing", "completed"), ("forged_missing", "failed")]
)
def test_cited_missing_evidence_is_typed_and_its_sources_are_also_validated(lab, mode, expected):
    service, _ = controlled(lab, mode)
    result = ask(service, create(lab, service=service))
    assert result["status"] == expected
    if expected == "failed":
        assert result["error_code"] == "copilot_reference_invalid" and result["answer"] is None


def test_total_async_deadline_cancels_waiting_for_next_chunk_and_retains_unknown(
    tmp_path, monkeypatch
):
    import asyncio
    import time

    from langchain_core.messages import AIMessageChunk, HumanMessage

    from app.agents.gateway import ModelGateway

    state = {"closed": False, "client_closed": False, "reserved": 0, "unknown": 0, "settled": 0}

    class Client:
        async def close(self):
            state["client_closed"] = True

    class Stream:
        root_async_client = Client()

        async def astream(self, *args, **kwargs):
            try:
                yield AIMessageChunk(content="begin")
                await asyncio.sleep(10)
                yield AIMessageChunk(content="too late")
            finally:
                state["closed"] = True

    class Budget:
        def reserve(self, *args):
            state["reserved"] += 1
            return {"call_id": str(uuid4()), "upper_microusd": 1000}

        def settle(self, *args):
            state["settled"] += 1

        def unknown(self, *args):
            state["unknown"] += 1

    monkeypatch.setattr("app.agents.gateway.ChatDeepSeek", lambda **kwargs: Stream())
    settings = Settings().model_copy(
        update={"deepseek_api_key": SecretStr("synthetic-async-no-provider")}
    )
    gateway = ModelGateway(settings, Budget(), role="copilot", audit_directory=tmp_path)
    start = time.monotonic()
    with pytest.raises(AgentError) as caught:
        gateway.invoke([HumanMessage("bounded control")], [], deadline=start + 0.08)
    assert caught.value.code == "model_timeout"
    assert time.monotonic() - start < 0.7
    assert state == {
        "closed": True,
        "client_closed": True,
        "reserved": 1,
        "unknown": 1,
        "settled": 0,
    }


def test_expired_assistant_session_is_not_resurrected_by_finishing_turn(lab):
    service, gateway = controlled(lab)
    service.store.enabled = False
    created = create(lab, service=service)
    checks = 0

    def expire():
        nonlocal checks
        checks += 1
        if checks == 4:
            lab["redis"].delete(service.key(created["session_id"]))

    with pytest.raises(AgentError):
        ask(service, created, check=expire)
    assert lab["redis"].get(service.key(created["session_id"])) is None


def test_oversized_event_preview_keeps_sql_unknown_visible_instead_of_erasing_it(lab, monkeypatch):
    from app.evidence.reader import TraceReader

    def oversized(self, owner, run, event):
        return {
            "event": {
                "event_id": str(event),
                "type": "explicit-oversized-log-control",
                "payload": {"untrusted_log": "X" * 15000},
            }
        }

    monkeypatch.setattr(TraceReader, "event", oversized)
    tools = SourceTools(
        lab["engine"], lab["settings"], 1, CopilotContext(**context("runs", "run", lab["run"]))
    )
    source = tools.invoke("read_run_evidence", {})
    assert source["content"]["truncated"] is True
    assert '"after_sql_snapshot": null' in source["content"]["preview"]
    assert "仅提供有界预览" in source["content"]["note"]
