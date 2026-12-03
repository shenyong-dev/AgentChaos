"""Exercise the developer analysis path with isolated evidence and a model double."""

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_copilot import lab as copilot_lab

from app.agents.errors import AgentError
from app.api.cases import case_identity
from app.api.copilot import get_copilot_service
from app.copilot.execution_analysis import external_receipts
from app.copilot.service import CopilotService
from app.evaluation.service import EvaluationService
from app.executors.service import RunService
from app.main import create_app
from app.models import AssertionResult, TestExecution, TestRun
from app.schemas.copilot import CopilotAsk
from app.schemas.runs import CreateRun

lab = copilot_lab
PRIVATE = "raw-control-secret-0c2ff"


@pytest.fixture
def selected(lab):
    engine, settings = lab["engine"], lab["settings"]
    run_id = RunService(engine, settings).create(
        1,
        CreateRun(
            request_id=uuid4(),
            target_version_id=lab["version"],
            case_revision_ids=[lab["case"]],
            repetitions=1,
            seed=1771,
            budgets={"agent_microusd": 0},
        ),
    )
    with Session(engine) as db, db.begin():
        row = db.scalar(select(TestExecution).join(TestRun).where(TestRun.run_uuid == str(run_id)))
        row.status = "failed"
        row.task_outcome = "not_fulfilled"
        row.before_state_json = []
        row.final_output_json = {"assistant_text": f"password={PRIVATE}"}
        db.add_all(
            [
                AssertionResult(
                    execution_id=row.id,
                    assertion_key="count",
                    metric_name="booking_count",
                    evaluator_kind=kind,
                    evaluator_version="analysis-control",
                    verdict=verdict,
                    expected_json={"equals": 1, "raw": PRIVATE},
                    actual_json={"value": {"active_count": 0, "secret": PRIVATE}},
                    evidence_refs_json=[],
                    reason=PRIVATE,
                )
                for kind, verdict in (("rule", "failed"), ("human", "passed"))
            ]
        )
        return run_id, row.execution_uuid


class Gateway:
    def __init__(self, *, entered=None, release=None, invalid_citation=False):
        self.calls = 0
        self.entered, self.release = entered, release
        self.invalid_citation = invalid_citation

    def invoke(self, messages, tools, **kwargs):
        self.calls += 1
        assert not tools
        assert PRIVATE not in messages[-1].content
        [source] = json.loads(messages[-1].content)["source"]
        evidence = source["content"]
        assert source["tool"] == "execution_analysis"
        assert evidence["business"]["after"] is None and evidence["task_outcome"] == "unknown"
        if self.entered:
            self.entered.set()
            assert self.release.wait(10)
        return AIMessage(
            content=json.dumps(
                {
                    "facts": [
                        {
                            "text": "保存记录显示规则未通过。",
                            "citations": [
                                "C99" if self.invalid_citation else source["citation_key"]
                            ],
                        }
                    ],
                    "possible_causes": [],
                    "missing_evidence": ["未取得业务后快照"],
                    "next_steps": [],
                    "action_ids": [],
                    "certainty": "insufficient",
                },
                ensure_ascii=False,
            )
        ), {"call_id": str(uuid4()), "status": "completed"}


def configured(lab, gateway):
    def no_embedding(*args, **kwargs):
        pytest.fail("Run analysis must use the selected execution instead of the knowledge index")

    return CopilotService(
        lab["engine"],
        lab["redis"],
        lab["settings"],
        gateway_factory=lambda _: gateway,
        rag_factory=no_embedding,
    )


def test_analysis_api_shows_evidence_then_reuses_one_explicit_result(lab, selected):
    gateway = Gateway()
    service = configured(lab, gateway)
    app = create_app()
    app.dependency_overrides.update(
        {case_identity: lambda: 1, get_copilot_service: lambda: service}
    )
    run, execution = selected
    path = f"/api/v1/copilot/runs/{run}/executions/{execution}/analysis"
    with TestClient(app) as client:
        initial = client.get(path)
        assert initial.status_code == 200
        view = initial.json()["data"]
        assert view["turn"] is None and gateway.calls == 0
        assert view["evidence"]["rules"]["total"] == 1
        assert view["evidence"]["rules"]["items"][0]["expected"] == {"equals": 1}
        assert view["evidence"]["rules"]["items"][0]["actual"] == {"active_count": 0}
        assert view["evidence"]["business"] == {"kind": "booking", "before": 0, "after": None}
        body = {"evidence_hash": view["evidence_hash"]}
        assert client.post(path, json={**body, "question": "other"}).status_code == 400
        result = client.post(path, json=body)
        assert result.status_code == 200 and PRIVATE not in result.text
        receipt = result.json()["data"]["turn"]
        assert receipt["status"] == "completed" and len(receipt["calls"]) == 1
        assert client.post(path, json=body).json()["data"]["turn"] == receipt
        assert client.get(path).json()["data"]["turn"] == receipt and gateway.calls == 1
    with pytest.raises(AgentError, match="绑定原执行"):
        service.ask(
            1,
            "basic:1",
            receipt["session_id"],
            CopilotAsk(
                request_id=uuid4(),
                context_hash=receipt["context_hash"],
                question=receipt["question"],
            ),
        )


