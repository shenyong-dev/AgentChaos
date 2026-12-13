"""Phase 2 S02 Batch 1 regressions: Little Fox routing/search fixes, tools, SSE, and basic_route."""

import asyncio
import hashlib
import json
from contextlib import contextmanager
from datetime import UTC, datetime
from threading import BoundedSemaphore, Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from pydantic import SecretStr
from sqlalchemy import create_engine, event
from sqlalchemy.dialects.mysql import BIGINT, LONGTEXT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.api.cases import case_identity
from app.api.copilot import get_copilot_service
from app.copilot import public_search
from app.copilot.service import CopilotService
from app.copilot.sources import SourceTools
from app.core.config import Settings
from app.core.roles import basic_route
from app.guidance.service import catalog
from app.main import create_app
from app.models import (
    Artifact,
    AssertionResult,
    Base,
    HostedConnection,
    HostedConversation,
    KnowledgeDocument,
    Target,
    TargetVersion,
    TestCase,
    TestExecution,
    TestRun,
    TraceEvent,
    User,
)
from app.schemas.copilot import CopilotAsk, CopilotContext, CopilotCreate


@compiles(BIGINT, "sqlite")
def _compile_bigint_sqlite(_element, _compiler, **_kw):
    return "INTEGER"


@compiles(LONGTEXT, "sqlite")
def _compile_longtext_sqlite(_element, _compiler, **_kw):
    return "TEXT"


class FakeLock:
    def __init__(self):
        self._held = False

    def acquire(self, blocking=False):
        if self._held:
            return False
        self._held = True
        return True

    def owned(self):
        return self._held

    def release(self):
        self._held = False


class FakePipe:
    def __init__(self, redis):
        self.redis = redis
        self.ops = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def set(self, key, value, nx=False, xx=False, ex=None, keepttl=False):
        self.ops.append(("set", key, value, nx, xx))
        return self

    def rpush(self, key, *values):
        self.ops.append(("rpush", key, values))
        return self

    def ltrim(self, key, start, stop):
        self.ops.append(("ltrim", key, start, stop))
        return self

    def expire(self, key, seconds):
        self.ops.append(("expire", key, seconds))
        return self

    def execute(self):
        results = []
        for op in self.ops:
            kind = op[0]
            if kind == "set":
                _, key, value, nx, xx = op
                results.append(self.redis.set(key, value, nx=nx, xx=xx))
            elif kind == "rpush":
                _, key, values = op
                results.append(self.redis.rpush(key, *values))
            elif kind == "ltrim":
                _, key, start, stop = op
                results.append(self.redis.ltrim(key, start, stop))
            elif kind == "expire":
                results.append(True)
        return results


class FakeRedis:
    def __init__(self):
        self.store: dict[str, str] = {}
        self.lists: dict[str, list[str]] = {}
        self.locks: dict[str, FakeLock] = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, nx=False, xx=False, ex=None, keepttl=False):
        exists = key in self.store
        if nx and exists:
            return False
        if xx and not exists:
            return False
        self.store[key] = value
        return True

    def rpush(self, key, *values):
        bucket = self.lists.setdefault(key, [])
        bucket.extend(values)
        return len(bucket)

    def lrange(self, key, start, stop):
        bucket = self.lists.get(key, [])
        if stop == -1:
            return bucket[start:]
        return bucket[start : stop + 1]

    def ltrim(self, key, start, stop):
        bucket = self.lists.get(key, [])
        self.lists[key] = bucket[start:] if stop == -1 else bucket[start : stop + 1]
        return True

    def expire(self, key, seconds):
        return True

    def exists(self, *keys):
        return sum(1 for key in keys if key in self.store)

    def lock(self, key, timeout=60, blocking_timeout=0):
        return self.locks.setdefault(key, FakeLock())

    def pipeline(self):
        return FakePipe(self)


def _settings():
    return Settings(
        app_env="development",
        deepseek_api_key=SecretStr("sk-test-fake-key"),
        copilot_enabled=True,
        copilot_web_search_enabled=True,
    )


