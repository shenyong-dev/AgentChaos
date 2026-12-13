"""Phase 3 A01 (4-domain TargetAdapter unification) and A04 (engineering self-check & contracts)."""

import ast
import json
import os
import shutil
import subprocess
import sys
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app.adapters import (
    adapter_for,
    comparison_model_projection,
    comparison_na_flags,
    domain_of,
    evaluator_for,
    prepare_for,
    snapshot_for,
)
from app.adapters.booking import BookingAdapter
from app.adapters.refund import RefundAdapter
from app.agents.errors import AgentError
from app.api.reports import get_report_service, report_identity
from app.core.config import PROJECT_ROOT, Settings
from app.external.adapter import ExternalAdapter
from app.external.schema import Card, Entry
from app.hosted import BUSINESS_SNAPSHOT_REASON
from app.hosted.adapter import HostedAdapter
from app.main import create_app
from app.reports.service import ReportService


def test_a01_four_domain_registry_and_refund_decoupling():
    settings = Settings(_env_file=None)
    assert domain_of(None) == "booking"
    assert domain_of("langgraph_booking") == "booking"
    assert domain_of("reference_refund") == "refund"
    assert domain_of("external_http:demo_ext") == "external"
    assert domain_of("hosted_dialogue:" + "a" * 32) == "hosted"
    for invalid in ("unknown_adapter", ""):
        with pytest.raises(AgentError) as error:
            domain_of(invalid)
        assert (error.value.status_code, error.value.code) == (409, "unsupported_target_adapter")

    booking = adapter_for(None, settings, "langgraph_booking")
    refund = adapter_for(None, settings, "reference_refund")
    hosted = adapter_for(None, settings, "hosted_dialogue:" + "b" * 32)
    sample_entry = Entry(
        id="demo_ext",
        endpoint="https://example.com/agent",
        pinned_ip="93.184.216.34",
        credential_env="AGENTCHAOS_EXTERNAL_DEMO_TOKEN",
        card=Card(
            protocol="agentchaos-http-1",
            name="Demo Ext",
            revision="v1",
            side_effects=False,
            request_lookup=True,
            cancellation=True,
            cancel_before_execute=True,
            billing="free",
        ),
        enabled=True,
        author_relation="external_developer",
    )
    external = adapter_for(None, settings, "external_http:demo_ext", entry=sample_entry)

    assert isinstance(booking, BookingAdapter) and booking.domain == "booking"
    assert isinstance(refund, RefundAdapter) and refund.domain == "refund"
    assert isinstance(hosted, HostedAdapter) and hosted.domain == "hosted"
    assert isinstance(external, ExternalAdapter) and external.domain == "external"

    # RefundAdapter must not reverse-import BookingService, KnowledgeRetriever or ToolRegistry
    refund_src = (PROJECT_ROOT / "backend/app/adapters/refund.py").read_text(encoding="utf-8")
    tree = ast.parse(refund_src)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert not (
        imported & {"app.services.booking", "app.agents.retrieval", "app.agents.registry"}
    )
    refund_manifest = refund.manifest()
    assert refund_manifest["adapter_type"] == "reference_refund"
    assert refund_manifest["config_hash"]
    assert refund_manifest["retrieval"] == {"mode": "not_applicable", "documents": []}


