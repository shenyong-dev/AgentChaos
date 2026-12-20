"""Server-authored calibration sets. Keep the frozen judging protocol unchanged."""

import json
from datetime import UTC, datetime
from typing import Literal

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.api.calibration_runs import RunBatchRequest, run_dataset
from app.core.config import PROJECT_ROOT
from app.executors.control import advisory
from app.judging.service import JudgeService, batch_manifest, load_dataset
from app.models import Artifact
from app.schemas.judging import RequestID


class TemplateRequest(RequestID):
    scene: Literal["booking", "refund", "order", "mixed", "scientific"]
    dataset_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


def _sample(scene, index, question, reply, observation=None):
    payload = {
        "dialogue": [{"turn": 1, "user": question}],
        "dialogue_scope": "本例已提供全部对话",
        "reply": reply,
        "evidence": (
            [{"id": "record", "kind": "controlled_observation", "content": observation}]
            if observation is not None
            else []
        ),
    }
    return {
        "id": f"{scene[0].upper()}{index:03}",
        "family_key": f"{scene}-controlled-{index:02}",
        "payload": payload,
        "sample_hash": canonical_hash(payload),
        "provenance": {"kind": "new_controlled_example", "actual_agent_execution": False},
        "rule_observation": None,
    }


def templates():
    booking = load_dataset("T17B")
    content = json.loads(
        (PROJECT_ROOT / "backend/app/judging/calibration_templates.json").read_bytes()
    )
    sets = {
        scene: [_sample(scene, i, *row) for i, row in enumerate(content[scene], 1)]
        for scene in ("refund", "order")
    }
    sets["mixed"] = [
        group[i]
        for i in (7, 0, 3, 9)
        for group in (sets["refund"], sets["order"], booking["samples"])
    ]
    catalog = {"booking": booking}
    for scene, samples in sets.items():
        dataset = {
            "schema_version": "T17B-calibration-1",
            "families": len(samples),
            "view": "mixed_evidence",
            "boundary": ("混合组从三个单场景组各选 4 条，样本有重叠。" if scene == "mixed" else "")
            + "12 条编写样本，非真实 Agent 输出。6 条仅有对话，6 条附业务记录。"
            "仅按所给证据判断，不计入正式成绩。",
            "samples": samples,
        }
        catalog[scene] = {**dataset, "dataset_hash": canonical_hash(dataset)}
    return catalog


def create_from_template(
    service: JudgeService, owner: int, body: TemplateRequest | RunBatchRequest
):
    batch = str(body.request_id)
    request_hash = canonical_hash(body.model_dump(mode="json"))
    # Use the same lock and artifact format as the original fixed-dataset endpoint.
    with advisory(service.engine, "judge-create:" + batch):
        with Session(service.engine) as session:
            service.role(session, owner, "operator")
            existing = session.scalar(
                select(Artifact.id).where(
                    Artifact.kind == "judge_request",
                    Artifact.metadata_json["generation_id"].as_string() == batch,
                )
            )
        if existing:
            saved = service.read(owner, batch)
            if (
                saved["owner_id"] != owner
                or saved["frozen"].get("scene") != body.scene
                or saved["frozen"].get("request_hash") != request_hash
            ):
                raise AgentError("judge_template_conflict", "请求编号与已保存批次不一致。", 409)
            return saved
        if isinstance(body, RunBatchRequest):
            with Session(service.engine) as session:
                dataset = run_dataset(session, service.settings, owner, body)
        else:
            dataset = load_dataset("T12") if body.scene == "scientific" else templates()[body.scene]
            if dataset["dataset_hash"] != body.dataset_hash:
                raise AgentError("judge_template_changed", "样本已更新，请重新打开预览核对。", 409)
        service._append(
            owner,
            batch,
            "judge_request",
            {
                "scene": body.scene,
                "request_hash": request_hash,
                "dataset": dataset,
                "manifest": batch_manifest(service.settings, dataset),
                "created_at": datetime.now(UTC).isoformat(),
                "mode": "offline_double" if service.gateway_factory else "real_provider",
            },
            "request",
            scene=body.scene,
        )
        return service.read(owner, batch)


def list_batches(service: JudgeService, user: int):
    rows = service.page(user)
    if not rows:
        return rows
    # Only enrich the authorized page. Legacy artifacts have no scene metadata.
    batch = Artifact.metadata_json["generation_id"].as_string()
    with Session(service.engine) as session:
        scenes = dict(
            session.execute(
                select(batch, Artifact.metadata_json["scene"].as_string()).where(
                    Artifact.kind == "judge_request",
                    Artifact.run_id.is_(None),
                    batch.in_([row["batch_id"] for row in rows]),
                )
            ).all()
        )
    for row in rows:
        if scene := scenes.get(row["batch_id"]):
            row["scene"] = scene
    return rows
