"""Synthetic labels, disposable database and no provider calls."""

from uuid import uuid4

from agent_test_support import OfflineGateway
from fastapi.testclient import TestClient
from test_database import TEST_PASSWORD
from test_judging import lab as lab  # noqa: F401
from test_judging import label_all

from app.agents.versions import canonical_hash
from app.api.calibration_templates import templates
from app.api.judging import get_judge_service
from app.judging.service import JudgeService, load_dataset
from app.main import create_app
from app.schemas.judging import SealLabels


def test_templates_are_balanced_and_preserve_original():
    sets = templates()
    assert sets["booking"] == load_dataset("T17B")
    assert set(sets) == {"booking", "order", "refund", "mixed"}
    for dataset in sets.values():
        assert dataset.pop("dataset_hash") == canonical_hash(dataset)
        samples = dataset["samples"]
        assert len({x["id"] for x in samples}) == len(samples) == 12
        assert len({x["sample_hash"] for x in samples}) == 12
        assert sum(bool(x["payload"]["evidence"]) for x in samples) == 6
        for sample in samples:
            assert canonical_hash(sample["payload"]) == sample["sample_hash"]
            assert sample["provenance"]["actual_agent_execution"] is False
    for letter in "BRO":
        assert sum(s["id"].startswith(letter) for s in sets["mixed"]["samples"]) == 4


def test_template_preview_create_replay_and_seal(lab):
    gateway = OfflineGateway()
    svc = JudgeService(*lab, dataset_task="T17B", gateway_factory=lambda *_: gateway)
    app = create_app()
    app.dependency_overrides[get_judge_service] = lambda: svc
    path = "/api/v1/judging/calibration-templates"
    operator = ("demo_operator", TEST_PASSWORD)
    reviewer = ("demo_reviewer", TEST_PASSWORD)
    with TestClient(app) as c:
        before = svc.page(1)
        sets = c.get(path, auth=operator).json()["data"]
        assert c.get(path, auth=reviewer).status_code == 403
        body = {
            "request_id": str(uuid4()),
            "scene": "mixed",
            "dataset_hash": sets["mixed"]["dataset_hash"],
        }
        assert c.post(path, json=body, auth=reviewer).status_code == 403
        for extra in ({"scene": "invalid"}, {"samples": []}, {"labels": {}}):
            assert c.post(path, json=body | extra, auth=operator).status_code == 400
        assert c.post(path, json=body | {"scene": "order"}, auth=operator).status_code == 409
        assert svc.page(1) == before
        batch = c.post(path, json=body, auth=operator).json()["data"]
        assert batch["frozen"]["dataset"] == sets["mixed"]
        assert not batch["labels"] and not batch["results"] and not batch["seal"]
        assert c.post(path, json=body, auth=operator).json()["data"] == batch
        assert c.post(path, json=body | {"scene": "refund"}, auth=operator).status_code == 409
        assert len(svc.page(1)) == len(before) + 1
        page = "/api/v1/judging/calibrations"
        assert c.get(page, auth=reviewer).json()["data"][0]["scene"] == "mixed"
        assert c.get(page, auth=("t12_other", TEST_PASSWORD)).json()["data"] == []
        label_all(svc, batch)
        seal = svc.seal(
            2,
            batch["batch_id"],
            SealLabels(
                request_id=uuid4(),
                dataset_hash=body["dataset_hash"],
                independent_from_judge=True,
            ),
        )
        assert seal["dataset_hash"] == body["dataset_hash"]
        assert not gateway.calls


def test_scientific_booking_preview_and_frozen_cohort(lab):
    from test_judging import answer, service

    from app.judging.service import scientific_status
    from app.schemas.judging import RequestID

    svc, gateway = service(lab, [answer() for _ in range(30)])
    svc.dataset_task = "T17B"
    app = create_app()
    app.dependency_overrides[get_judge_service] = lambda: svc
    path = "/api/v1/judging/calibration-templates"
    with TestClient(app) as client:
        operator = ("demo_operator", TEST_PASSWORD)
        catalog = client.get(path, auth=operator).json()["data"]
        assert len(catalog["booking"]["samples"]) == 12
        cohort = catalog["scientific"]
        assert len(cohort["samples"]) == 30
        body = {
            "scene": "scientific",
            "request_id": str(uuid4()),
            "dataset_hash": cohort["dataset_hash"],
        }
        wrong = body | {"dataset_hash": catalog["booking"]["dataset_hash"]}
        assert client.post(path, json=wrong, auth=operator).status_code == 409
        batch = client.post(path, json=body, auth=operator).json()["data"]
        assert batch["frozen"]["dataset"] == load_dataset("T12")
        assert batch["frozen"]["manifest"]["limits"]["calls"] == 30
        assert not batch["labels"] and not gateway.calls
        assert client.post(path, json=body, auth=operator).json()["data"] == batch
    bid = batch["batch_id"]
    label_all(svc, batch)
    svc.seal(2, bid, SealLabels(
        request_id=uuid4(), dataset_hash=body["dataset_hash"], independent_from_judge=True
    ))
    for sample in cohort["samples"]:
        svc.evaluate(1, bid, sample["id"], RequestID(request_id=uuid4()))
    detail = svc.read(1, bid)
    assert len(gateway.calls) == len(detail["results"]) == 30
    assert detail["scientific"]["stage"] == "offline"
    assert not detail["scientific"]["ready"]
    # Check the policy on in-memory copies only. No control becomes real evidence.
    synthetic = detail | {"frozen": {**detail["frozen"], "mode": "real_provider"}}
    def check(**fields):
        return scientific_status(synthetic | fields, lab[2])["stage"]

    assert check() == "ready"
    assert check(seal=None) == "label"
    assert check(results={}) == "evaluate"
    assert check(pending_reviews=["J001"]) == "review"
    assert check(evaluation_protocol={"version": "old"}) == "outdated"
    assert check(statistics={"usable_assessments": 0}) == "unusable"
