"""Disposable T17B twelve-item seal controls, never real independent labels."""

from uuid import uuid4

import pytest
from agent_test_support import OfflineGateway
from langchain_core.messages import AIMessage
from pydantic import SecretStr
from test_judging import lab as lab  # noqa:F401
from test_judging import label_all

from app.agents.errors import AgentError
from app.judging import service as module
from app.judging.budget import AUTHORIZATION, PROTOCOL_AUTHORIZATION
from app.judging.service import JudgeService
from app.schemas.judging import RequestID, SealLabels


def sealed_control(lab):
    gateway = OfflineGateway()
    svc = JudgeService(*lab, dataset_task="T17B", gateway_factory=lambda *_: gateway)
    batch = svc.create(1, RequestID(request_id=uuid4()))
    label_all(svc, batch)  # Explicit mechanical test labels in this disposable database only.
    seal = svc.seal(
        2,
        batch["batch_id"],
        SealLabels(
            request_id=uuid4(),
            dataset_hash=batch["frozen"]["dataset"]["dataset_hash"],
            independent_from_judge=True,
        ),
    )
    return svc, gateway, batch, seal


def test_twelve_item_seal_is_complete_and_old_budget_cannot_pay_for_new_task(lab):
    svc, gateway, batch, seal = sealed_control(lab)
    assert len(seal["labels"]) == 12 and not gateway.calls
    real_boundary = JudgeService(*lab, dataset_task="T17B")
    with pytest.raises(AgentError) as exc:
        real_boundary.evaluate(1, batch["batch_id"], "B001", RequestID(request_id=uuid4()))
    assert exc.value.code == "judge_task_authorization"
    current = svc.read(1, batch["batch_id"])
    assert not current["results"] and len(current["labels"]) == 12
    with pytest.raises(AgentError):
        svc.read(3, batch["batch_id"])


def test_full_protocol_manifest_must_stay_frozen_before_sealing(lab):
    engine, redis, settings = lab
    svc = JudgeService(*lab, dataset_task="T17B")
    batch = svc.create(1, RequestID(request_id=uuid4()))
    label_all(svc, batch)
    changed = JudgeService(
        engine,
        redis,
        settings.model_copy(update={"judge_max_output_tokens": 1536}),
        dataset_task="T17B",
    )
    assert settings.judge_max_output_tokens != 1536
    with pytest.raises(AgentError) as exc:
        changed.seal(
            2,
            batch["batch_id"],
            SealLabels(
                request_id=uuid4(),
                dataset_hash=batch["frozen"]["dataset"]["dataset_hash"],
                independent_from_judge=True,
            ),
        )
    assert exc.value.code == "judge_protocol_changed"
    assert svc.read(1, batch["batch_id"])["seal"] is None