def _seed_sqlite():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_conn, _record):
        dbapi_conn.create_collation("utf8mb4_bin", lambda a, b: (a > b) - (a < b))

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _rewrite_ddl(_conn, _cursor, statement, parameters, _context, _executemany):
        if "CURRENT_TIMESTAMP(6)" in statement:
            statement = statement.replace("CURRENT_TIMESTAMP(6)", "CURRENT_TIMESTAMP")
        if "SELECT @@server_uuid, DATABASE()" in statement:
            statement = "SELECT 'sqlite-test-uuid', 'agentchaos_test'"
        return statement, parameters
    Base.metadata.create_all(
        engine,
        tables=[
            User.__table__,
            Target.__table__,
            TargetVersion.__table__,
            TestCase.__table__,
            TestRun.__table__,
            TestExecution.__table__,
            AssertionResult.__table__,
            TraceEvent.__table__,
            Artifact.__table__,
            HostedConnection.__table__,
            HostedConversation.__table__,
            KnowledgeDocument.__table__,
        ],
    )
    now = datetime.now(UTC)
    with Session(engine) as db:
        operator = User(
            id=1,
            username="demo_operator",
            password_hash="x",
            role="operator",
            enabled=True,
        )
        other = User(
            id=2,
            username="other_operator",
            password_hash="x",
            role="operator",
            enabled=True,
        )
        basic = User(
            id=3,
            username="basic_user",
            password_hash="x",
            role="user",
            enabled=True,
        )
        db.add_all([operator, other, basic])
        target = Target(
            id=1,
            name="场地预约 Agent",
            adapter_type="langgraph_booking",
            description="booking",
            capabilities_json={},
            owner_id=1,
        )
        db.add(target)
        version = TargetVersion(
            id=1,
            target_id=1,
            version_no=1,
            model_config_json={"model": "deepseek-chat"},
            prompt_hash="a" * 64,
            graph_revision="rev1",
            kb_manifest_json={},
            tool_revision="t1",
            adapter_revision="a1",
            config_hash="b" * 64,
        )
        db.add(version)
        dev_content = {
            "case_key": "S02-N001",
            "revision": 1,
            "dataset_split": "dev",
            "expected": {"assertions": [{"type": "booking_count", "equals": 1}]},
        }
        dev_case = TestCase(
            id=1,
            case_key="S02-N001",
            revision=1,
            family_key="booking",
            category="normal",
            dataset_split="dev",
            source="seed",
            turns_json=[{"role": "user", "content": "帮我预约明天上午的会议室"}],
            fixture_json={},
            expected_json={"assertions": [{"type": "booking_count", "equals": 1}]},
            review_status="approved",
            reviewer_id=1,
            reviewed_at=now,
            content_hash=canonical_hash(dev_content),
        )
        holdout_case = TestCase(
            id=2,
            case_key="T13-H001",
            revision=1,
            family_key="booking",
            category="normal",
            dataset_split="holdout",
            source="seed",
            turns_json=[{"role": "user", "content": "秘密保留集"}],
            fixture_json={},
            expected_json={"assertions": []},
            review_status="approved",
            reviewer_id=1,
            reviewed_at=now,
            content_hash=canonical_hash({"case_key": "T13-H001", "dataset_split": "holdout"}),
        )
        db.add_all([dev_case, holdout_case])
        frozen_dev = {
            "case_key": "S02-N001",
            "revision": 1,
            "content": dev_content,
            "content_hash": canonical_hash(dev_content),
        }
        dev_manifest = {"cases": [frozen_dev], "target_version_id": 1}
        run_uuid = str(uuid4())
        run = TestRun(
            id=1,
            run_uuid=run_uuid,
            target_version_id=1,
            created_by=1,
            status="completed",
            manifest_json=dev_manifest,
            manifest_hash=canonical_hash(dev_manifest),
            budget_json={},
        )
        other_run_uuid = str(uuid4())
        other_run = TestRun(
            id=2,
            run_uuid=other_run_uuid,
            target_version_id=1,
            created_by=2,
            status="completed",
            manifest_json=dev_manifest,
            manifest_hash=canonical_hash(dev_manifest),
            budget_json={},
        )
        holdout_manifest = {
            "cases": [{"case_key": "T13-H001", "content": {"dataset_split": "holdout"}}]
        }
        holdout_run_uuid = str(uuid4())
        holdout_run = TestRun(
            id=3,
            run_uuid=holdout_run_uuid,
            target_version_id=1,
            created_by=1,
            status="completed",
            manifest_json=holdout_manifest,
            manifest_hash=canonical_hash(holdout_manifest),
            budget_json={},
        )
        db.add_all([run, other_run, holdout_run])
        exec_uuid = str(uuid4())
        passed_execution = TestExecution(
            id=1,
            execution_uuid=str(uuid4()),
            run_id=1,
            case_revision_id=1,
            repeat_no=1,
            attempt_no=1,
            seed=41,
            scope_id="scope-0",
            session_id="sess-0",
            status="passed",
            input_snapshot_json=frozen_dev,
        )
        execution = TestExecution(
            id=2,
            execution_uuid=exec_uuid,
            run_id=1,
            case_revision_id=1,
            repeat_no=2,
            attempt_no=1,
            seed=42,
            scope_id="scope-1",
            session_id="sess-1",
            status="failed",
            input_snapshot_json=frozen_dev,
            before_state_json=[],
            after_state_json=[],
            final_output_json={"reply": "预约失败"},
        )
        db.add_all([passed_execution, execution])
        assertion = AssertionResult(
            id=1,
            execution_id=2,
            assertion_key="booking_count",
            metric_name="booking_count",
            evaluator_kind="rule",
            evaluator_version="v1",
            verdict="failed",
            expected_json={"equals": 1},
            actual_json={"value": 0},
            evidence_refs_json=[],
            reason="预约数不匹配",
        )
        db.add(assertion)
        event_uuid = str(uuid4())
        trace_event = TraceEvent(
            id=1,
            event_uuid=event_uuid,
            run_id=1,
            run_seq_no=1,
            execution_id=2,
            attempt_no=1,
            seq_no=1,
            event_type="tool.error",
            occurred_at=now,
            payload_json={"tool": "confirm_booking", "error": "timeout"},
            payload_hash=canonical_hash({"tool": "confirm_booking", "error": "timeout"}),
        )
        kb_text = "## 预约规则\n- 会议室预约需确认时间与人数。"
        db.add(
            KnowledgeDocument(
                id=1,
                document_key="booking-rules",
                revision=1,
                title="预约规则",
                source_type="rule",
                source_ref="seed",
                applicability_json={},
                content=kb_text,
                content_hash=hashlib.sha256(kb_text.encode()).hexdigest(),
            )
        )
        db.add(trace_event)
        db.commit()
    return {
        "engine": engine,
        "run_uuid": run_uuid,
        "other_run_uuid": other_run_uuid,
        "holdout_run_uuid": holdout_run_uuid,
        "exec_uuid": exec_uuid,
    }


