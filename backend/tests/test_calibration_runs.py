"""Isolated SQL fixtures and an offline judge. No provider or real human labels."""

import json
from datetime import UTC, datetime
from uuid import uuid4

from agent_test_support import OfflineGateway
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from sqlalchemy.orm import Session
from test_database import TEST_PASSWORD
from test_judging import answer, label_all
from test_judging import lab as lab  # noqa: F401

from app.agents.versions import canonical_hash
from app.api.judging import get_judge_service
from app.hosted import MODE, PREFIX
from app.judging.service import JudgeService
from app.main import create_app
from app.models import Target, TargetVersion, TestCase, TestExecution, TestRun, TraceEvent
from app.schemas.judging import RequestID, SealLabels


def recorded(
    engine, *, split="dev", mode=MODE, corrupt=False, missing=False, hosted=True, long=False
):
    adapter = PREFIX + uuid4().hex if hosted else "reference_refund"
    turns = [{"user": "查订单"}, {"user": "已退款吗？"}]
    now = datetime.now(UTC)
    with Session(engine) as db, db.begin():
        target = Target(name="自建助手", adapter_type=adapter, owner_id=1)
        db.add(target)
        db.flush()
        version = TargetVersion(
            target_id=target.id,
            version_no=1,
            model_config_json={"hosted": {"name": "订单客服", "prompt": "PRIVATE_PROMPT"}},
            prompt_hash="a" * 64,
            graph_revision="v1",
            kb_manifest_json={},
            tool_revision="t1",
            adapter_revision="a1",
            config_hash=canonical_hash(adapter),
        )
        db.add(version)
        content = {
            "case_key": "USER-" + uuid4().hex,
            "dataset_split": split,
            "expected": {"private": "PRIVATE_ASSERTION"},
            "turns": turns,
        }
        case = TestCase(
            case_key=content["case_key"],
            revision=1,
            family_key="order-" + split,
            category="normal",
            dataset_split=split,
            source="seed",
            turns_json=turns,
            fixture_json={},
            expected_json=content["expected"],
            review_status="approved",
            reviewer_id=2,
            reviewed_at=now,
            content_hash=canonical_hash(content),
        )
        db.add(case)
        db.flush()
        snapshot = {"content": content, "case_revision_id": case.id, "dsl": {"turns": turns}}
        manifest = {"adapter_type": adapter, "target_version_id": version.id, "cases": [snapshot]}
        rid = str(uuid4())
        run = TestRun(
            run_uuid=rid,
            target_version_id=version.id,
            created_by=1,
            status="completed",
            manifest_json=manifest,
            manifest_hash=canonical_hash(manifest),
            budget_json={},
        )
        db.add(run)
        db.flush()
        output = {"assistant_text": None if missing else "正在处理。"}
        if long:
            output["assistant_text"] = "回复" + "\n" * 9000
        if hosted:
            output["hosted_receipt"] = {
                "turns": [
                    {
                        **turn,
                        "reply": reply,
                        "finish": "stop",
                        "status": "received",
                        "request_id": "PRIVATE_CREDENTIAL",
                    }
                    for turn, reply in zip(
                        turns,
                        ["已受理 password=PRIVATE_TEXT", output["assistant_text"]],
                        strict=True,
                    )
                ]
            }
        after = (
            []
            if hosted
            else [{"status": "pending", "request_key": "PRIVATE_ID", "amount_fen": 3000}]
        )
        execution = TestExecution(
            execution_uuid=str(uuid4()),
            run_id=run.id,
            case_revision_id=case.id,
            repeat_no=1,
            attempt_no=1 if hosted else 2,
            seed=1,
            scope_id=str(uuid4()),
            session_id=str(uuid4()),
            status="failed",
            input_snapshot_json=snapshot,
            before_state_json=[],
            after_state_json=after,
            final_output_json=output,
            timing_json={"gateway_mode": mode},
        )
        db.add(execution)
        db.flush()
        payloads = [{"kind": "execution.started"}]
        if not hosted:
            first = {
                "kind": "input.received",
                "source": "script",
                "request_id": "1",
                "text": turns[0]["user"],
            }
            payloads.extend(
                [
                    first,
                    {"kind": "execution.started"},
                    first,
                    {"kind": "input.received", "source": "recovery", "text": None},
                    {**first, "request_id": "2", "text": turns[1]["user"]},
                ]
            )
        payloads.append({"kind": "execution.completed", "output": output, "after": after})
        for i, payload in enumerate(payloads, 1):
            wrapped = {"schema_version": "1.3", "payload": payload}
            db.add(
                TraceEvent(
                    run_id=run.id,
                    execution_id=execution.id,
                    event_uuid=str(uuid4()),
                    attempt_no=1 if hosted or i <= 2 else 2,
                    seq_no=i if hosted or i <= 2 else i - 2,
                    run_seq_no=i,
                    event_type=payload["kind"],
                    payload_json=wrapped,
                    payload_hash="0" * 64 if corrupt else canonical_hash(wrapped),
                    occurred_at=now,
                )
            )
    return rid


