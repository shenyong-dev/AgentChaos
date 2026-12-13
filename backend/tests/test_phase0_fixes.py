"""Phase 0 regression controls for B01-B06 fixes without requiring MySQL/Redis/network."""

import sys
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agents.versions import canonical_hash
from app.auth.admin import AdminService
from app.copilot import execution_analysis
from app.core.config import PROJECT_ROOT, Settings
from app.core.passwords import hash_password
from app.db.seeds import SeedConflict, ensure_admin_account
from app.external.adapter import ExternalAdapter
from app.external.schema import HttpEntry
from app.hosted import MODE as HOSTED_MODE
from app.hosted import PREFIX as HOSTED_PREFIX
from app.models import User
from app.reports.analysis import compare
from scripts import manage_db


def _case_hash(tag: str) -> str:
    return canonical_hash({"case": tag})


def _base_report(adapter_type: str, target_manifest: dict, *, gateway_mode: str) -> dict:
    case_hash = _case_hash("demo-case-1")
    return {
        "target": {"target_id": 10},
        "run": {
            "run_id": str(uuid4()),
            "manifest": {
                "adapter_type": adapter_type,
                "target": target_manifest,
                "cases": [{"content_hash": case_hash}],
                "repetitions": 1,
                "seed": 42,
                "fault_profile": None,
                "limits": {"max_steps": 12, "max_model_calls": 6, "concurrency": 1},
                "trace_schema": "1.3",
                "evaluation": {"version": "eval-v1"},
            },
            "budget": {
                "currency": "USD",
                "unit": "microUSD",
                "authorization_id": "personal_provider",
                "authorization_unlimited": False,
                "agent_microusd": 0,
            },
        },
        "executions": [
            {
                "execution_id": str(uuid4()),
                "case_key": "CASE-001",
                "case_hash": case_hash,
                "repeat_no": 1,
                "status": "passed",
                "attempt": 1,
                "gateway_mode": gateway_mode,
                "external_user_inputs": [],
                "evidence_integrity": {"complete": True},
                "usage": {},
                "assertions": [
                    {
                        "id": 1,
                        "evaluator_kind": "rule",
                        "evaluator_version": "eval-v1",
                        "verdict": "passed",
                        "actual": {
                            "evaluator": {"version": "eval-v1"},
                            "task_outcome": "fulfilled",
                        },
                    }
                ],
            }
        ],
        "statistics": {
            "reliability": {"numerator": 1, "denominator": 1, "rate": 1.0},
            "task_fulfilment": {"numerator": 1, "denominator": 1, "rate": 1.0},
        },
    }


def _sqlite_users_engine():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE ac_users ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "username VARCHAR(64) NOT NULL UNIQUE, "
                "role VARCHAR(32) NOT NULL, "
                "enabled BOOLEAN NOT NULL DEFAULT 1, "
                "auth_epoch INTEGER NOT NULL DEFAULT 1, "
                "model_calls_enabled BOOLEAN NOT NULL DEFAULT 0, "
                "password_hash VARCHAR(255) NOT NULL, "
                "created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL)"
            )
        )
        conn.execute(text("CREATE TABLE ac_targets (id INTEGER PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE ac_test_runs (id INTEGER PRIMARY KEY)"))
    return engine


