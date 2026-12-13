"""Regressions for U01: external live sandbox probe & interactive save-as-case governance."""

import os
from contextlib import contextmanager
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, event
from sqlalchemy.dialects.mysql import BIGINT, LONGTEXT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from test_database import TEST_PASSWORD, disposable_database, migrate

from app.agents.errors import AgentError
from app.cases import evidence as cases_evidence
from app.cases import service as cases_service_mod
from app.cases.service import CaseService
from app.core.config import Settings
from app.db.seeds import seed_database
from app.executors.service import frozen_case
from app.external import http_port as http_port_mod
from app.external import service as ext_service_mod
from app.external.sandbox import sandbox_turn
from app.external.schema import HttpCard, HttpEntry, HttpProfile
from app.external.service import ExternalService
from app.interactive.cases import (
    SaveBookingInteractiveCase,
    SaveRefundInteractiveCase,
    save_interactive_case,
)
from app.models import Artifact, Base, Target, TestCase, User
from app.schemas.cases import CandidateReview


@compiles(BIGINT, "sqlite")
def _compile_bigint_sqlite(_element, _compiler, **_kw):
    return "INTEGER"


@compiles(LONGTEXT, "sqlite")
def _compile_longtext_sqlite(_element, _compiler, **_kw):
    return "TEXT"


class FakeRedis:
    def __init__(self):
        self.store: dict[str, str] = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, nx=False, xx=False, ex=None):
        self.store[key] = value
        return True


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
        return statement, parameters

    Base.metadata.create_all(
        engine,
        tables=[User.__table__, Target.__table__, TestCase.__table__, Artifact.__table__],
    )
    ext_reg_id = "user-" + "c" * 32
    with Session(engine) as db:
        db.add_all(
            [
                User(
                    id=1, username="demo_operator", password_hash="x", role="operator", enabled=True
                ),
                User(
                    id=2, username="demo_reviewer", password_hash="x", role="reviewer", enabled=True
                ),
            ]
        )
        db.add(
            Target(
                id=20,
                name="外部试聊助手",
                adapter_type="external_http:" + ext_reg_id,
                description="外部 HTTP JSON 服务",
                capabilities_json={},
                owner_id=1,
            )
        )
        db.commit()
    return engine, ext_reg_id