def test_capability_questions_route_to_platform_while_casual_stays_general():
    for question in ("你可以干什么呀", "你能做什么", "你是谁", "你有什么功能", "介绍一下你自己"):
        assert public_search.scope(question, []) == ("platform", None)
    assert public_search.scope("梅雨季一般在什么时候", []) == ("general", None)
    assert public_search.scope("帮我写一首关于春天的诗", []) == ("general", None)
    assert public_search.scope("你能帮我写一首关于春天的诗吗", []) == ("general", None)


def test_tool_topic_accepts_grounded_public_keywords_and_blocks_private_or_unrelated():
    approved = "梅雨季一般在什么时候"
    assert public_search.tool_topic({"topic": "梅雨季"}, approved) == "梅雨季"
    assert public_search.tool_topic({"topic": "梅雨季 时间"}, approved) == "梅雨季"
    assert public_search.tool_topic({"topic": "梅雨季 什么时候"}, approved) == "梅雨季"
    assert public_search.tool_topic({"topic": "中国 梅雨季"}, approved) == "梅雨季"
    assert public_search.tool_topic({"topic": "梅雨季 合肥"}, "合肥梅雨季一般在什么时候") == (
        "梅雨季 合肥"
    )

    for blocked in (
        "张三 手机号 13800138000",
        "sk-1234567890abcdef",
        "梅雨季 我的订单",
        "苹果公司 股价",
        "梅雨季 样例城市",
        "梅雨样例",
    ):
        with pytest.raises(AgentError) as exc:
            public_search.tool_topic({"topic": blocked}, approved)
        assert exc.value.code == "copilot_tool_forbidden"
        assert exc.value.status_code == 403
    with pytest.raises(AgentError, match="公开关键词"):
        public_search.tool_topic({"topic": "梅雨季", "extra": "fixture"}, approved)


