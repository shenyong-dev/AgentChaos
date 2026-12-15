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
