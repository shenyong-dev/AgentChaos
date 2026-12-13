"""Owned, cached, append-only AI run retrospective and comparison attribution service."""

import hashlib
import json
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4, uuid5

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.agents.gateway import ModelGateway
from app.agents.versions import canonical_hash
from app.cases.service import CaseService
from app.copilot.sources import clean, is_development_run
from app.core.config import PROJECT_ROOT
from app.evaluation.service import load_evidence
from app.evidence.recorder import redact
from app.executors.control import advisory
from app.executors.service import RunService
from app.judging.assistant import assistant_authorization
from app.judging.budget import JudgeBudget
from app.judging.protocol import parse_response
from app.models import Artifact, Target, TargetVersion, TestExecution
from app.reports.analysis import compare, compare_external_faults
from app.reports.fault_pairs import compare_faults, fault_pair_domain
from app.reports.retrospective import (
    RETROSPECTIVE_PROTOCOL_VERSION,
    build_compare_retrospective_payload,
    build_run_retrospective_payload,
    compare_retrospective_messages,
    interpret_compare_retrospective,
    interpret_run_retrospective,
    retrospective_manifest,
    run_retrospective_messages,
)
from app.reports.service import ReportService

ROOT = PROJECT_ROOT / ".local/retrospectives"
TERMINAL_RUN = {"completed", "failed", "cancelled"}


@contextmanager
def _artifact_transaction(engine):
    with Session(engine) as session:
        try:
            yield session
        except Exception:
            session.rollback()
            for path in session.info.get("retrospective_files", ()):
                path.unlink(missing_ok=True)
            raise
        else:
            # Keep the files if the server cannot tell whether the commit succeeded.
            session.commit()


def _append_artifact(session, settings, batch: str, kind: str, value, metadata: dict, run_id: int):
    namespace = hashlib.sha256(session.bind.engine.url.database.encode()).hexdigest()[:12]
    directory = ROOT / namespace / str(batch)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (uuid4().hex + ".json")
    data = (
        json.dumps(
            redact(value, settings), ensure_ascii=False, sort_keys=True, indent=2, default=str
        )
        + "\n"
    ).encode()
    if len(data) > 2_000_000:
        raise AgentError("retrospective_evidence_limit", "复盘记录超过单份上限。", 503)
    with path.open("xb") as file:
        session.info.setdefault("retrospective_files", []).append(path)
        file.write(data)
    row = Artifact(
        run_id=run_id,
        owner_id=None,
        kind=kind,
        relative_path=path.relative_to(PROJECT_ROOT).as_posix(),
        sha256=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
        generated_by_revision=RETROSPECTIVE_PROTOCOL_VERSION,
        metadata_json={"generation_id": str(batch), **metadata},
    )
    session.add(row)
    session.flush()
    return row


def _read_artifact(session, row: Artifact) -> dict:
    path = (PROJECT_ROOT / row.relative_path).resolve()
    namespace = hashlib.sha256(session.bind.engine.url.database.encode()).hexdigest()[:12]
    if path.parent != ROOT.resolve() / namespace / row.metadata_json["generation_id"]:
        raise AgentError("retrospective_evidence_invalid", "复盘记录路径或归属不符。", 503)
    try:
        data = path.read_bytes()
        if len(data) != row.size_bytes or hashlib.sha256(data).hexdigest() != row.sha256:
            raise ValueError()
        return json.loads(data)
    except (OSError, ValueError):
        raise AgentError(
            "retrospective_evidence_invalid", "复盘记录缺失或哈希不符。", 503
        ) from None


def _require_dev_run(run):
    if not is_development_run(run.manifest_json):
        raise AgentError(
            "retrospective_protected_dataset", "AI 运行复盘仅适用于开发集运行。", 403
        )