def test_b01_hosted_execution_analysis_accepts_not_applicable_snapshot(monkeypatch):
    hosted_kind = HOSTED_PREFIX + uuid4().hex
    case_content = {
        "case_key": "HOSTED-001",
        "revision": 1,
        "dataset_split": "dev",
        "expected": {"assertions": [{"type": "reply_literals", "contains": ["ok"]}]},
    }
    frozen = {"content": case_content, "content_hash": canonical_hash(case_content)}
    manifest = {
        "adapter_type": hosted_kind,
        "cases": [frozen],
        "target": {"provider": "deepseek", "model_requested": "deepseek-chat"},
    }
    run_id = str(uuid4())
    execution_id = str(uuid4())
    run = SimpleNamespace(
        run_uuid=run_id,
        manifest_json=manifest,
        manifest_hash=canonical_hash(manifest),
    )
    execution = SimpleNamespace(
        id=7,
        execution_uuid=execution_id,
        attempt_no=1,
        status="passed",
        task_outcome="fulfilled",
        input_snapshot_json=frozen,
        timing_json={},
    )
    bundle = SimpleNamespace(
        issues=[],
        integrity_errors=[],
        complete=True,
        before={"status": "not_applicable", "reason": "hosted_text_dialogue"},
        after={"status": "not_applicable", "reason": "hosted_text_dialogue"},
        output={
            "hosted_receipt": {
                "turns": [
                    {"status": "received", "reply": "ok"},
                    {"status": "unknown", "code": "hosted_receipt_unknown"},
                ]
            }
        },
        events=[{"event_id": "evt-1", "type": "execution.completed", "run_seq": 1, "payload": {}}],
    )

    class _DummyCtx:
        def __enter__(self):
            return object()

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(execution_analysis, "read_session", lambda _engine: _DummyCtx())
    monkeypatch.setattr(execution_analysis.CaseService, "role", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        execution_analysis.EvaluationService, "owned", lambda *_a, **_kw: (run, execution)
    )
    monkeypatch.setattr(execution_analysis, "load_evidence", lambda *_a, **_kw: bundle)
    monkeypatch.setattr(
        execution_analysis,
        "saved_rules",
        lambda *_a, **_kw: {"verdict": "passed", "counts": {"passed": 1}, "items": [], "total": 1},
    )

    result = execution_analysis.execution_evidence(None, 1, run_id, execution_id)
    assert result["complete"] is True
    assert result["gaps"] == []
    assert result["task_outcome"] == "fulfilled"
    assert result["business"] == {
        "kind": "hosted",
        "status": "not_applicable",
        "turns": 2,
        "received": 1,
        "unknown": 1,
    }

    # A different adapter's placeholder does not establish hosted evidence.
    bundle.after = {"status": "not_applicable", "reason": "external_dialogue"}
    corrupted = execution_analysis.execution_evidence(None, 1, run_id, execution_id)
    assert corrupted["complete"] is False
    assert "business_after_snapshot_invalid" in corrupted["gaps"]
    assert corrupted["task_outcome"] == "unknown"

    bundle.after = deepcopy(bundle.before)
    bundle.output["hosted_receipt"]["turns"] = [{"status": "unrecognized"}]
    invalid = execution_analysis.execution_evidence(None, 1, run_id, execution_id)
    assert invalid["business"]["received"] is None
    assert "hosted_receipt_invalid" in invalid["gaps"]
    assert invalid["complete"] is False

    bundle.output = {"status": "error"}
    missing = execution_analysis.execution_evidence(None, 1, run_id, execution_id)
    assert missing["business"]["turns"] is None
    assert "hosted_receipt_missing" in missing["gaps"]
    assert missing["task_outcome"] == "unknown"

    bundle.after = None
    bundle.issues = ["business_after_snapshot_missing"]
    absent = execution_analysis.execution_evidence(None, 1, run_id, execution_id)
    assert absent["complete"] is False
    assert "business_after_snapshot_missing" in absent["gaps"]