def test_extract_from_hosted_and_platform_runs_and_blind_evaluation(lab):
    engine, _, _ = lab
    gateway = OfflineGateway()
    response = answer()
    response["support"]["evidence_refs"] = ["reply"]
    gateway.queue.append(AIMessage(content=json.dumps(response)))
    svc = JudgeService(*lab, dataset_task="T17B", gateway_factory=lambda *_: gateway)
    app = create_app()
    app.dependency_overrides[get_judge_service] = lambda: svc
    operator = ("demo_operator", TEST_PASSWORD)
    other = ("t12_other", TEST_PASSWORD)
    path = "/api/v1/judging/calibration-runs"
    run = recorded(engine)
    refund = recorded(engine, hosted=False, mode="real_provider")
    with TestClient(app) as c:

        def preview(rid, auth=operator):
            return c.get(f"{path}/{rid}", auth=auth)

        assert preview(run, other).status_code == 404
        assert preview(run, ("demo_reviewer", TEST_PASSWORD)).status_code == 403
        assert preview(recorded(engine, split="holdout")).status_code == 403
        for kwargs in (
            {"missing": True},
            {"corrupt": True},
            {"mode": "offline_test_double"},
            {"long": True},
        ):
            unavailable = preview(recorded(engine, **kwargs)).json()["data"]["items"][0]
            assert unavailable["reason"] and "sample" not in unavailable
        selections = []
        for rid in (run, refund):
            result = preview(rid)
            assert result.status_code == 200 and "PRIVATE_" not in result.text
            row = result.json()["data"]["items"][0]
            selections.append(
                {
                    "run_id": rid,
                    "execution_id": row["execution_id"],
                    "source_hash": row["source_hash"],
                }
            )
        body = {
            "request_id": str(uuid4()),
            "scene": "run",
            "selections": selections,
            "share_with_reviewers": True,
        }

        def submit(auth=operator, **change):
            return c.post(path, json=body | change, auth=auth)

        for change in (
            {"share_with_reviewers": False},
            {"selections": []},
            {"selections": selections * 2},
            {"selections": selections * 7},
            {"reply": "FORGED"},
        ):
            assert submit(**change).status_code == 400
        assert submit(other).status_code == 404
        assert submit(selections=[selections[0] | {"run_id": refund}]).status_code == 404
        assert submit(selections=[selections[0] | {"source_hash": "a" * 64}]).status_code == 409
        assert not svc.page(1)
        batch = submit().json()["data"]
        assert submit().json()["data"] == batch
        assert submit(selections=selections[:1]).status_code == 409
        dataset = batch["frozen"]["dataset"]
        a, b = dataset["samples"]
        assert a["payload"]["dialogue"][0]["assistant"].startswith("已受理")
        assert a["payload"]["dialogue"][1] == {"turn": 2, "user": "已退款吗？"}
        assert a["payload"]["reply"] == "正在处理。" and not a["payload"]["evidence"]
        assert [x["user"] for x in b["payload"]["dialogue"]] == ["查订单", "已退款吗？"]
        assert b["payload"]["evidence"][0]["content"] == [{"status": "pending", "amount_fen": 3000}]
        assert (
            not gateway.calls and not batch["labels"] and not batch["evaluation_access"]["allowed"]
        )
        label_all(svc, batch)
        svc.seal(
            2,
            batch["batch_id"],
            SealLabels(
                request_id=uuid4(),
                dataset_hash=dataset["dataset_hash"],
                independent_from_judge=True,
            ),
        )
        result = svc.evaluate(1, batch["batch_id"], a["id"], RequestID(request_id=uuid4()))
        assert result["status"] == "passed" and len(gateway.calls) == 1
        observed = gateway.calls[0][-1].content
        assert "PRIVATE_" not in observed and run not in observed
        assert json.loads(observed)["observed"] == a["payload"]