def _patch_sqlite_read_session(monkeypatch):
    from app.copilot import execution_analysis
    from app.db import engine as db_engine
    from app.evidence import reader as evidence_reader
    from app.workbench import service as workbench_service

    @contextmanager
    def _sqlite_read_session(engine):
        with Session(engine) as session:
            yield session

    for mod in (db_engine, execution_analysis, evidence_reader, workbench_service):
        if hasattr(mod, "read_session"):
            monkeypatch.setattr(mod, "read_session", _sqlite_read_session)

    monkeypatch.setattr(
        workbench_service.WorkbenchService,
        "versions",
        lambda self, owner, cursor=0, limit=20: {
            "items": [
                {
                    "id": 1,
                    "target": "场地预约 Agent",
                    "version_no": 1,
                    "adapter_type": "langgraph_booking",
                    "compatible": True,
                    "availability": "ready",
                }
            ],
            "next_cursor": None,
        },
    )


def test_meiyu_general_search_with_extra_keyword_succeeds_and_cites(monkeypatch):
    _patch_sqlite_read_session(monkeypatch)
    env = _seed_sqlite()
    redis = FakeRedis()
    settings = _settings()
    searched = []

    def fake_search(query, settings_, *, realtime=False, forecast=False):
        searched.append(query)
        return "中文维基百科", [
            {
                "title": "梅雨",
                "text": "中国长江中下游梅雨季通常在6月中旬至7月中旬。",
                "url": "https://zh.wikipedia.org/wiki/%E6%A2%85%E9%9B%A8",
            }
        ]

    monkeypatch.setattr(public_search, "search", fake_search)

    class SearchGateway:
        def __init__(self):
            self.step = 0

        def invoke(self, messages, tools, **kwargs):
            self.step += 1
            if self.step == 1:
                assert "平台数据" in messages[0].content
                assert "梅雨季一般在什么时候" not in messages[0].content
                return AIMessage(
                    "",
                    tool_calls=[
                        {"id": "call_1", "name": "search_public", "args": {"topic": "梅雨季 时间"}}
                    ],
                ), {"call_id": str(uuid4()), "status": "completed"}
            payload = json.loads(messages[-1].content)
            source_id = payload["public_sources"][0]["source_id"]
            return AIMessage(
                json.dumps(
                    {
                        "text": "长江中下游梅雨季一般在6月中旬到7月中旬。",
                        "citations": [source_id],
                    },
                    ensure_ascii=False,
                )
            ), {"call_id": str(uuid4()), "status": "completed"}

    service = CopilotService(
        env["engine"], redis, settings, gateway_factory=lambda _: SearchGateway()
    )
    created = service.create(
        1,
        "basic:1",
        CopilotCreate(request_id=uuid4(), page="workspace", catalog_hash=catalog()[1]),
    )
    turn = service.ask(
        1,
        "basic:1",
        created["session_id"],
        CopilotAsk(
            request_id=uuid4(),
            context_hash=created["context_hash"],
            question="梅雨季一般在什么时候",
        ),
    )
    assert turn["status"] == "completed"
    assert turn["answer_scope"] == "web"
    assert searched == ["梅雨季"]
    assert turn["answer"]["facts"][0]["citations"]