def test_b02_compare_supports_hosted_anthropic_external_and_refund_while_keeping_booking_strict():
    hosted_kind = HOSTED_PREFIX + uuid4().hex
    hosted_manifest = {
        "adapter_type": hosted_kind,
        "provider": "deepseek",
        "model_requested": "deepseek-chat",
        "retrieval": {"mode": "not_applicable", "documents": []},
        "tools": [],
        "hosted": {"name": "v1", "temperature": 0.2, "max_output_tokens": 1024},
    }
    left = _base_report(hosted_kind, hosted_manifest, gateway_mode=HOSTED_MODE)
    left["run"]["manifest"]["credential_generation"] = 1
    right = deepcopy(left)
    right["run"]["manifest"]["target"]["hosted"]["name"] = "v2"
    left["run"]["manifest"]["target"]["prompt_hash"] = _case_hash("prompt-v1")
    right["run"]["manifest"]["target"]["prompt_hash"] = _case_hash("prompt-v2")
    matched = compare(left, right)
    assert matched["conditions_match"] is True
    assert matched["reliability_rate_delta"] == 0.0
    assert matched["target_changes"]["prompt_hash"]["right"] == _case_hash("prompt-v2")

    # Temperature change must trigger mismatch.
    diff_temp = deepcopy(left)
    diff_temp["run"]["manifest"]["target"]["hosted"]["temperature"] = 0.8
    assert compare(left, diff_temp)["conditions_match"] is False
    rotated = deepcopy(left)
    rotated["run"]["manifest"]["credential_generation"] = 2
    assert compare(left, rotated)["reliability_rate_delta"] is None

    # Anthropic / reasoning hosted models with temperature=None must not be marked missing.
    anthropic = deepcopy(left)
    anthropic["run"]["manifest"]["target"]["provider"] = "anthropic"
    anthropic["run"]["manifest"]["target"]["hosted"]["temperature"] = None
    assert compare(anthropic, deepcopy(anthropic))["conditions_match"] is True
    missing_temperature = deepcopy(anthropic)
    del missing_temperature["run"]["manifest"]["target"]["hosted"]["temperature"]
    assert compare(anthropic, missing_temperature)["reliability_rate_delta"] is None

    # External HTTP targets compare cleanly without booking-only fields.
    external_manifest = {
        "adapter_type": "external_http:demo",
        "provider": "external_service",
        "model_requested": "support-triage",
        "retrieval": {"mode": "external_evidence", "documents": []},
        "tools": [],
        "external": {
            "id": "svc-1", "protocol": "http-json", "billing": "free",
            "cost_upper_microusd": 0, "token_upper": 8192,
            "contract_hash": _case_hash("mapping-v1"),
            "entry_hash": _case_hash("service-v1"), "card": {"revision": "v1"},
        },
    }
    ext_left = _base_report("external_http:demo", external_manifest, gateway_mode="external_http")
    assert compare(ext_left, deepcopy(ext_left))["conditions_match"] is True
    ext_right = deepcopy(ext_left)
    target = ext_right["run"]["manifest"]["target"]
    target["model_requested"] = "renamed-support"
    target["external"]["entry_hash"] = _case_hash("service-v2")
    target["external"]["card"]["revision"] = "v2"
    result = compare(ext_left, ext_right)
    assert result["conditions_match"] is True
    assert result["target_changes"]["external_revision"]["right"] == "v2"
    target["external"]["token_upper"] = 4096
    assert compare(ext_left, ext_right)["reliability_rate_delta"] is None
    target["external"]["token_upper"] = 8192
    target["external"]["contract_hash"] = _case_hash("mapping-v2")
    assert compare(ext_left, ext_right)["reliability_rate_delta"] is None

    former, revised = deepcopy(ext_left), deepcopy(ext_right)
    for report in (former, revised):
        del report["run"]["manifest"]["target"]["external"]["contract_hash"]
    assert compare(former, deepcopy(former))["conditions_match"] is True
    assert compare(former, ext_left)["conditions_match"] is True
    assert compare(former, revised)["reliability_rate_delta"] is None

    # Reference refund has retrieval.mode="not_applicable" and non-empty tool contracts.
    refund_manifest = {
        "adapter_type": "reference_refund",
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com",
        "model_requested": "deepseek-flash",
        "thinking": "disabled",
        "max_output_tokens": 1024,
        "sampling": {"temperature": 0},
        "sdk_versions": {"langgraph": "1.0"},
        "retrieval": {"mode": "not_applicable", "documents": []},
        "tools": [{"name": "query_order"}],
    }
    refund_left = _base_report("reference_refund", refund_manifest, gateway_mode="real_provider")
    assert compare(refund_left, deepcopy(refund_left))["conditions_match"] is True

    # Booking targets still strictly require non-empty knowledge_documents and tool_contracts.
    booking_manifest = {
        **refund_manifest,
        "adapter_type": "langgraph_booking",
        "retrieval": {"mode": "bm25", "documents": []},
    }
    booking_left = _base_report("langgraph_booking", booking_manifest, gateway_mode="real_provider")
    booking_res = compare(booking_left, deepcopy(booking_left))
    assert booking_res["conditions_match"] is False
    assert (
        next(c for c in booking_res["checks"] if c["condition"] == "knowledge_documents")["status"]
        == "missing"
    )

    # Cross-adapter comparison must never be valid.
    assert compare(booking_left, left)["conditions_match"] is False
    booking_manifest["retrieval"] = {"mode": "not_applicable", "documents": []}
    disguised = compare(booking_left, deepcopy(booking_left))
    assert disguised["conditions_match"] is False
    assert next(c for c in disguised["checks"] if c["condition"] == "knowledge_documents")[
        "status"
    ] == "missing"