class RunRetrospectiveService:
    def __init__(self, engine, redis, settings, *, gateway_factory=None):
        self.engine = engine
        self.redis = redis
        self.settings = settings
        self.gateway_factory = gateway_factory
        self.source_mode = "offline_double" if gateway_factory else "real_provider"
        self.reports = ReportService(engine, settings)

    def _check_access(self, session, owner: int):
        CaseService.role(session, owner, "operator")

    def _saved(self, session, run_id, scope, kind, **search):
        meta = Artifact.metadata_json
        fields = {key: scope[key] for key in ("scope", "right_run", "compare_mode") if key in scope}
        rows = session.scalars(
            select(Artifact)
            .where(
                Artifact.run_id == run_id,
                Artifact.kind == kind,
                or_(
                    meta["source_mode"].as_string() == self.source_mode,
                    meta["source_mode"].as_string().is_(None),
                ),
                *(meta[key].as_string() == value for key, value in {**fields, **search}.items()),
            )
            .order_by(Artifact.id.desc())
        )
        for row in rows:
            value = _read_artifact(session, row)
            if value.get("mode") == self.source_mode:
                return row, value
        return None

    def _invoke_and_store(
        self,
        *,
        owner: int,
        run_id: int,
        batch: str,
        scope: str,
        budget_key: str,
        request_id: UUID,
        protocol: dict,
        payload: dict,
        extra_meta: dict,
        messages: list,
        interpreter,
        result_header: dict,
    ) -> dict:
        frozen = {
            "scope": scope,
            "protocol": protocol,
            "payload": payload,
            "mode": self.source_mode,
            **result_header,
        }
        admitted = False

        def record(stage, value):
            nonlocal admitted
            with _artifact_transaction(self.engine) as s:
                if stage in {"reserved", "offline_request"}:
                    _append_artifact(
                        s,
                        self.settings,
                        batch,
                        "retrospective_request",
                        frozen,
                        {
                            "phase": "request",
                            "scope": scope,
                            "request_id": str(request_id),
                            **extra_meta,
                        },
                        run_id,
                    )
                if stage != "offline_request":
                    _append_artifact(
                        s,
                        self.settings,
                        batch,
                        "retrospective_call",
                        value,
                        {"phase": stage, "scope": scope, **extra_meta},
                        run_id,
                    )
            if stage in {"reserved", "offline_request"}:
                admitted = True

        budget = JudgeBudget(self.redis, self.settings, budget_key, record)

        def check_actor():
            with Session(self.engine) as s:
                self._check_access(s, owner)

        if self.gateway_factory:
            gateway = self.gateway_factory(batch)
            record("offline_request", None)
        else:
            assistant_authorization(self.settings)
            budget.check_ready()
            gateway = ModelGateway(
                self.settings,
                budget,
                role="judge",
                audit_directory=ROOT / "provider" / batch,
            )

        try:
            message, raw = gateway.invoke(
                messages,
                [],
                deadline=time.monotonic() + 75,
                **(
                    {}
                    if self.gateway_factory
                    else {"max_attempts": 1, "authorize_attempt": check_actor}
                ),
            )
            record("provider", raw)
            try:
                if message.tool_calls or message.invalid_tool_calls:
                    raise ValueError("unexpected tool calls")
                parsed_json = parse_response(message.content)
                result = interpreter(parsed_json, payload)
            except (ValueError, TypeError):
                result = {"status": "error", "reason": "retrospective_invalid_json"}
            result["usage"] = raw.get("usage")
            result["call_id"] = raw.get("call_id")
        except AgentError as exc:
            if not admitted:
                raise
            if getattr(exc, "agent_record", None):
                record("provider_error", exc.agent_record)
            result = {"status": "error", "reason": exc.code}

        result.update(
            {
                **result_header,
                "scope": scope,
                "protocol": protocol,
                "mode": self.source_mode,
                "source": "ai_assistance_only",
                "boundary": (
                    "AI 运行复盘与聚类仅为辅助诊断，不改写规则断言、统计口径或人工复核结论。"
                ),
                "created_at": datetime.now(UTC).isoformat(),
            }
        )
        result = clean(result, self.settings)
        result["result_hash"] = canonical_hash(result)
        with _artifact_transaction(self.engine) as s:
            _append_artifact(
                s,
                self.settings,
                batch,
                "retrospective_result",
                result,
                {"phase": "result", "scope": scope, **extra_meta},
                run_id,
            )
        return result

    def _checked_run(self, session, owner, identifier):
        run = RunService.owned_run(session, owner, str(identifier))
        if canonical_hash(run.manifest_json) != run.manifest_hash:
            raise AgentError("report_manifest_integrity", "运行清单哈希不符。", 503)
        _require_dev_run(run)
        if run.status not in TERMINAL_RUN:
            raise AgentError("report_not_terminal", "运行结束后才可生成复盘。", 409)
        version = session.get(TargetVersion, run.target_version_id)
        target = session.get(Target, version.target_id)
        if (
            target.owner_id != owner
            and run.manifest_json.get("shared_reference_target") is not True
        ):
            raise AgentError("run_not_found", "找不到运行。", 404)
        return run

    def _scope(self, session, owner, left, right, mode):
        self._check_access(session, owner)
        if right is not None and str(left) == str(right):
            raise AgentError("retrospective_same_run", "请选择两次不同的运行。", 400)
        runs = [self._checked_run(session, owner, left)]
        if right is None:
            return runs, {"scope": "run", "run_id": runs[0].run_uuid}
        runs.append(self._checked_run(session, owner, right))
        if mode == "fault":
            manifests = [run.manifest_json for run in runs]
            if fault_pair_domain(manifests) is None:
                raise AgentError(
                    "fault_comparison_domain", "请选择同类对象的正常运行和故障运行。", 409
                )
            if any(len(value["cases"]) * value["repetitions"] > 120 for value in manifests):
                raise AgentError("fault_comparison_limit", "每侧最多比较 120 条执行。", 413)
        return runs, {
            "scope": "compare", "left_run": runs[0].run_uuid,
            "right_run": runs[1].run_uuid, "compare_mode": mode,
        }

    def _payload(self, session, owner, runs, mode):
        reports = [
            self.reports._snapshot(session, owner, run.run_uuid, lock_events=False)[1:]
            for run in runs
        ]
        left, left_events = reports[0]
        if len(reports) == 1:
            return build_run_retrospective_payload(left, left_events, self.settings)
        right, right_events = reports[1]
        domain = fault_pair_domain([run.manifest_json for run in runs]) if mode == "fault" else None
        if mode == "version":
            comparison = compare(left, right)
        elif domain == "external":
            comparison = compare_external_faults(left, right)
        else:
            # Match the report comparator, including observed business receipts.
            expanded = []
            for run, (report, _) in zip(runs, reports, strict=True):
                events = []
                for row in report["executions"]:
                    execution = session.get(TestExecution, row["database_execution_id"])
                    bundle = load_evidence(session, run, execution, lock_events=False)
                    row["observed_events"] = bundle.events
                    events.extend({
                        **event, "execution_id": row["execution_id"]
                    } for event in bundle.events)
                expanded.append(events)
            left_events, right_events = expanded
            comparison = compare_faults(left, right, refund=domain == "reference_refund")
        return build_compare_retrospective_payload(
            mode, left, left_events, right, right_events, comparison, self.settings
        )

    def _digest(self, payload, protocol):
        return canonical_hash({
            "payload": payload, "protocol": protocol, "source_mode": self.source_mode
        })

    def _result_for_request(self, session, run_id, scope, marker):
        return self._saved(
            session, run_id, scope, "retrospective_result",
            generation_id=marker[0].metadata_json["generation_id"],
        )

    def _read(self, owner, left, right=None, mode="version", *, request_id=None):
        with Session(self.engine) as session:
            runs, scope = self._scope(session, owner, left, right, mode)
            run_id = runs[0].id
            lookup = {
                "item": None, "stale": False, "input_hash": None, "pending_request_id": None
            }
            if request_id is not None:
                marker = self._saved(
                    session, run_id, scope, "retrospective_request", request_id=str(request_id)
                )
                if marker is not None:
                    result = self._result_for_request(session, run_id, scope, marker)
                    lookup["input_hash"] = marker[0].metadata_json["input_hash"]
                    if result is not None:
                        lookup["item"] = result[1]
                    else:
                        lookup["pending_request_id"] = str(request_id)
                    return lookup

            marker = self._saved(session, run_id, scope, "retrospective_request")
            if marker is not None and self._result_for_request(
                session, run_id, scope, marker
            ) is None:
                lookup["pending_request_id"] = marker[0].metadata_json["request_id"]
            if request_id is not None:
                return lookup

            older = self._saved(session, run_id, scope, "retrospective_result")
            if older is not None:
                payload = self._payload(session, owner, runs, mode)
                protocol = retrospective_manifest(self.settings, scope["scope"])
                digest = self._digest(payload, protocol)
                current = self._saved(
                    session, run_id, scope, "retrospective_result", input_hash=digest
                )
                lookup.update(item=(current or older)[1], stale=current is None, input_hash=digest)
            return lookup

    def _generate(self, owner, left, request_id, right=None, mode="version"):
        lock_key = f"retrospective-run:{left}" if right is None else (
            f"retrospective-compare:{left}:{right}:{mode}"
        )
        with advisory(self.engine, lock_key):
            with _artifact_transaction(self.engine) as session:
                runs, scope = self._scope(session, owner, left, right, mode)
                run_id = runs[0].id
                original = self._saved(
                    session, run_id, scope, "retrospective_request", request_id=str(request_id)
                )
                if original is not None:
                    result = self._result_for_request(session, run_id, scope, original)
                    if result is not None:
                        return {**result[1], "cached": True}
                previous = original or self._saved(session, run_id, scope, "retrospective_request")
                if previous is not None and self._result_for_request(
                    session, run_id, scope, previous
                ) is None:
                    raise AgentError(
                        "retrospective_incomplete",
                        "原复盘请求的结果待核对，请查证已保存的回执。",
                        409,
                    )
                payload = self._payload(session, owner, runs, mode)
                protocol = retrospective_manifest(self.settings, scope["scope"])
                digest = self._digest(payload, protocol)
                metadata = {**scope, "source_mode": self.source_mode, "input_hash": digest}
                current = self._saved(
                    session, run_id, scope, "retrospective_result", input_hash=digest
                )
                if current is not None:
                    _append_artifact(
                        session, self.settings, current[0].metadata_json["generation_id"],
                        "retrospective_request", {"mode": self.source_mode},
                        {**metadata, "phase": "reuse", "request_id": str(request_id)},
                        run_id,
                    )
                    return {**current[1], "cached": True}
                batch = str(uuid5(UUID(str(left)), f"{right}:{mode}:{digest}"))

            compare_scope = right is not None
            result = self._invoke_and_store(
                owner=owner,
                run_id=run_id,
                batch=batch,
                scope=scope["scope"],
                budget_key=(
                    f"retrospective:compare:{left}:{right}:{mode}"
                    if compare_scope else f"retrospective:run:{left}"
                ),
                request_id=request_id,
                protocol=protocol,
                payload=payload,
                extra_meta=metadata,
                messages=(
                    compare_retrospective_messages(protocol, payload)
                    if compare_scope else run_retrospective_messages(protocol, payload)
                ),
                interpreter=(
                    interpret_compare_retrospective if compare_scope
                    else interpret_run_retrospective
                ),
                result_header={**scope, "input_hash": digest},
            )
            return {**result, "cached": False}

    def read_run(self, owner: int, identifier: UUID, *, request_id=None) -> dict:
        return self._read(owner, identifier, request_id=request_id)

    def generate_run(self, owner: int, identifier: UUID, request_id: UUID) -> dict:
        return self._generate(owner, identifier, request_id)

    def read_compare(
        self, owner: int, left: UUID, right: UUID, mode: str = "version", *, request_id=None
    ) -> dict:
        return self._read(owner, left, right, mode, request_id=request_id)

    def generate_compare(
        self, owner: int, left: UUID, right: UUID, mode: str, request_id: UUID
    ) -> dict:
        return self._generate(owner, left, request_id, right, mode)