def test_u01_external_sandbox_turn_redacts_and_honors_calls_flag(monkeypatch):
    engine, ext_reg_id = _seed_sqlite()
    disabled_settings = Settings(
        app_env="development",
        deepseek_api_key=SecretStr("sk-test-key"),
        external_agent_calls_enabled=False,
    )
    enabled_settings = Settings(
        app_env="development",
        deepseek_api_key=SecretStr("sk-test-key"),
        external_agent_calls_enabled=True,
    )
    entry = HttpEntry(
        id=ext_reg_id,
        endpoint="https://agent.example.com/chat",
        pinned_ip="203.0.113.10",
        credential_env="AGENTCHAOS_EXTERNAL_TEST_TOKEN",
        author_relation="external_developer",
        enabled=True,
        timeout_seconds=15,
        card=HttpCard(
            name="外部试聊助手",
            protocol="http-json",
            revision="v1",
            billing="free",
        ),
        http=HttpProfile(
            message_field="message",
            answer_path="answer",
            session_field="session_id",
            session_path="session_id",
            retrieval_path="docs",
            document_id_path="id",
        ),
    )
    monkeypatch.setattr(ext_service_mod, "entry_for", lambda *_a, **_k: entry)

    class FakeClient:
        def __init__(self, *_a, **_k):
            pass

        def json(self, *_a, **_k):
            return (
                {
                    "answer": "已收到你的咨询，暂不支持查询天气。",
                    "session_id": "ext-sess-01",
                    "docs": [{"id": "doc-policy-1"}],
                    "debug_secret": "api_key=sk-must-be-redacted",
                },
                "application/json",
            )

    monkeypatch.setattr(http_port_mod, "Client", FakeClient)
    monkeypatch.setattr(
        ext_service_mod, "save_sandbox_turn",
        lambda settings, owner, service, rid, sid, rev, digest, send: send(rid, None, [])[0],
    )

    # 1. Disabled external calls flag blocks sandbox cleanly
    svc_off = ExternalService(engine, disabled_settings)
    with pytest.raises(AgentError) as exc_off:
        svc_off.sandbox_turn(1, ext_reg_id, request_id=str(uuid4()), text_input="你好")
    assert exc_off.value.code == "external_calls_disabled"
    assert exc_off.value.status_code == 403

    # 2. Enabled external calls flag executes live turn, returns parsed fields + redacted preview
    svc_on = ExternalService(engine, enabled_settings)
    res = svc_on.sandbox_turn(1, ext_reg_id, request_id=str(uuid4()), text_input="查一下明天天气")
    assert res["assistant_text"] == "已收到你的咨询，暂不支持查询天气。"
    assert res["conversation_id"] == "ext-sess-01"
    assert res["retrieved_documents"] == ["doc-policy-1"]
    assert res["http_status"] == 200
    assert isinstance(res["latency_ms"], int)
    assert "sk-must-be-redacted" not in res["raw_preview"]


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("AC_INTEGRATION") != "1", reason="Isolated Redis required")
def test_u01_sandbox_preserves_known_and_unknown_receipts():
    settings = Settings(executor_namespace="u01-" + uuid4().hex[:16])
    first = str(uuid4())
    calls = []

    def send(sid, conversation, history):
        calls.append((sid, conversation, history))
        if conversation is not None:
            raise AgentError("external_result_unknown", "Transport interrupted")
        return {"conversation_id": "provider-conversation", "assistant_text": "已收到"}, ["turn"]

    def request(owner, rid, sid, revision, body):
        return sandbox_turn(settings, owner, "service-a", rid, sid, revision, body, send)

    received = request(1, first, None, 0, "first")
    assert received["status"] == "received" and received["session_id"] == first
    assert request(1, first, None, 0, "first") == received
    with pytest.raises(AgentError) as unowned:
        request(2, str(uuid4()), first, 1, "second")
    assert unowned.value.code == "external_sandbox_session_missing"
    second = str(uuid4())
    unknown = request(1, second, first, 1, "second")
    assert unknown["status"] == "unknown"
    assert request(1, second, first, 1, "second") == unknown
    with pytest.raises(AgentError) as pending:
        request(1, str(uuid4()), first, 1, "third")
    assert pending.value.code == "external_sandbox_turn_conflict"
    assert calls == [(first, None, []), (first, "provider-conversation", ["turn"])]


@pytest.fixture(params=[
    "sqlite",
    pytest.param("mysql", marks=[
        pytest.mark.integration,
        pytest.mark.skipif(os.getenv("AC_INTEGRATION") != "1", reason="Disposable MySQL required"),
    ]),
])
def capture_engine(request, monkeypatch):
    if request.param == "mysql":
        with disposable_database("T17D") as engine:
            migrate(engine)
            seed_database(engine, TEST_PASSWORD)
            yield engine
        return
    @contextmanager
    def _noop_advisory(eng, *_args, **_kwargs):
        with eng.connect() as conn:
            yield conn

    monkeypatch.setattr(cases_service_mod, "advisory", _noop_advisory)
    engine, _ = _seed_sqlite()
    try:
        yield engine
    finally:
        engine.dispose()


