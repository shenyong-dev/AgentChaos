"""Phase 2 S02 Batch 2 regressions: MySQL durable sessions/turns & LLM task intent confirmation."""

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from pydantic import SecretStr
from sqlalchemy import create_engine, event, inspect, select
from sqlalchemy.dialects.mysql import BIGINT, LONGTEXT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.api.cases import case_identity
from app.api.copilot import get_copilot_service
from app.copilot import intent as copilot_intent
from app.copilot.service import CopilotService
from app.copilot.tasks import CopilotTasks, TaskRequest, task_request
from app.core.config import Settings
from app.core.roles import basic_route
from app.guidance.service import catalog
from app.main import create_app
from app.models import (
    Artifact,
    AssertionResult,
    Base,
    CopilotSessionRecord,
    CopilotTurnRecord,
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

    def flush(self):
        self.store.clear()
        self.lists.clear()

    def get(self, key):
        return self.store.get(key)

    def hgetall(self, key):
        return {}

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
            CopilotSessionRecord.__table__,
            CopilotTurnRecord.__table__,
        ],
    )
    now = datetime.now(UTC)
    with Session(engine) as db:
        db.add_all(
            [
                User(
                    id=1, username="demo_operator", password_hash="x", role="operator", enabled=True
                ),
                User(
                    id=2,
                    username="other_operator",
                    password_hash="x",
                    role="operator",
                    enabled=True,
                ),
                User(id=3, username="basic_user", password_hash="x", role="user", enabled=True),
            ]
        )
        db.add(
            Target(
                id=1,
                name="场地预约 Agent",
                adapter_type="langgraph_booking",
                description="booking",
                capabilities_json={},
                owner_id=1,
            )
        )
        db.add(
            TargetVersion(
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
        )
        dev_content = {
            "case_key": "T13-N001",
            "revision": 1,
            "dataset_split": "dev",
            "expected": {"assertions": [{"type": "booking_count", "equals": 1}]},
        }
        db.add(
            TestCase(
                id=1,
                case_key="T13-N001",
                revision=1,
                family_key="booking",
                category="normal",
                dataset_split="dev",
                source="seed",
                turns_json=[{"role": "user", "content": "帮我预约明天上午的会议室"}],
                fixture_json={"fixture": "booking-default-v1"},
                expected_json={"assertions": [{"type": "booking_count", "equals": 1}]},
                review_status="approved",
                reviewer_id=1,
                reviewed_at=now,
                content_hash=canonical_hash(dev_content),
            )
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
        db.commit()
    from app.executors.service import RunService

    current_hash = RunService(engine, _settings()).current_manifest()["config_hash"]
    with Session(engine) as db:
        db.get(TargetVersion, 1).config_hash = current_hash
        frozen_dev = {
            "case_key": "T13-N001",
            "revision": 1,
            "content": dev_content,
            "content_hash": canonical_hash(dev_content),
        }
        dev_manifest = {"cases": [frozen_dev], "target_version_id": 1}
        run_uuid = str(uuid4())
        db.add(
            TestRun(
                id=1,
                run_uuid=run_uuid,
                target_version_id=1,
                created_by=1,
                status="running",
                manifest_json=dev_manifest,
                manifest_hash=canonical_hash(dev_manifest),
                budget_json={},
            )
        )
        db.commit()
    return {"engine": engine, "run_uuid": run_uuid}


def _patch_sqlite(monkeypatch):
    from app.copilot import execution_analysis
    from app.db import engine as db_engine
    from app.evidence import reader as evidence_reader
    from app.executors import service as executors_service
    from app.workbench import service as workbench_service

    @contextmanager
    def _sqlite_read_session(engine):
        with Session(engine) as session:
            yield session

    for mod in (
        db_engine,
        execution_analysis,
        evidence_reader,
        executors_service,
        workbench_service,
    ):
        if hasattr(mod, "read_session"):
            monkeypatch.setattr(mod, "read_session", _sqlite_read_session)

    monkeypatch.setattr(
        workbench_service.WorkbenchService,
        "visible_cases",
        lambda self, session, owner: select(TestCase).where(
            TestCase.dataset_split == "dev", TestCase.review_status == "approved"
        ),
    )


def test_durable_session_survives_redis_flush_and_enforces_owner_and_idempotency(monkeypatch):
    _patch_sqlite(monkeypatch)
    env = _seed_sqlite()
    redis = FakeRedis()
    settings = _settings()
    calls = []

    class SimpleGateway:
        def invoke(self, messages, tools, **kwargs):
            calls.append(len(messages))
            payload = json.loads(messages[-1].content)
            cite = payload["source"][0]["citation_key"]
            return AIMessage(
                json.dumps(
                    {
                        "facts": [{"text": "我是测试助手小狐狸。", "citations": [cite]}],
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
        env["engine"], redis, settings, gateway_factory=lambda _: SimpleGateway()
    )
    assert service.store.enabled is True
    assert service.access(1)["durable_sessions"] is True

    created = service.create(
        1,
        "browser-a",
        CopilotCreate(request_id=uuid4(), page="workspace", catalog_hash=catalog()[1]),
    )
    req_id = uuid4()
    turn1 = service.ask(
        1,
        "browser-a",
        created["session_id"],
        CopilotAsk(
            request_id=req_id,
            context_hash=created["context_hash"],
            question="你可以干什么呀",
            context=CopilotContext(page="workspace", catalog_hash=catalog()[1]),
        ),
    )
    assert turn1["status"] == "completed"
    assert len(calls) == 1

    # Simulate Redis restart / 8h TTL expiry.
    redis.flush()

    # Owner can list durable discussions & recover both session and original receipt.
    listed = service.list_sessions(1)
    assert len(listed["items"]) == 1
    assert listed["items"][0]["session_id"] == created["session_id"]
    assert listed["items"][0]["title"] == "你可以干什么呀"
    assert listed["items"][0]["receipt_ids"] == [str(req_id)]

    # Another user cannot list or read owner 1's durable session.
    assert service.list_sessions(2)["items"] == []
    with pytest.raises(AgentError) as forbidden:
        service.read_discussion(2, "browser-b", created["session_id"])
    assert forbidden.value.code == "copilot_session_forbidden"

    # Reopening in a new browser binding recovers durable receipt and idempotency holds.
    reopened = service.read_discussion(1, "browser-new", created["session_id"])
    assert reopened["receipt_ids"] == [str(req_id)]
    recovered = service.read_turn(1, "browser-new", created["session_id"], req_id)
    assert recovered["answer"] == turn1["answer"]

    # Re-sending the same request_id after Redis flush returns original receipt without calling LLM.
    duplicate = service.ask(
        1,
        "browser-new",
        created["session_id"],
        CopilotAsk(
            request_id=req_id,
            context_hash=created["context_hash"],
            question="你可以干什么呀",
            context=CopilotContext(page="workspace", catalog_hash=catalog()[1]),
        ),
    )
    assert duplicate["request_id"] == str(req_id)
    assert len(calls) == 1

    # Conflicting question with the same request_id still raises 409.
    with pytest.raises(AgentError) as conflict:
        service.ask(
            1,
            "browser-new",
            created["session_id"],
            CopilotAsk(
                request_id=req_id,
                context_hash=created["context_hash"],
                question="换一个问题",
                context=CopilotContext(page="workspace", catalog_hash=catalog()[1]),
            ),
        )
    assert conflict.value.code == "copilot_request_conflict"

    # Continuing the restored durable session with a second question succeeds.
    turn2 = service.ask(
        1,
        "browser-new",
        created["session_id"],
        CopilotAsk(
            request_id=uuid4(),
            context_hash=created["context_hash"],
            question="你能做什么",
            context=CopilotContext(page="workspace", catalog_hash=catalog()[1]),
        ),
    )
    assert turn2["status"] == "completed"
    assert len(service.read_discussion(1, "browser-new", created["session_id"])["receipt_ids"]) == 2


def test_intent_cue_gate_and_llm_proposal_requires_explicit_confirmation(monkeypatch):
    _patch_sqlite(monkeypatch)
    env = _seed_sqlite()
    redis = FakeRedis()
    settings = _settings()

    # Cue gate: natural task requests trigger; explanatory/capability questions do not.
    assert copilot_intent.looks_like_task_request("我想测一下场地预约，跑一条用例看看效果", None)
    assert copilot_intent.looks_like_task_request("把刚才那个运行停掉吧", None)
    assert not copilot_intent.looks_like_task_request("你可以干什么呀", None)
    assert not copilot_intent.looks_like_task_request("为什么失败在哪里", None)
    assert not copilot_intent.looks_like_task_request("先别运行，告诉我怎么看证据", None)
    assert not copilot_intent.looks_like_task_request("写首小诗", TaskRequest("run", "测一下"))

    committed = []
    previewed = []
    plan_id = "d" * 64

    async def fake_preview(self, owner, goal, version_id, case_id, request_id):
        previewed.append(request_id)
        return {
            "ready": True,
            "plan_id": plan_id,
            "checks": [],
            "blockers": [],
        }

    async def fake_commit(self, owner, commit, *, trial_approved=False, authorize=None):
        committed.append((commit.plan_id, commit.request_id))

    def fake_run_status(self, owner, commit):
        return {
            "kind": "run",
            "state": "queued",
            "summary": "运行已创建，正在等待执行器。",
            "active": True,
            "run_id": env["run_uuid"],
            "items": [],
        }

    monkeypatch.setattr(CopilotTasks, "_preview", fake_preview)
    monkeypatch.setattr("app.workbench.workflow.WorkflowService.commit", fake_commit)
    monkeypatch.setattr(CopilotTasks, "run_status", fake_run_status)

    class IntentGateway:
        def invoke(self, messages, tools, **kwargs):
            return AIMessage(
                json.dumps(
                    {
                        "intent": "run",
                        "adapter": "langgraph_booking",
                        "version_id": 1,
                        "case_key": "T13-N001",
                        "current_case": False,
                        "expected_contains": None,
                        "run_id": None,
                        "confidence": "high",
                    },
                    ensure_ascii=False,
                )
            ), {"call_id": str(uuid4()), "status": "completed"}

    service = CopilotService(
        env["engine"], redis, settings, gateway_factory=lambda _: IntentGateway()
    )
    created = service.create(
        1,
        "browser-a",
        CopilotCreate(request_id=uuid4(), page="workbench", catalog_hash=catalog()[1]),
    )
    # Step 1: Natural request -> LLM infers run -> confirm proposal, ZERO commit.
    proposal = service.ask(
        1,
        "browser-a",
        created["session_id"],
        CopilotAsk(
            request_id=uuid4(),
            context_hash=created["context_hash"],
            question="我想测一下场地预约，用版本 1 跑一下 T13-N001 看看有没有问题",
            context=CopilotContext(page="workbench", catalog_hash=catalog()[1]),
        ),
    )
    assert proposal["status"] == "completed"
    assert proposal["task"]["state"] == "confirm"
    assert "回复「确认运行」" in proposal["task"]["summary"]
    assert "confirm_action" not in proposal["task"]
    assert committed == []

    # Step 2: Explicit user confirmation ("确认运行") commits deterministically without LLM call!
    confirmed = service.ask(
        1,
        "browser-a",
        created["session_id"],
        CopilotAsk(
            request_id=uuid4(),
            context_hash=created["context_hash"],
            question="确认运行",
            confirmation_id=proposal["request_id"],
            context=CopilotContext(page="workbench", catalog_hash=catalog()[1]),
        ),
    )
    assert confirmed["status"] == "completed"
    assert confirmed["task"]["state"] == "queued"
    assert confirmed["task"]["run_id"] == env["run_uuid"]
    assert confirmed["calls"] == []
    assert committed == [(plan_id, previewed[0])]
    assert len(previewed) == 1

    stale = service.ask(
        1, "browser-other", created["session_id"], CopilotAsk(
            request_id=uuid4(), context_hash=created["context_hash"], question="确认运行",
            confirmation_id=proposal["request_id"],
            context=CopilotContext(page="workbench", catalog_hash=catalog()[1]),
        ),
    )
    assert stale["task"]["state"] == "dismissed"
    assert committed == [(plan_id, previewed[0])]


def test_low_confidence_intent_falls_back_to_normal_qa_and_user_role_cannot_trigger_tasks(
    monkeypatch,
):
    _patch_sqlite(monkeypatch)
    env = _seed_sqlite()
    redis = FakeRedis()
    settings = _settings()

    class LowConfidenceThenQAGateway:
        def __init__(self):
            self.step = 0

        def invoke(self, messages, tools, **kwargs):
            self.step += 1
            if self.step == 1 and "任务意图识别器" in messages[0].content:
                return AIMessage(
                    json.dumps(
                        {
                            "intent": "none",
                            "adapter": None,
                            "version_id": None,
                            "case_key": None,
                            "current_case": False,
                            "expected_contains": None,
                            "run_id": None,
                            "confidence": "low",
                        }
                    )
                ), {"call_id": str(uuid4()), "status": "completed"}
            payload = json.loads(messages[-1].content)
            cite = payload["source"][0]["citation_key"]
            return AIMessage(
                json.dumps(
                    {
                        "facts": [{"text": "可以在工作台查看并选择用例。", "citations": [cite]}],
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
        env["engine"], redis, settings, gateway_factory=lambda _: LowConfidenceThenQAGateway()
    )
    created = service.create(
        1,
        "browser-a",
        CopilotCreate(request_id=uuid4(), page="workspace", catalog_hash=catalog()[1]),
    )
    turn = service.ask(
        1,
        "browser-a",
        created["session_id"],
        CopilotAsk(
            request_id=uuid4(),
            context_hash=created["context_hash"],
            question="我想试跑一条用例看看流程是什么样的",
            context=CopilotContext(page="workspace", catalog_hash=catalog()[1]),
        ),
    )
    assert turn["status"] == "completed"
    assert turn["answer"] is not None
    assert turn.get("task") is None

    # Ordinary user role: GET /api/v1/copilot/sessions allowed, tasks still gated.
    list_req = SimpleNamespace(
        method="GET", scope={"route": SimpleNamespace(path="/api/v1/copilot/sessions")}
    )
    assert basic_route(list_req) is True
    app = create_app()
    app.dependency_overrides[get_copilot_service] = lambda: service
    app.dependency_overrides[case_identity] = lambda: 3
    client = TestClient(app)
    resp = client.get("/api/v1/copilot/sessions")
    assert resp.status_code == 200
    assert resp.json()["data"]["items"] == []


def test_deterministic_confirm_phrase_and_llm_cancel_proposal(monkeypatch):
    _patch_sqlite(monkeypatch)
    env = _seed_sqlite()
    redis = FakeRedis()
    settings = _settings()

    pending = TaskRequest(
        "run", "跑用例", adapter="langgraph_booking", version_id=1, case_key="T13-N001",
        needs_run_command=True,
    )
    confirmed_req = task_request("确认运行", pending)
    assert confirmed_req is not None
    assert confirmed_req.needs_run_command is False
    assert confirmed_req.case_key == "T13-N001"

    class CancelIntentGateway:
        def invoke(self, messages, tools, **kwargs):
            return AIMessage(
                json.dumps(
                    {
                        "intent": "cancel",
                        "adapter": None,
                        "version_id": None,
                        "case_key": None,
                        "current_case": False,
                        "expected_contains": None,
                        "run_id": env["run_uuid"],
                        "confidence": "high",
                    }
                )
            ), {"call_id": str(uuid4()), "status": "completed"}

    service = CopilotService(
        env["engine"], redis, settings, gateway_factory=lambda _: CancelIntentGateway()
    )
    created = service.create(
        1,
        "browser-a",
        CopilotCreate(request_id=uuid4(), page="workspace", catalog_hash=catalog()[1]),
    )
    missing = service.ask(1, "browser-a", created["session_id"], CopilotAsk(
        request_id=uuid4(), context_hash=created["context_hash"], question="帮我把刚才的运行停掉吧",
        context=CopilotContext(page="workspace", catalog_hash=catalog()[1]),
    ))
    assert missing["task"]["kind"] == "cancel"
    assert missing["task"]["state"] == "needs_input"
    cancel_proposal = service.ask(
        1,
        "browser-a",
        created["session_id"],
        CopilotAsk(
            request_id=uuid4(),
            context_hash=created["context_hash"],
            question=env["run_uuid"],
            context=CopilotContext(page="workspace", catalog_hash=catalog()[1]),
        ),
    )
    assert cancel_proposal["status"] == "completed"
    assert cancel_proposal["task"]["state"] == "confirm"
    assert cancel_proposal["calls"] == []
    assert "回复「确认取消」" in cancel_proposal["task"]["summary"]
    wrong = service.ask(1, "browser-a", created["session_id"], CopilotAsk(
        request_id=uuid4(), context_hash=created["context_hash"], question="确认运行",
        confirmation_id=cancel_proposal["request_id"],
        context=CopilotContext(page="workspace", catalog_hash=catalog()[1]),
    ))
    assert wrong["task"]["state"] == "dismissed"
    with Session(env["engine"]) as db:
        status = db.scalar(select(TestRun.status).where(TestRun.run_uuid == env["run_uuid"]))
        assert status == "running"


def test_inferred_save_needs_confirmation_after_supplying_a_literal():
    inferred = copilot_intent.decision_to_request(
        copilot_intent.TaskIntentDecision(intent="save_case", confidence="high"),
        "整理成用例", None, chat_id=str(uuid4()),
    )
    assert inferred and inferred.needs_confirmation and inferred.expected is None
    followup = task_request("期望最后一轮回复包含「欢迎」", inferred)
    assert followup and followup.expected == "欢迎" and followup.needs_confirmation
    assert task_request("确认保存", followup).kind == "confirm_missing"
    identifier = str(uuid4())
    proposed = TaskRequest(
        "save_case", "保存对话", expected="已确认「提交」", chat_id=inferred.chat_id,
        needs_confirmation=True, confirmation_id=identifier, source_turn=2,
    )
    assert task_request("确认保存用例", proposed).kind == "confirm_missing"
    assert task_request("确认运行", proposed, confirmation_id=identifier).kind == "confirm_missing"
    matching = task_request("确认保存用例", proposed, confirmation_id=identifier)
    assert matching.expected == "已确认「提交」" and matching.source_turn == 2
    assert matching.needs_confirmation is False


@pytest.mark.skipif(os.getenv("AC_INTEGRATION") != "1", reason="isolated MySQL and Redis")
def test_s02_batch2_migration_restores_legacy_discussion_and_fences_concurrent_turns(monkeypatch):
    from redis import Redis
    from test_database import TEST_PASSWORD, disposable_database, migrate

    from app.db.seeds import seed_database

    active, release = Event(), Event()
    calls = []

    class ChatDouble:
        def invoke(self, messages, tools, **kwargs):
            question = json.loads(messages[-1].content)["question"]
            calls.append(question)
            if question == "说说合肥的城市特点":
                active.set()
                assert release.wait(timeout=10)
            reply = AIMessage('{"text":"已收到这条测试问题。","citations":[]}')
            return reply, {"status": "completed"}

    with disposable_database("T17E") as engine:
        migrate(engine, revision="20261129_0013")
        seed_database(engine, TEST_PASSWORD)
        settings = Settings().model_copy(update={
            "mysql_database": engine.url.database,
            "executor_namespace": "test:s02-durable:" + uuid4().hex,
            "deepseek_api_key": SecretStr(""),
        })
        with Redis.from_url(settings.redis_url, socket_timeout=3) as redis:
            legacy = CopilotService(engine, redis, settings, gateway_factory=lambda _: ChatDouble())
            assert not legacy.store.enabled
            scope = CopilotContext(page="workspace", catalog_hash=catalog()[1])
            created = legacy.create(1, "first-browser", CopilotCreate(
                request_id=uuid4(), **scope.model_dump(),
            ))
            sid = created["session_id"]

            def body(question):
                return CopilotAsk(
                    request_id=uuid4(), context_hash=created["context_hash"],
                    question=question, context=scope,
                )

            first = body("写一句春天的诗")
            with monkeypatch.context() as historical_schema:
                # Revision 0013 predates multi-provider columns. No hosted connection was seeded.
                historical_schema.setattr("app.workbench.trials.connection", lambda *_: None)
                assert legacy.ask(1, "first-browser", sid, first)["status"] == "completed"
            migrate(engine)
            inspector = inspect(engine)
            assert {"ac_copilot_sessions", "ac_copilot_turns"} <= set(inspector.get_table_names())
            assert any(index["column_names"] == ["owner_id", "identity_stamp", "updated_at"]
                       for index in inspector.get_indexes("ac_copilot_sessions"))
            assert len(inspector.get_foreign_keys("ac_copilot_turns")) == 2
            service = CopilotService(
                engine, redis, settings, gateway_factory=lambda _: ChatDouble()
            )
            assert service.store.enabled
            imported = service.ask(1, "first-browser", sid, first)
            assert imported["request_id"] == str(first.request_id)
            original_keys = list(redis.scan_iter(match=service.key(sid) + "*"))
            if original_keys:
                redis.delete(*original_keys)
            assert service.read_turn(1, "second-browser", sid, first.request_id)["answer"]

            # Separate Redis lock namespaces exercise the shared MySQL admission boundary.
            peer = CopilotService(
                engine, redis,
                settings.model_copy(update={"executor_namespace": "peer-s02-control"}),
                gateway_factory=lambda _: ChatDouble(),
            )
            second = body("说说合肥的城市特点")
            with ThreadPoolExecutor(max_workers=1) as executor:
                pending = executor.submit(service.ask, 1, "first-browser", sid, second)
                try:
                    assert active.wait(timeout=8)
                    listing = peer.list_sessions(1)["items"][0]
                    assert listing["pending_id"] == str(second.request_id)
                    assert peer.read_discussion(1, "second-browser", sid)["pending_id"] == (
                        str(second.request_id)
                    )
                    assert peer.ask(1, "second-browser", sid, second)["status"] == "processing"
                    with pytest.raises(AgentError) as busy:
                        peer.ask(1, "second-browser", sid, body("聊聊春天"))
                    assert busy.value.code == "copilot_busy"
                finally:
                    release.set()
                assert pending.result(timeout=8)["status"] == "completed"
            assert calls == [first.question, second.question]

            processing = body("中断的测试问题")
            record = service.load(1, "first-browser", sid, discussion=True)
            service.store.begin_turn(record, {
                "request_id": str(processing.request_id), "session_id": sid,
                "question": processing.question, "question_hash": "a" * 64,
                "context_hash": created["context_hash"], "context": scope.model_dump(mode="json"),
                "created_at": (datetime.now(UTC) - timedelta(minutes=10)).isoformat(),
                "status": "processing", "error": None,
            })
            recovered = peer.read_discussion(1, "second-browser", sid)
            assert str(processing.request_id) in recovered["receipt_ids"]
            assert recovered["pending_id"] is None
            interrupted = peer.read_turn(1, "second-browser", sid, processing.request_id)
            assert interrupted["status"] == "failed" and "已中断" in interrupted["error"]
            assert not interrupted.get("retryable_question")
            assert peer.ask(1, "second-browser", sid, body("再写一句诗"))["status"] == "completed"

            with Session(engine) as db, db.begin():
                user = db.get(User, 1)
                user.auth_epoch += 1
            assert peer.list_sessions(1)["items"] == []
            with pytest.raises(AgentError) as changed:
                peer.read_turn(1, "second-browser", sid, first.request_id)
            assert changed.value.code == "copilot_session_forbidden"

        migrate(engine, direction="downgrade", revision="20261129_0013")
        assert not inspect(engine).has_table("ac_copilot_sessions")
        with Session(engine) as db:
            assert db.get(User, 1).username == "demo_operator"
        migrate(engine)
        with Session(engine) as db:
            assert db.scalar(select(CopilotSessionRecord.session_id)) is None