def test_local_approval_is_batch_bound_immutable_and_uses_its_own_budget(lab, monkeypatch):
    engine, redis, existing_settings = lab
    settings = existing_settings.model_copy(
        update={
            "app_env": "development",
            "cloud_deployment_id": "",
            "mysql_host": "127.0.0.1",
            "redis_host": "127.0.0.1",
            "judge_allow_paid_model_calls": True,
            "judge_budget_authorization_id": AUTHORIZATION,
            "judge_budget_unlimited": True,
            "judge_max_output_tokens": 1536,
            "deepseek_api_key": SecretStr("synthetic-key-only"),
            "judge_thinking": "disabled",
        }
    )
    svc = JudgeService(engine, redis, settings, dataset_task="T17B")

    def seal():
        batch = svc.create(1, RequestID(request_id=uuid4()))
        label_all(svc, batch)
        return batch["batch_id"], svc.seal(
            2,
            batch["batch_id"],
            SealLabels(
                request_id=uuid4(),
                dataset_hash=batch["frozen"]["dataset"]["dataset_hash"],
                independent_from_judge=True,
            ),
        )

    batch_id, original = seal()
    other, _ = seal()
    old_keys = [f"ac:t12:budget:{value}:judge" for value in (AUTHORIZATION, PROTOCOL_AUTHORIZATION)]
    ledgers = [redis.hgetall(key) for key in old_keys]
    approved_key = f"ac:t17b:local-approved:{batch_id}:judge"
    invoked = []

    class Gateway:
        def __init__(self, _settings, budget, **_):
            self.budget = budget

        def invoke(self, messages, _tools, **_):
            assert "PRIVATE_SENTINEL" not in str(messages)
            ticket = self.budget.reserve(100, 120)
            usage = {"input_tokens": 50, "output_tokens": 5}
            self.budget.settle(ticket, usage)
            invoked.append(ticket["call_id"])
            return AIMessage(content="{}"), {"call_id": ticket["call_id"], "usage": usage}

    monkeypatch.setattr(module, "ModelGateway", Gateway)
    try:
        assert svc.read(1, batch_id)["evaluation_access"]["code"] == "judge_task_authorization"
        with pytest.raises(AgentError, match="无法核对"):
            svc.approve_local_batch(1, batch_id, "d" * 64)
        from fastapi.testclient import TestClient
        from test_database import TEST_PASSWORD

        from app.api.judging import get_judge_service
        from app.main import create_app

        app = create_app()
        app.dependency_overrides[get_judge_service] = lambda: svc
        path = f"/api/v1/judging/calibrations/{batch_id}"
        owner = ("demo_operator", TEST_PASSWORD)
        body = {"labels_hash": original["labels_hash"], "confirmed": True, "cap_microusd": 500_000}
        with TestClient(app) as client:
            def approve(payload, actor=owner):
                return client.post(path + "/local-approval", auth=actor, json=payload)

            cloud = settings.model_copy(update={"cloud_deployment_id": "a" * 32})
            app.dependency_overrides[get_judge_service] = lambda: JudgeService(engine, redis, cloud)
            assert approve(body).status_code == 403
            assert not redis.exists(approved_key)
            app.dependency_overrides[get_judge_service] = lambda: svc
            access = client.get(path, auth=owner).json()["data"]["evaluation_access"]
            assert access["can_approve_local"] and access["local_cap_microusd"] == 500_000
            assert approve(body, ("demo_reviewer", TEST_PASSWORD)).status_code == 403
            assert approve(body | {"confirmed": False}).status_code in (400, 422)
            assert approve(body | {"cap_microusd": 1}).status_code == 409
            assert approve(body | {"labels_hash": "d" * 64}).status_code == 409
            assert not redis.exists(approved_key)
            assert approve(body).json()["data"]["evaluation_access"]["allowed"]
            assert approve(body).status_code == 200
        grant = redis.hgetall(approved_key)
        assert not invoked
        assert svc.read(1, batch_id)["evaluation_access"]["allowed"]
        assert not svc.read(1, other)["evaluation_access"]["allowed"]
        assert redis.hgetall(approved_key) == grant
        assert svc.read(1, batch_id)["seal"] == original
        sid = "B001"
        request = RequestID(request_id=uuid4())
        evaluation = svc.evaluate(1, batch_id, sid, request)
        assert svc.evaluate(1, batch_id, sid, request) == evaluation and len(invoked) == 1
        posted = redis.hgetall(approved_key)
        assert posted[b"calls_started"] == b"1"
        svc.approve_local_batch(1, batch_id, original["labels_hash"])
        assert redis.hgetall(approved_key) == posted
        assert ledgers == [redis.hgetall(key) for key in old_keys]
        redis.delete(approved_key)
        svc.approve_local_batch(1, batch_id, original["labels_hash"])
        assert not redis.exists(approved_key)
        assert svc.read(1, batch_id)["evaluation_access"]["code"] == "judge_budget_unavailable"
    finally:
        keys = list(redis.scan_iter(approved_key + "*"))
        if keys:
            redis.delete(*keys)