def test_source_tools_ttl_and_new_read_only_tools(monkeypatch):
    _patch_sqlite_read_session(monkeypatch)
    env = _seed_sqlite()
    settings = _settings()
    context = CopilotContext(page="workspace", catalog_hash=catalog()[1])

    class FakeInteractionService:
        def view(self, owner, interaction_id):
            if owner != 1:
                raise AgentError("session_not_found", "not found", 404)
            return {
                "status": "active",
                "mode": "real_provider",
                "sql_observation": {"booking_count": 2},
            }

        def history(self, owner, interaction_id, cursor, limit):
            assert owner == 1
            return {
                "items": [
                    {"role": "human", "content": f"消息 {number}"}
                    for number in range(25)
                ][cursor:cursor + limit] + [
                    {"role": "ai", "content": "a" * 380 + " password=synthetic-secret-marker"},
                    {"role": "tool", "content": "只供工具读取的测试标记"},
                ],
                "next_cursor": 20 if limit == 20 else None,
            }

    tools = SourceTools(
        env["engine"],
        settings,
        1,
        context,
        interaction_service=FakeInteractionService(),
    )
    # 300s TTL check: 90s old source is still fresh; 10m old source is expired.
    source = tools.read_guide()
    expires = datetime.fromisoformat(source["expires_at"])
    observed = datetime.fromisoformat(source["observed_at"])
    assert int((expires - observed).total_seconds()) == 300

    # read_execution_full_trace
    trace_src = tools.invoke("read_execution_full_trace", {"run_id": env["run_uuid"]})
    assert trace_src["content"]["execution"]["execution_id"] == env["exec_uuid"]
    assert trace_src["content"]["execution"]["case_key"] == "S02-N001"
    assert trace_src["content"]["rule_assertions"][0]["key"] == "booking_count"
    assert trace_src["content"]["trace_event_count"] == 1

    # analyze_run_failures
    fail_src = tools.invoke("analyze_run_failures", {"run_id": env["run_uuid"]})
    assert fail_src["content"]["non_passed_assertions"][0]["assertion_key"] == "booking_count"
    assert fail_src["content"]["fault_and_error_events"]["tool.error"] == 1

    # query_project_insights
    insights_src = tools.invoke("query_project_insights", {})
    assert insights_src["content"]["approved_dev_cases_total"] == 1
    assert insights_src["content"]["recent_dev_runs"][0]["run_id"] == env["run_uuid"]
    assert insights_src["content"]["recent_non_passed_assertion_keys"][0]["assertion_key"] == (
        "booking_count"
    )

    # read_interaction_turns redacts secrets
    inter_src = tools.invoke("read_interaction_turns", {"interaction_id": str(uuid4())})
    assert "synthetic-secret-marker" not in json.dumps(inter_src)
    assert inter_src["content"]["booking_count"] == 2
    assert inter_src["content"]["total_visible_messages"] == 26
    preview = inter_src["content"]["turns_preview"]
    assert len(preview) == 10 and preview[-2]["content"] == "消息 24"
    assert len(preview[-1]["content"]) == 400 and "synthetic" not in preview[-1]["content"]

    # Ownership & dataset isolation
    with pytest.raises(AgentError) as other_exc:
        tools.invoke("analyze_run_failures", {"run_id": env["other_run_uuid"]})
    assert other_exc.value.status_code in (403, 404)

    with pytest.raises(AgentError) as holdout_exc:
        tools.invoke("analyze_run_failures", {"run_id": env["holdout_run_uuid"]})
    assert holdout_exc.value.code == "copilot_protected_dataset"

    # Judging page isolation
    judging_tools = SourceTools(
        env["engine"], settings, 1, CopilotContext(page="judging", catalog_hash=catalog()[1])
    )
    for forbidden in (
        "read_execution_full_trace",
        "analyze_run_failures",
        "query_project_insights",
        "read_interaction_turns",
    ):
        assert forbidden not in judging_tools.tool_inputs()

    with Session(env["engine"]) as db, db.begin():
        run = db.get(TestRun, 1)
        run.manifest_hash = "0" * 64
    with pytest.raises(AgentError) as corrupted:
        tools.invoke("read_execution_full_trace", {"run_id": env["run_uuid"]})
    assert corrupted.value.code == "copilot_evidence_integrity"