def test_a01_stateless_evaluator_snapshot_and_comparison_work_for_archived_external():
    settings = Settings(_env_file=None)
    # Archived / deleted external service has no .agent file on disk; stateless helpers still work
    archived_ext = "external_http:user-" + "f" * 32
    ev_manifest, ev_fn = evaluator_for(archived_ext)
    assert isinstance(ev_manifest, dict) and callable(ev_fn)
    assert prepare_for(None, settings, archived_ext, "scope-1", 1) is None
    snap_ext = snapshot_for(None, settings, archived_ext, "scope-1", 1)
    assert snap_ext["status"] == "not_applicable"

    hosted_kind = "hosted_dialogue:" + "c" * 32
    h_manifest, h_fn = evaluator_for(hosted_kind)
    assert isinstance(h_manifest, dict) and callable(h_fn)
    assert prepare_for(None, settings, hosted_kind, "scope-1", 1) is None
    assert snapshot_for(None, settings, hosted_kind, "scope-1", 1) == {
        "status": "not_applicable",
        "reason": BUSINESS_SNAPSHOT_REASON,
    }

    for k in ("langgraph_booking", "reference_refund"):
        m, fn = evaluator_for(k)
        assert isinstance(m, dict) and callable(fn)

    # Model comparison projections across all 4 domains
    proj_hosted = comparison_model_projection(
        hosted_kind,
        {
            "provider": "custom",
            "model_requested": "qwen2.5:7b",
            "hosted": {
                "temperature": None,
                "max_output_tokens": 512,
                "base_url": "http://127.0.0.1:11434/v1",
            },
        },
        {"credential_generation": 2},
        retrieval_mode="not_applicable",
    )
    assert proj_hosted["temperature"] == "not_applicable"
    assert proj_hosted["base_url"] == "http://127.0.0.1:11434/v1"
    assert comparison_na_flags(hosted_kind, "not_applicable") == (True, True)
    assert comparison_na_flags(hosted_kind, "hosted_inline_snippets") == (False, True)
    assert comparison_na_flags("reference_refund", "not_applicable") == (True, False)
    assert comparison_na_flags("langgraph_booking", "not_applicable") == (False, False)


def test_a01_report_comparison_rejects_an_unrecognized_frozen_adapter(monkeypatch):
    service = ReportService(create_engine("sqlite:///:memory:"), Settings(_env_file=None))
    snapshot = {"run": {"manifest": {"adapter_type": "unrecognized_historical_adapter"}}}
    monkeypatch.setattr(service, "_snapshot", lambda *_args, **_kwargs: (None, snapshot, None))
    app = create_app()
    app.dependency_overrides[report_identity] = lambda: 1
    app.dependency_overrides[get_report_service] = lambda: service
    with TestClient(app) as client:
        result = client.get("/api/v1/reports/compare", params={"left": uuid4(), "right": uuid4()})
    assert result.status_code == 409
    assert result.json()["error"]["code"] == "unsupported_target_adapter"


def test_a04_self_check_and_openapi_check_pass():
    from scripts import export_contracts, export_openapi, self_check

    results = self_check.run_all()
    assert all(item["ok"] for item in results), results
    assert export_openapi.main(["--check"]) == 0
    assert export_contracts.main(["--check"]) == 0


def test_a04_checks_all_exported_schemas_without_writing(monkeypatch, tmp_path):
    from scripts import export_contracts, self_check

    absent = tmp_path / "absent"
    monkeypatch.setattr(export_contracts, "destination", absent)
    assert export_contracts.main(["--check"]) == 1
    assert not absent.exists()

    copies = tmp_path / "architecture"
    copies.mkdir()
    for name, _ in export_contracts.CONTRACTS:
        shutil.copyfile(PROJECT_ROOT / "docs" / "architecture" / name, copies / name)
    monkeypatch.setattr(export_contracts, "destination", copies)
    path = copies / "guidance-action.schema.json"
    path.write_text("{}", encoding="utf-8")
    ok, detail = self_check.check_active_schemas()
    assert not ok and path.name in detail
    assert path.read_text(encoding="utf-8") == "{}"


def test_a04_self_check_cli_uses_checkout_from_another_directory(tmp_path):
    env = {**os.environ, "MYSQL_HOST": "127.0.0.1", "MYSQL_PORT": "1",
           "REDIS_HOST": "127.0.0.1", "REDIS_PORT": "1"}
    env.pop("PYTHONPATH", None)
    script = PROJECT_ROOT / "backend" / "scripts" / "self_check.py"
    completed = subprocess.run(
        [sys.executable, str(script), "--json"], cwd=tmp_path, env=env,
        capture_output=True, text=True, encoding="utf-8", timeout=45, check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["ok"]