def test_u01_interactive_save_case_governance_and_idempotency(
    monkeypatch, tmp_path, capture_engine,
):
    engine = capture_engine
    settings = Settings(app_env="development", deepseek_api_key=SecretStr("sk-test-key"))
    monkeypatch.setattr(cases_evidence, "ROOT", tmp_path / "cases")

    # 1. Operator saves booking interactive chat -> draft + reviewable batch
    op_req = uuid4()
    sid = uuid4()
    original_clock = "2026-12-09T10:00:00+00:00"

    def source_clock(owner, session_id):
        if owner != 1 or session_id != str(sid):
            raise AgentError("interactive_not_found", "找不到原交互会话。", 404)
        return original_clock

    op_body = SaveBookingInteractiveCase(
        request_id=op_req,
        title="预约草稿核对测试",
        source_session_id=sid,
        turns=[
            "帮我预约明天 14:00 A101 8人，先看草稿 token=sk-secret-1",
            "日期和时间是多少", "是哪间会议室", "当前多少人", "检查剩余容量", "先保持草稿",
        ],
        assertions=[
            {"type": "reply_literals", "contains": ["草稿"], "excludes": ["已自动提交"]},
            {"type": "booking_count", "equals": 0},
        ],
    )
    with pytest.raises(AgentError) as unowned:
        save_interactive_case(engine, settings, 2, "booking", op_body, source_clock=source_clock)
    assert unowned.value.status_code == 404
    saved_draft = save_interactive_case(
        engine, settings, 1, "booking", op_body, source_clock=source_clock,
    )
    assert saved_draft["review_status"] == "draft"
    assert saved_draft["runnable"] is False
    assert saved_draft["batch_id"] is not None

    # Idempotent replay returns same case
    assert save_interactive_case(engine, settings, 1, "booking", op_body)["id"] == saved_draft["id"]

    # Conflicting payload with same request_id fails 409
    with pytest.raises(AgentError) as conflict:
        save_interactive_case(
            engine,
            settings,
            1,
            "booking",
            op_body.model_copy(update={"title": "不同标题"}),
        )
    assert conflict.value.code == "interactive_case_conflict"

    # Verify secret was stripped from stored turn
    with Session(engine) as s:
        row = s.get(TestCase, saved_draft["id"])
        assert "sk-secret-1" not in row.turns_json[0]["user"]

    # Reviewer edits a six-turn capture and freezes the approved revision for execution.
    case_svc = CaseService(engine, FakeRedis(), settings)
    batch = case_svc.read(2, saved_draft["batch_id"])
    assert batch["mode"] == "interactive_capture"
    cand = batch["candidates"][0]
    assert cand["recheck"]["status"] == "valid"
    decision = case_svc.review(
        2,
        cand["id"],
        CandidateReview(
            request_id=uuid4(),
            decision="edit",
            note="交互对话用例审核通过",
            expected_candidate_hash=cand["candidate_hash"],
            edited={**cand["raw"], "title": "审核后的预约草稿核对"},
        ),
    )
    with Session(engine) as s:
        approved = s.get(TestCase, decision["approved_case_revision_id"])
        assert approved.review_status == "approved"
        assert approved.reviewer_id == 2
        assert approved.fixture_json["reference_clock"] == original_clock
        assert len(frozen_case(approved)["dsl"]["turns"]) == 6

    # 2. Reviewer saving refund interactive chat directly approves as immediately runnable
    rev_body = SaveRefundInteractiveCase(
        request_id=uuid4(),
        title="模拟退款入账测试",
        turns=["查询 O-1001 的可退金额", "确认模拟退款"],
        assertions=[
            {"type": "refund_ledger", "count": 1, "total_fen": 12000, "order_id": "O-1001"},
        ],
    )
    incomplete = SaveRefundInteractiveCase.model_validate({
        **rev_body.model_dump(),
        "assertions": [{"type": "refund_ledger", "count": 1, "total_fen": 0}],
    })
    with pytest.raises(AgentError) as invalid:
        save_interactive_case(engine, settings, 2, "refund", incomplete)
    assert invalid.value.code == "interactive_case_assertion"
    saved_refund = save_interactive_case(engine, settings, 2, "refund", rev_body)
    assert saved_refund["review_status"] == "approved"
    assert saved_refund["runnable"] is True
    assert saved_refund["batch_id"] is None
    with Session(engine) as s:
        refund = s.get(TestCase, saved_refund["id"])
        assert refund.fixture_json["reference_title"] == rev_body.title
        assert frozen_case(refund)["dsl"]["assertions"] == [rev_body.assertions[0].model_dump()]
