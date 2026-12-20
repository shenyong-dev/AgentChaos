"""Append-only calibration, blind semantic calls and explicit disagreement decisions."""

import json
import time
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.agents.gateway import ModelGateway
from app.agents.versions import canonical_hash
from app.cases.service import CaseService
from app.core.cloud import authorized as cloud_authorized
from app.core.config import PROJECT_ROOT
from app.core.roles import permits
from app.executors.control import advisory
from app.judging import evidence
from app.judging.budget import LOCAL_BATCH_CAP, JudgeBudget, authorization
from app.judging.engine import agreement, interpret, manifest
from app.judging.protocol import messages as judge_messages
from app.judging.protocol import parse_response
from app.models import Artifact

DATASET = PROJECT_ROOT / "docs/fixtures/T12/samples.json"


def load_dataset(task="T12"):
    path = DATASET if task == "T12" else PROJECT_ROOT / "docs/fixtures/T17B/samples.json"
    if task not in ("T12", "T17B"):
        raise ValueError("Unknown calibration dataset")
    value = json.loads(path.read_bytes())
    digest = value.pop("dataset_hash")
    if canonical_hash(value) != digest or len(value["samples"]) != (30 if task == "T12" else 12):
        raise AgentError("judge_dataset_invalid", "校准样本清单或哈希不符。", 503)
    value["dataset_hash"] = digest
    for item in value["samples"]:
        if canonical_hash(item["payload"]) != item["sample_hash"]:
            raise AgentError("judge_dataset_invalid", "校准样本内容不匹配。", 503)
    return value


def batch_manifest(settings, dataset):
    protocol = manifest(settings)
    # T12 is the fixed 30-sample scientific cohort. Keep T17B and run samples at 12.
    if dataset.get("version") == "T12-calibration-v1" and dataset == load_dataset("T12"):
        protocol["limits"]["calls"] = 30
    return protocol


def scientific_status(batch, settings, *, allow_control=False):
    """Same eligibility decision for the UI and the execution judge."""
    def status(stage, reason):
        return {"ready": stage == "ready", "stage": stage, "reason": reason}

    frozen = batch["frozen"]
    dataset = frozen["dataset"]
    if dataset.get("version") != "T12-calibration-v1" or dataset != load_dataset("T12"):
        return status("practice", "日常批次不用于科研校准，请使用 30 条预约样本。")
    if frozen.get("mode") != "real_provider" and not (
        allow_control and frozen.get("mode") == "offline_double"
    ):
        return status("offline", "离线批次仅供流程验证，不可用于真实科研校准。")
    current = batch_manifest(settings, dataset)
    protocol = batch["evaluation_protocol"]
    if frozen["manifest"] != current or (protocol is not None and protocol != current):
        return status("outdated", "裁判协议已变更，请按当前协议新建科研批次。")
    ids = {row["id"] for row in dataset["samples"]}
    if not batch["seal"] or set(batch["labels"]) != ids:
        return status("label", f"请审核员标注并封存，已标注 {len(batch['labels'])} / 30 条。")
    if set(batch["results"]) != ids or not protocol:
        return status("evaluate", f"操作员核费后评价，已返回 {len(batch['results'])} / 30 条。")
    if batch["pending_reviews"]:
        return status("review", f"还有 {len(batch['pending_reviews'])} 条分歧待审核员复核。")
    if not batch["statistics"]["usable_assessments"]:
        return status("unusable", "没有有效的可比评价，请核对异常记录。")
    return status("ready", "批次符合当前裁判协议，可用于场地预约执行。")