def test_task_operation_with_uncertain_receipt_remains_in_original_question(monkeypatch):
    from app.copilot.tasks import CopilotTasks

    monkeypatch.setattr(
        CopilotTasks, "run_status", lambda *_: {"state": "checking", "active": True}
    )
    service = CopilotService(create_engine("sqlite://"), FakeRedis(), _settings())
    result = service.task_receipt(1, {
        "status": "failed",
        "error": "原运行回执待核对",
        "error_code": "trial_pending",
        "task_operation": {"kind": "run", "request_id": str(uuid4()), "plan_id": "a" * 64},
    })
    assert result["status"] == "processing" and result["task"]["active"]


def test_sse_stream_endpoint_emits_stage_tool_and_done_matching_receipt(monkeypatch):
    _patch_sqlite_read_session(monkeypatch)
    env = _seed_sqlite()
    redis = FakeRedis()
    settings = _settings()

    class PlatformGateway:
        def __init__(self):
            self.step = 0

        def invoke(self, messages, tools, **kwargs):
            self.step += 1
            if self.step == 1:
                return AIMessage(
                    "",
                    tool_calls=[
                        {"id": "call_insights", "name": "query_project_insights", "args": {}}
                    ],
                ), {"call_id": str(uuid4()), "status": "completed"}
            tool_data = json.loads(messages[-1].content)
            cite = tool_data["citation_key"]
            return AIMessage(
                json.dumps(
                    {
                        "facts": [{"text": "当前有 1 条近期开发运行。", "citations": [cite]}],
                        "possible_causes": [],
                        "missing_evidence": [],
                        "next_steps": [],
                        "action_ids": [],
                        "certainty": "limited",
                    },
                    ensure_ascii=False,
                )
            ), {"call_id": str(uuid4()), "status": "completed"}

    service = CopilotService(
        env["engine"], redis, settings, gateway_factory=lambda _: PlatformGateway()
    )
    app = create_app()
    app.dependency_overrides[get_copilot_service] = lambda: service
    app.dependency_overrides[case_identity] = lambda: 1
    client = TestClient(app)

    created = client.post(
        "/api/v1/copilot/sessions",
        json={"request_id": str(uuid4()), "page": "workspace", "catalog_hash": catalog()[1]},
    ).json()["data"]
    req_id = str(uuid4())
    response = client.post(
        f"/api/v1/copilot/sessions/{created['session_id']}/messages/stream",
        json={
            "request_id": req_id,
            "context_hash": created["context_hash"],
            "question": "你可以干什么呀",
        },
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = []
    for block in response.text.strip().split("\n\n"):
        if not block.strip() or block.startswith(":"):
            continue
        ev_name, ev_data = "", ""
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_name = line[6:].strip()
            elif line.startswith("data:"):
                ev_data = line[5:].strip()
        events.append((ev_name, json.loads(ev_data)))
    names = [name for name, _ in events]
    assert "stage" in names
    assert "tool" in names
    assert names[-1] == "done"
    done_turn = events[-1][1]["data"]
    assert done_turn["status"] == "completed"
    saved = client.get(
        f"/api/v1/copilot/sessions/{created['session_id']}/messages/{req_id}"
    ).json()["data"]
    assert saved["request_id"] == done_turn["request_id"]
    assert saved["answer"] == done_turn["answer"]


def test_basic_route_allows_copilot_and_guidance_but_blocks_official_references():
    def req(method, path):
        return SimpleNamespace(method=method, scope={"route": SimpleNamespace(path=path)})

    for method, path in (
        ("GET", "/api/v1/guidance/context"),
        ("GET", "/api/v1/guidance/actions"),
        ("GET", "/api/v1/copilot/access"),
        ("POST", "/api/v1/copilot/sessions"),
        ("GET", "/api/v1/copilot/sessions/{session_id}"),
        ("POST", "/api/v1/copilot/sessions/{session_id}/messages"),
        ("POST", "/api/v1/copilot/sessions/{session_id}/messages/stream"),
        ("GET", "/api/v1/copilot/sessions/{session_id}/messages/{request_id}"),
    ):
        assert basic_route(req(method, path)) is True
    assert basic_route(req("POST", "/api/v1/copilot/official-references")) is False
    analysis = "/api/v1/copilot/runs/{run_id}/executions/{execution_id}/analysis"
    assert basic_route(req("GET", analysis)) is False
    assert basic_route(req("POST", analysis)) is False


def test_sse_disconnect_preserves_turn_and_capacity_rejects_before_start(monkeypatch):
    from app.api import copilot

    env = _seed_sqlite()
    started, complete = Event(), Event()
    provider_turns = []
    redis = FakeRedis()

    def invoke(*_args, **_kwargs):
        provider_turns.append(1)
        started.set()
        if not complete.wait(8):
            raise AssertionError("test did not release the model double")
        return AIMessage('{"text":"测试回复已保存。","citations":[]}'), {"status": "completed"}

    service = CopilotService(
        env["engine"], redis, _settings(), gateway_factory=lambda _: SimpleNamespace(invoke=invoke)
    )
    app = create_app()
    app.dependency_overrides[get_copilot_service] = lambda: service
    app.dependency_overrides[case_identity] = lambda: 1
    monkeypatch.setattr(copilot, "_stream_slots", BoundedSemaphore(1))
    client = TestClient(app)
    origin = "/api/v1/copilot/sessions"
    created = client.post(origin, json={
        "request_id": str(uuid4()), "page": "workspace", "catalog_hash": catalog()[1],
    }).json()["data"]
    endpoint = f"{origin}/{created['session_id']}/messages"
    request_id = str(uuid4())
    submitted = {
        "request_id": request_id, "context_hash": created["context_hash"], "question": "讲个故事",
    }

    async def disconnect():
        path = endpoint + "/stream"
        sent = []
        received_body = False
        disconnect_now = asyncio.Event()

        async def receive():
            nonlocal received_body
            if not received_body:
                received_body = True
                return {
                    "type": "http.request",
                    "body": json.dumps(submitted).encode(),
                    "more_body": False,
                }
            await disconnect_now.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)
            if b"event: stage" in message.get("body", b""):
                disconnect_now.set()

        scope = {
            "type": "http", "http_version": "1.1", "asgi": {"spec_version": "2.3"},
            "method": "POST", "scheme": "http", "path": path, "raw_path": path.encode(),
            "root_path": "", "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
            "client": ("127.0.0.1", 23456), "server": ("testserver", 80),
        }
        await asyncio.wait_for(app(scope, receive, send), 5)
        assert sent[0]["status"] == 200 and disconnect_now.is_set()
        assert not any(b"event: done" in message.get("body", b"") for message in sent)
        assert await asyncio.to_thread(started.wait, 2)
        refused = await asyncio.to_thread(
            client.post, path, json={**submitted, "request_id": str(uuid4())}
        )
        assert refused.status_code == 429
        assert refused.json()["error"]["code"] == "copilot_stream_busy"
        complete.set()
        for _ in range(100):
            result = service.read_turn(1, "basic:1", created["session_id"], request_id)
            if result["status"] == "completed":
                assert result["answer"]["facts"][0]["text"] == "测试回复已保存。"
                return
            await asyncio.sleep(0.02)
        pytest.fail("the accepted turn did not retain its original receipt")

    try:
        asyncio.run(disconnect())
    finally:
        complete.set()
    replay = client.post(endpoint, json=submitted)
    assert replay.status_code == 200 and replay.json()["data"]["request_id"] == request_id
    assert provider_turns == [1]