@pytest.mark.parametrize(
    "evaluator", [None, {}, "legacy", {"version": ""}, {"version": "unrecorded"}]
)
def test_same_conditions_require_recorded_rule_evaluators(evaluator):
    adapter = HOSTED_PREFIX + uuid4().hex
    report = _base_report(
        adapter,
        {
            "provider": "deepseek",
            "model_requested": "deepseek-flash",
            "retrieval": {"mode": "not_applicable", "documents": []},
            "tools": [],
            "hosted": {"temperature": 0.2, "max_output_tokens": 1024},
        },
        gateway_mode=HOSTED_MODE,
    )
    report["run"]["manifest"]["credential_generation"] = 1
    other = deepcopy(report)
    other["executions"][0]["assertions"][0]["verdict"] = "failed"
    other["statistics"]["reliability"].update(numerator=0, rate=0.0)
    assert compare(report, other)["reliability_rate_delta"] == -1.0
    for side in (report, other):
        side["executions"][0]["assertions"][0]["actual"]["evaluator"] = evaluator
    result = compare(report, other)
    observed = next(
        check for check in result["checks"] if check["condition"] == "observed_rule_evaluators"
    )
    assert observed["status"] == "missing"
    assert result["conditions_match"] is False
    assert result["reliability_rate_delta"] is None


def test_b02_external_manifest_binds_mapping_and_timeout():
    entry = HttpEntry.model_validate({
        "id": "svc-1", "endpoint": "https://example.invalid/chat", "pinned_ip": "192.0.2.1",
        "credential_env": "AGENTCHAOS_EXTERNAL_TEST", "author_relation": "project_example",
        "card": {"name": "fixture", "protocol": "http-json", "revision": "v1", "billing": "free"},
        "http": {"answer_path": "answer"},
    })

    def contract(value):
        return ExternalAdapter(None, None, "external_http:svc-1", entry=value).manifest()[
            "external"
        ]["contract_hash"]

    revision = entry.model_copy(update={"card": entry.card.model_copy(update={"revision": "v2"})})
    mapping = entry.model_copy(
        update={"http": entry.http.model_copy(update={"answer_path": "reply"})}
    )
    assert contract(entry) == contract(revision)
    assert contract(entry) != contract(mapping)
    assert contract(entry) != contract(entry.model_copy(update={"timeout_seconds": 21}))
    assert contract(entry) != contract(entry.model_copy(update={"endpoint": "https://example.invalid/v2"}))