def test_receipt_processing_is_shared_by_simultaneous_requests(lab, selected):
    entered, release = Event(), Event()
    gateway = Gateway(entered=entered, release=release)
    service = configured(lab, gateway)
    view = service.execution_analysis(1, "same-browser", *selected)
    with ThreadPoolExecutor(max_workers=1) as pool:
        request = pool.submit(
            service.execution_analysis,
            1,
            "same-browser",
            *selected,
            expected_hash=view["evidence_hash"],
        )
        try:
            assert entered.wait(10)
            pending = service.execution_analysis(
                1, "same-browser", *selected, expected_hash=view["evidence_hash"]
            )
            assert pending["turn"]["status"] == "processing" and gateway.calls == 1
        finally:
            release.set()
        assert request.result(timeout=15)["turn"]["status"] == "completed"


def test_stale_evidence_and_protected_or_mismatched_execution_reject_before_model(
    lab, selected, monkeypatch
):
    gateway = Gateway()
    service = configured(lab, gateway)
    run, execution = selected
    view = service.execution_analysis(1, "browser", *selected)
    with Session(lab["engine"]) as db, db.begin():
        row = db.scalar(select(TestExecution).where(TestExecution.execution_uuid == execution))
        row.after_state_json = []
    with pytest.raises(AgentError, match="证据已更新"):
        service.execution_analysis(1, "browser", *selected, expected_hash=view["evidence_hash"])
    assert service.execution_analysis(1, "browser", *selected)["evidence"]["business"]["after"] == 0
    with pytest.raises(AgentError) as wrong_run:
        service.execution_analysis(1, "browser", uuid4(), execution)
    assert wrong_run.value.status_code == 404
    with pytest.raises(AgentError):
        service.execution_analysis(2, "browser", *selected)
    original_owned = EvaluationService.owned

    def protected(db, owner, identifier):
        original, execution = original_owned(db, owner, identifier)
        manifest = deepcopy(original.manifest_json)
        manifest["cases"][0]["content"]["dataset_split"] = "holdout"
        return SimpleNamespace(run_uuid=original.run_uuid, manifest_json=manifest), execution

    monkeypatch.setattr(EvaluationService, "owned", staticmethod(protected))
    with pytest.raises(AgentError, match="开发集执行"):
        service.execution_analysis(1, "browser", *selected)
    assert gateway.calls == 0


def test_disabled_state_still_shows_original_evidence_and_invalid_model_citations_are_rejected(
    lab, selected
):
    idle = lab["service"].execution_analysis(1, "browser", *selected)
    assert not idle["enabled"] and idle["evidence"]["rules"]["verdict"] == "failed"
    with pytest.raises(AgentError, match="测试助手调用未启用"):
        lab["service"].execution_analysis(
            1, "browser", *selected, expected_hash=idle["evidence_hash"]
        )
    gateway = Gateway(invalid_citation=True)
    service = configured(lab, gateway)
    result = service.execution_analysis(
        1, "browser", *selected, expected_hash=idle["evidence_hash"]
    )
    assert result["turn"]["error_code"] == "copilot_reference_invalid"
    assert result["turn"]["answer"] is None and gateway.calls == 1


@pytest.mark.parametrize("kind,status", [("http_status", 400), ("timeout", None)])
def test_external_receipt_projection_keeps_failure_and_unknown_separate(kind, status):
    identifier = str(uuid4())
    failure = {
        "status": "unknown",
        "request_id": identifier,
        "error_kind": kind,
        "http_status": status,
        "reason": PRIVATE,
    }
    execution = SimpleNamespace(
        timing_json={
            "external_intents": {
                identifier: {
                    "state": "awaiting_receipt",
                    "request": {"operation": "execute", "request_id": identifier, "data": PRIVATE},
                    "transport_error": failure,
                }
            }
        }
    )
    result = external_receipts(execution, {"external_evidence": {"transport": failure}})
    assert result == {
        "received": 0,
        "unknown": 1,
        "diagnostic": {"error_kind": kind, **({"http_status": status} if status else {})},
    }
    assert PRIVATE not in json.dumps(result)