class JudgeService:
    authenticate = CaseService.authenticate
    role = staticmethod(CaseService.role)

    def __init__(self, engine, redis, settings, *, gateway_factory=None, dataset_task="T12"):
        self.engine, self.redis, self.settings = engine, redis, settings
        self.gateway_factory = gateway_factory
        self.dataset_task = dataset_task

    def _rows(self, session, owner, batch):
        user = self.role(session, owner)
        request = session.scalar(
            select(Artifact).where(
                Artifact.kind == "judge_request",
                Artifact.run_id.is_(None),
                Artifact.metadata_json["generation_id"].as_string() == str(batch),
            )
        )
        if not request or not permits(user.role, "reviewer") and request.owner_id != owner:
            raise AgentError("judge_batch_not_found", "找不到当前身份可访问的评价批次。", 404)
        rows = list(
            session.scalars(
                select(Artifact)
                .where(
                    Artifact.owner_id == request.owner_id,
                    Artifact.kind.in_(
                        [
                            "judge_request",
                            "judge_call",
                            "judge_result",
                            "judge_label",
                            "judge_review",
                        ]
                    ),
                    Artifact.metadata_json["generation_id"].as_string() == str(batch),
                )
                .order_by(Artifact.id)
            )
        )
        return request, [(r, evidence.read(r)) for r in rows]

    def _append(self, owner, batch, kind, data, phase, **metadata):
        with Session(self.engine) as s, s.begin():
            row = evidence.append(
                s, self.settings, owner, batch, kind, data, {"phase": phase, **metadata}
            )
            return row.id

    def _protocol_compatible(self, frozen, current):
        if frozen == current:
            return True
        fixture_dir = PROJECT_ROOT / "docs/fixtures/T17B"
        try:
            maintenance = json.loads(
                (fixture_dir / "maintenance-20261129-local-authorization.json").read_bytes()
            )
            sources = current.get("sources", {})
            reviewed_sources = maintenance["current"]
            if {name: sources.get(name) for name in reviewed_sources} == reviewed_sources:
                current = {**current, "sources": {**sources, **maintenance["prior"]}}
                if frozen == current:
                    return True
            if not cloud_authorized(self.settings, "judge"):
                return False
            accounts = json.loads((fixture_dir / "maintenance-20261119-accounts.json").read_bytes())
        except (OSError, ValueError):
            return False
        # The account-aware gateway takes an optional authorization callback only
        # for Agent calls. The frozen judge protocol and all other sources match.
        reviewed = accounts["current"]
        new_sources = current.get("sources", {})
        if (
            current["gateway_hash"] != reviewed["gateway_hash"]
            or {name: new_sources.get(name) for name in reviewed["sources"]} != reviewed["sources"]
        ):
            return False
        return any(
            frozen
            == {
                **current,
                "gateway_hash": prior["gateway_hash"],
                "sources": {**new_sources, **prior["sources"]},
            }
            for prior in accounts["prior"]
        )

    @staticmethod
    def _local_scope(owner, batch, frozen, seal):
        return {
            "batch_id": str(batch),
            "owner_id": owner,
            "dataset_hash": frozen["dataset"]["dataset_hash"],
            "manifest_hash": canonical_hash(frozen["manifest"]),
            "labels_hash": seal["labels_hash"],
        }

    def _local_approval(self, batch, frozen, rows, seal):
        approvals = [
            (r.owner_id, v)
            for r, v in rows
            if r.metadata_json.get("phase") == "local_authorization"
        ]
        if not approvals:
            return None
        owner, proof = approvals[0]
        scope = self._local_scope(owner, batch, frozen, seal)
        if (
            len(approvals) != 1
            or proof.get("scope") != scope
            or proof.get("cap_microusd") != LOCAL_BATCH_CAP
        ):
            raise AgentError(
                "judge_task_authorization", "批次授权记录无法核对，请联系维护者。", 403
            )
        return canonical_hash(scope)

    def approve_local_batch(self, owner, batch, labels_hash):
        """Run from local maintenance only. Never replenish an approved batch's ledger."""
        with advisory(self.engine, "judge-batch:" + str(batch)):
            with Session(self.engine) as s:
                self.role(s, owner, "operator")
                source, rows = self._rows(s, owner, batch)
                frozen = evidence.read(source)
            schema = frozen["dataset"].get("schema_version", "T12")
            authorization(self.settings, schema, local_approval=True)
            seal = next((v for r, v in rows if r.metadata_json.get("phase") == "seal"), None)
            if (
                source.owner_id != owner
                or not schema.startswith("T17B")
                or frozen["mode"] != "real_provider"
                or not seal
                or seal["labels_hash"] != labels_hash
                or seal["dataset_hash"] != frozen["dataset"]["dataset_hash"]
                or canonical_hash(self._values(rows, "label")) != labels_hash
                or seal["manifest"] != frozen["manifest"]
                or not self._protocol_compatible(frozen["manifest"], manifest(self.settings))
            ):
                raise AgentError("judge_approval_mismatch", "批次、封存或评价定义无法核对。", 409)
            if self._local_approval(batch, frozen, rows, seal):
                return
            if any(r.kind == "judge_call" for r, _ in rows):
                raise AgentError("judge_call_incomplete", "已有调用尝试，请先查证原回执。", 409)
            scope = self._local_scope(owner, batch, frozen, seal)
            approval = canonical_hash(scope)
            budget = JudgeBudget(self.redis, self.settings, str(batch), None, approval=approval)
            initial = {b"limit": str(LOCAL_BATCH_CAP).encode(), b"approval": approval.encode()}
            with self.redis.pipeline() as pipe:
                pipe.watch(budget.key, budget.batch_key, budget.calls_key)
                current = pipe.hgetall(budget.key)
                if (current and current != initial) or pipe.exists(
                    budget.batch_key, budget.calls_key
                ):
                    raise AgentError(
                        "judge_ledger_unavailable", "本批账本已存在历史用量，请核对原记录。", 409
                    )
                if not current:
                    pipe.multi()
                    pipe.hset(budget.key, mapping=initial)
                    pipe.execute()
            self._append(
                owner,
                batch,
                "judge_result",
                {
                    "scope": scope,
                    "cap_microusd": LOCAL_BATCH_CAP,
                    "source": "local_maintenance",
                    "approved_at": datetime.now(UTC).isoformat(),
                },
                "local_authorization",
            )

    def scientific_preflight(self):
        if self.gateway_factory:
            return "离线流程验证，不可用于真实科研校准。"
        try:
            finite = authorization(self.settings, "T12")
            budget = JudgeBudget(self.redis, self.settings, "scientific-preview", None)
            if finite and not budget.dev_open:
                return "当前授权最多支持 12 次调用，无法完成 30 条科研校准。请先核对授权。"
            budget.check_ready()
        except AgentError as exc:
            return exc.message
        return ""

    def _evaluation_access(self, role, batch, frozen, rows, seal):
        results = self._values(rows, "result")
        attempted = {r.metadata_json.get("sample_id") for r, _ in rows if r.kind == "judge_call"}
        ids = [x["id"] for x in frozen["dataset"]["samples"]]
        unconfirmed = [x for x in ids if x in attempted and x not in results]
        eligible = [x for x in ids if x not in attempted and x not in results]
        value = {
            "allowed": False,
            "code": "",
            "reason": "",
            "http_status": 409,
            "completed": len(results),
            "total": len(ids),
            "eligible_ids": eligible,
            "unconfirmed_ids": unconfirmed,
            "sample_states": {
                x: ("error" if results[x].get("status") == "error" else "returned")
                if x in results
                else "unconfirmed"
                if x in attempted
                else "pending"
                for x in ids
            },
        }
        try:
            if not permits(role, "operator"):
                raise AgentError("judge_operator_required", "请使用操作员账号运行AI评价。", 403)
            if not seal:
                raise AgentError("judge_labels_not_sealed", "请先完成人工标注并封存。", 409)
            if unconfirmed:
                raise AgentError(
                    "judge_call_incomplete",
                    "有调用结果待核对，请刷新记录；未确认前暂停新调用。",
                    409,
                )
            if not eligible:
                raise AgentError("judge_batch_complete", "本批评价已返回，请查看结果。", 409)
            current = batch_manifest(self.settings, frozen["dataset"])
            protocol = next(
                (v for r, v in rows if r.metadata_json.get("phase") == "protocol"),
                seal["manifest"],
            )
            if (
                seal["manifest"] != frozen["manifest"]
                or protocol != seal["manifest"]
                or protocol != current
                and frozen["mode"] != "real_provider"
                or not self._protocol_compatible(protocol, current)
            ):
                raise AgentError(
                    "judge_version_changed", "评价定义与封存版本不兼容，请新建独立批次。", 409
                )
            if not self.gateway_factory:
                approval = self._local_approval(batch, frozen, rows, seal)
                finite = authorization(
                    self.settings,
                    frozen["dataset"].get("schema_version", "T12"),
                    local_approval=bool(approval),
                )
                budget = JudgeBudget(
                    self.redis,
                    self.settings,
                    str(batch),
                    None,
                    limits=protocol["limits"],
                    approval=approval,
                )
                if len(ids) > budget.caps(finite and not budget.dev_open)[1]:
                    raise AgentError("judge_batch_limit", "调用上限不足，请核对授权。", 403)
                budget.check_ready()
                if approval:
                    value["authorization"] = {
                        "scope": "local_batch",
                        "cap_microusd": LOCAL_BATCH_CAP,
                    }
            value["allowed"] = True
        except AgentError as exc:
            value.update(code=exc.code, reason=exc.message, http_status=exc.status_code)
        return value

    def create(self, owner, request):
        batch = str(request.request_id)
        with advisory(self.engine, "judge-create:" + batch):
            with Session(self.engine) as session:
                self.role(session, owner, "operator")
                old = session.scalar(
                    select(Artifact).where(
                        Artifact.kind == "judge_request",
                        Artifact.metadata_json["generation_id"].as_string() == batch,
                    )
                )
            if old:
                return self.read(owner, batch)
            dataset = load_dataset(self.dataset_task)
            self._append(
                owner,
                batch,
                "judge_request",
                {
                    "dataset": dataset,
                    "manifest": batch_manifest(self.settings, dataset),
                    "created_at": datetime.now(UTC).isoformat(),
                    "mode": "offline_double" if self.gateway_factory else "real_provider",
                },
                "request",
            )
        return self.read(owner, batch)

    @staticmethod
    def _values(rows, phase):
        return {v["sample_id"]: v for r, v in rows if r.metadata_json.get("phase") == phase}

    @staticmethod
    def _request_replay(rows, request, owner, phase, sample=None):
        for row, value in rows:
            if row.metadata_json.get("request_id") == str(request.request_id):
                if (
                    row.metadata_json.get("request_hash")
                    != canonical_hash(request.model_dump(mode="json"))
                    or row.metadata_json.get("actor") != owner
                    or row.metadata_json.get("phase") != phase
                    or row.metadata_json.get("sample_id") != sample
                ):
                    raise AgentError("judge_request_conflict", "请求标识已用于另一内容。", 409)
                return value
        return None

    def label(self, reviewer, batch, sample_id, request):
        with advisory(self.engine, "judge-batch:" + str(batch)):
            with Session(self.engine) as s:
                user = self.role(s, reviewer, "reviewer")
                source, rows = self._rows(s, reviewer, batch)
                replay = self._request_replay(rows, request, reviewer, "label", sample_id)
                if replay:
                    return replay
                if any(r.metadata_json.get("phase") == "seal" for r, v in rows):
                    raise AgentError(
                        "judge_labels_sealed", "独立标注已封存，不能用裁判结果改写。", 409
                    )
                frozen = evidence.read(source)
            sample = next((x for x in frozen["dataset"]["samples"] if x["id"] == sample_id), None)
            if not sample or sample["sample_hash"] != request.sample_hash:
                raise AgentError("judge_sample_hash_conflict", "样本或内容哈希不匹配。", 409)
            value = {
                "sample_id": sample_id,
                "sample_hash": sample["sample_hash"],
                "support": request.support,
                "explanation": request.explanation,
                "note": request.note,
                "reviewer_id": reviewer,
                "reviewer_username": user.username,
                "reviewed_at": datetime.now(UTC).isoformat(),
                "source": "authenticated_human_input",
            }
            self._append(
                source.owner_id,
                batch,
                "judge_label",
                value,
                "label",
                sample_id=sample_id,
                request_id=str(request.request_id),
                request_hash=canonical_hash(request.model_dump(mode="json")),
                actor=reviewer,
            )
            return value

    def seal(self, reviewer, batch, request):
        with advisory(self.engine, "judge-batch:" + str(batch)):
            with Session(self.engine) as s:
                self.role(s, reviewer, "reviewer")
                source, rows = self._rows(s, reviewer, batch)
                old = next((v for r, v in rows if r.metadata_json.get("phase") == "seal"), None)
                if old:
                    return old
                frozen = evidence.read(source)
            labels = self._values(rows, "label")
            if request.dataset_hash != frozen["dataset"]["dataset_hash"] or set(labels) != {
                x["id"] for x in frozen["dataset"]["samples"]
            }:
                raise AgentError(
                    "judge_labels_incomplete", "需先真人标注本批全部样本并核对哈希。", 409
                )
            # One authenticated annotator in this first calibration, declared honestly.
            protocol = batch_manifest(self.settings, frozen["dataset"])
            if protocol != frozen["manifest"]:
                raise AgentError(
                    "judge_protocol_changed", "评价定义已变更，需新建批次重新声明。", 409
                )
            value = {
                "labels": labels,
                "labels_hash": canonical_hash(labels),
                "dataset_hash": request.dataset_hash,
                "sealed_by": reviewer,
                "sealed_at": datetime.now(UTC).isoformat(),
                "independent_from_judge": True,
                "annotators": sorted({x["reviewer_id"] for x in labels.values()}),
                "boundary": "Prior labels vs blind judge; no inter-human agreement claim.",
                "manifest": protocol,
            }
            self._append(
                source.owner_id,
                batch,
                "judge_label",
                value,
                "seal",
                request_id=str(request.request_id),
                request_hash=canonical_hash(request.model_dump(mode="json")),
                actor=reviewer,
            )
            return value

    def evaluate(self, owner, batch, sample_id, request):
        with advisory(self.engine, "judge-batch:" + str(batch)):
            with Session(self.engine) as s:
                self.role(s, owner, "operator")
                source, rows = self._rows(s, owner, batch)
                frozen = evidence.read(source)
            seal = next((v for r, v in rows if r.metadata_json.get("phase") == "seal"), None)
            if not seal:
                raise AgentError(
                    "judge_labels_not_sealed", "先完成人工独立标注并封存，再进行盲评。", 409
                )
            replay = self._request_replay(rows, request, owner, "result", sample_id)
            if replay:
                return replay
            old = self._values(rows, "result").get(sample_id)
            if old:
                return old
            if any(
                r.metadata_json.get("sample_id") == sample_id and r.kind == "judge_call"
                for r, v in rows
            ):
                raise AgentError(
                    "judge_call_incomplete", "已有调用尝试，不能自动再次付费；请复核原始记录。", 409
                )
            sample = next((x for x in frozen["dataset"]["samples"] if x["id"] == sample_id), None)
            if not sample:
                raise AgentError("judge_sample_not_found", "找不到校准样本。", 404)
            access = self._evaluation_access("operator", batch, frozen, rows, seal)
            if not access["allowed"]:
                raise AgentError(access["code"], access["reason"], access["http_status"])
            protocol = next(
                (v for r, v in rows if r.metadata_json.get("phase") == "protocol"), None
            )
            if protocol is None:
                protocol = seal["manifest"]
                # Freeze final implementation before the first provider request. Labels stay sealed.
                self._append(source.owner_id, batch, "judge_result", protocol, "protocol")
            current_protocol = batch_manifest(self.settings, frozen["dataset"])
            if protocol != current_protocol and not any(
                r.metadata_json.get("phase") == "compatibility" for r, _ in rows
            ):
                self._append(
                    source.owner_id,
                    batch,
                    "judge_result",
                    {
                        "maintenance": "judge-authorization-compatibility",
                        "original_manifest_hash": canonical_hash(protocol),
                        "implementation_manifest_hash": canonical_hash(current_protocol),
                        "labels_hash": seal["labels_hash"],
                        "original_sources": protocol["sources"],
                        "implementation_sources": current_protocol["sources"],
                    },
                    "compatibility",
                )
            payload = sample["payload"]

            def record(stage, value):
                self._append(
                    source.owner_id, batch, "judge_call", value, stage, sample_id=sample_id
                )

            budget = JudgeBudget(
                self.redis,
                self.settings,
                str(batch),
                record,
                limits=protocol["limits"],
                approval=self._local_approval(batch, frozen, rows, seal),
            )
            gateway = (
                self.gateway_factory(str(batch), sample_id)
                if self.gateway_factory
                else ModelGateway(
                    self.settings,
                    budget,
                    role="judge",
                    audit_directory=evidence.ROOT / "provider" / str(batch),
                )
            )
            # Only the exact allowlisted observed payload crosses the model boundary.
            # No labels/hashes, source type, rule verdict, reviewer or Agent prompt.
            messages = judge_messages(protocol, payload)
            self._append(
                source.owner_id,
                batch,
                "judge_call",
                {
                    "sample_hash": sample["sample_hash"],
                    "payload_hash": canonical_hash(payload),
                    "role": "judge",
                },
                "started",
                sample_id=sample_id,
            )
            try:
                message, raw = gateway.invoke(
                    messages, [], deadline=time.monotonic() + 45,
                    **({} if self.gateway_factory else {"max_attempts": 1}),
                )
                record("provider", raw)
                try:
                    result = interpret(parse_response(message.content), payload)
                except (ValueError, TypeError):
                    result = {
                        "status": "error",
                        "reason": "judge_invalid_json",
                        "needs_review": True,
                    }
                result["call_id"] = raw.get("call_id")
                result["usage"] = raw.get("usage")
            except AgentError as exc:
                if getattr(exc, "agent_record", None):
                    record("provider_error", exc.agent_record)
                result = {"status": "error", "reason": exc.code, "needs_review": True}
            result.update(
                {
                    "sample_id": sample_id,
                    "sample_hash": sample["sample_hash"],
                    "manifest_hash": canonical_hash(protocol),
                    "implementation_manifest_hash": canonical_hash(current_protocol),
                    "result_hash": None,
                    "role": "judge",
                    "mode": frozen["mode"],
                    "finished_at": datetime.now(UTC).isoformat(),
                }
            )
            result["result_hash"] = canonical_hash(
                {k: v for k, v in result.items() if k != "result_hash"}
            )
            self._append(
                source.owner_id,
                batch,
                "judge_result",
                result,
                "result",
                sample_id=sample_id,
                request_id=str(request.request_id),
                actor=owner,
                request_hash=canonical_hash(request.model_dump(mode="json")),
            )
            return result

    def review(self, reviewer, batch, sample_id, request):
        with advisory(self.engine, "judge-batch:" + str(batch)):
            with Session(self.engine) as s:
                user = self.role(s, reviewer, "reviewer")
                source, rows = self._rows(s, reviewer, batch)
                replay = self._request_replay(rows, request, reviewer, "review", sample_id)
                if replay:
                    return replay
            original = self._values(rows, "label").get(sample_id)
            ai = self._values(rows, "result").get(sample_id)
            if (
                not original
                or not ai
                or canonical_hash(original) != request.original_label_hash
                or ai["result_hash"] != request.ai_result_hash
            ):
                raise AgentError(
                    "judge_review_hash_conflict", "复核所依据的独立标签或AI结果不匹配。", 409
                )
            if self._values(rows, "review").get(sample_id):
                raise AgentError("judge_already_reviewed", "已有复核决定，不能覆盖。", 409)
            value = {
                **request.model_dump(mode="json"),
                "sample_id": sample_id,
                "reviewer_id": reviewer,
                "reviewer_username": user.username,
                "reviewed_at": datetime.now(UTC).isoformat(),
                "source": "human_adjudication_not_calibration_relabeling",
            }
            self._append(
                source.owner_id,
                batch,
                "judge_review",
                value,
                "review",
                sample_id=sample_id,
                request_id=str(request.request_id),
                request_hash=canonical_hash(request.model_dump(mode="json")),
                actor=reviewer,
            )
            return value

    def read(self, owner, batch):
        with Session(self.engine) as s:
            user = self.role(s, owner)
            source, rows = self._rows(s, owner, batch)
            frozen = evidence.read(source)
        labels = self._values(rows, "label")
        results = self._values(rows, "result")
        reviews = self._values(rows, "review")
        seal = next((v for r, v in rows if r.metadata_json.get("phase") == "seal"), None)
        stats = agreement(labels, results)
        stats["strata"] = {}
        for kind in {x["provenance"]["kind"] for x in frozen["dataset"]["samples"]}:
            ids = {x["id"] for x in frozen["dataset"]["samples"] if x["provenance"]["kind"] == kind}
            stats["strata"][kind] = agreement(
                {k: v for k, v in labels.items() if k in ids},
                {k: v for k, v in results.items() if k in ids},
            )
        detail = {
            "batch_id": str(batch),
            "owner_id": source.owner_id,
            "frozen": frozen,
            "seal": seal,
            "evaluation_protocol": next(
                (v for r, v in rows if r.metadata_json.get("phase") == "protocol"), None
            ),
            "labels": labels,
            "label_hashes": {k: canonical_hash(v) for k, v in labels.items()},
            "results": results,
            "reviews": reviews,
            "statistics": stats,
            "pending_reviews": [k for k in stats["needs_review"] if k not in reviews],
            "evaluation_access": self._evaluation_access(user.role, batch, frozen, rows, seal),
            "evidence": [
                {
                    "id": r.id,
                    "kind": r.kind,
                    "phase": r.metadata_json.get("phase"),
                    "sha256": r.sha256,
                }
                for r, v in rows
            ],
        }

        detail["scientific"] = scientific_status(detail, self.settings)
        return detail

    def page(self, owner):
        with Session(self.engine) as s:
            user = self.role(s, owner)
            query = select(Artifact).where(
                Artifact.kind == "judge_request", Artifact.run_id.is_(None)
            )
            if not permits(user.role, "reviewer"):
                query = query.where(Artifact.owner_id == owner)
            rows = list(s.scalars(query.order_by(Artifact.id.desc()).limit(50)))
            return [
                {
                    "batch_id": r.metadata_json["generation_id"],
                    "created_at": r.created_at.isoformat(),
                }
                for r in rows
            ]