def test_b03_compose_dispatcher_mounts_shared_local_directory():
    content = (PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8")
    dispatcher_block = content.split("  dispatcher:", 1)[1].split("  frontend:", 1)[0]
    assert "./.local:/workspace/AgentChaos/.local" in dispatcher_block


def test_b05_admin_batch_configured_aligns_with_executor_model_guard():
    engine = _sqlite_users_engine()
    try:
        settings = Settings().model_copy(
            update={
                "executor_allow_paid_model_calls": True,
                "executor_agent_budget_unlimited": True,
                "executor_budget_authorization_id": "T06-20261026-agent-open",
                "agent_model": "invalid model name",
            }
        )
        settings.deepseek_api_key = SecretStr("sk-test-key")
        service = AdminService(SimpleNamespace(engine=engine, settings=settings))
        assert service.summary()["batch_configured"] is False
        for valid_model in ("deepseek-flash", "deepseek-reasoner"):
            ok_settings = settings.model_copy(update={"agent_model": valid_model})
            ok_settings.deepseek_api_key = SecretStr("sk-test-key")
            ok_service = AdminService(SimpleNamespace(engine=engine, settings=ok_settings))
            assert ok_service.summary()["batch_configured"] is True
    finally:
        engine.dispose()


def test_b06_ensure_admin_account_is_idempotent_and_refuses_conflicts():
    engine = _sqlite_users_engine()

    @event.listens_for(engine, "connect")
    def _register_locks(dbapi_conn, _record):
        dbapi_conn.create_function("GET_LOCK", 2, lambda _name, _timeout: 1)
        dbapi_conn.create_function("RELEASE_LOCK", 1, lambda _name: 1)

    # Trigger listener registration on the existing in-memory SQLite connection.
    with engine.connect() as conn:
        conn.connection.driver_connection.create_function("GET_LOCK", 2, lambda _n, _t: 1)
        conn.connection.driver_connection.create_function("RELEASE_LOCK", 1, lambda _n: 1)
    try:
        for username in ("ab", "bad name", "Demo_Admin", "demo_operator"):
            with pytest.raises(ValueError, match="username"):
                ensure_admin_account(engine, "StrongPass#2026", username=username)
        with pytest.raises(ValueError, match="password must"):
            ensure_admin_account(engine, "short")
        with Session(engine) as session, session.begin():
            session.add(User(
                username="demo_operator", role="operator", enabled=True,
                password_hash=hash_password("DemoOnlyPass#2026"),
            ))
        with pytest.raises(SeedConflict, match="demo account password"):
            ensure_admin_account(engine, "DemoOnlyPass#2026")
        first = ensure_admin_account(engine, "StrongPass#2026")
        assert first == {"username": "demo_admin", "role": "admin", "created": True}
        second = ensure_admin_account(engine, "StrongPass#2026")
        assert second == {"username": "demo_admin", "role": "admin", "created": False}
        with pytest.raises(SeedConflict):
            ensure_admin_account(engine, "WrongPass#2026")
        with Session(engine) as session:
            user = session.scalar(select(User).where(User.username == "demo_admin"))
            assert user is not None and user.role == "admin" and user.enabled is True
    finally:
        engine.dispose()


@pytest.mark.parametrize("tty", [False, True])
def test_b06_admin_cli_refuses_unhidden_or_shared_password_input(monkeypatch, capsys, tty):
    demo_password = "cli-only-test-demo-password"
    settings = Settings().model_copy(update={"demo_seed_password": SecretStr(demo_password)})
    monkeypatch.setattr(sys, "argv", ["manage_db.py", "create-admin"])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: tty)
    monkeypatch.setattr(manage_db, "get_settings", lambda: settings)
    monkeypatch.setattr(manage_db.getpass, "getpass", lambda _: demo_password)
    monkeypatch.setattr(
        manage_db, "create_database_engine", lambda _: pytest.fail("unexpected database access")
    )
    with pytest.raises(SystemExit) as error:
        manage_db.main()
    assert error.value.code == 2
    stderr = capsys.readouterr().err
    assert ("distinct from DEMO_SEED_PASSWORD" if tty else "interactive terminal") in stderr
    assert demo_password not in stderr


def test_b06_admin_cli_sanitizes_database_errors(monkeypatch, capsys):
    engine = SimpleNamespace(dispose=lambda: None)
    synthetic_db_detail = "synthetic SQL parameter password hash"

    def failed_insert(*args, **kwargs):
        raise SQLAlchemyError(synthetic_db_detail)

    monkeypatch.setattr(sys, "argv", ["manage_db.py", "create-admin"])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(manage_db, "get_settings", lambda: Settings(_env_file=None))
    monkeypatch.setattr(manage_db.getpass, "getpass", lambda _: "cli-only-admin-password")
    monkeypatch.setattr(manage_db, "create_database_engine", lambda _: engine)
    monkeypatch.setattr(manage_db, "ensure_admin_account", failed_insert)
    with pytest.raises(SystemExit) as error:
        manage_db.main()
    assert error.value.code == 2
    stderr = capsys.readouterr().err
    assert "database" in stderr and synthetic_db_detail not in stderr
