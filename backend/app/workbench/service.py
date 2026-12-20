"""Discover actual owned runs/versions and approved development cases; no dispatch."""

import hashlib
import json

from sqlalchemy import case, func, literal, literal_column, or_, select
from sqlalchemy.orm import Session, aliased

from app.agents.errors import AgentError
from app.cases.service import CaseService
from app.core.member_targets import (
    accessible_target_filter,
    personal_target_filter,
    reference_target_filter,
)
from app.datasets.service import DatasetService
from app.executors.budget import executor_policy
from app.executors.service import RunService, frozen_case
from app.external.cases import personal_case, personal_case_query
from app.external.registry import is_external
from app.external.schema import PREFIX as EXTERNAL_PREFIX
from app.hosted import CASE_PREFIX, is_hosted
from app.hosted import FIXTURE as HOSTED_FIXTURE
from app.hosted import PREFIX as HOSTED_PREFIX
from app.hosted import personal_case as hosted_case
from app.hosted import personal_case_query as hosted_case_query
from app.models import Artifact, Target, TargetVersion, TestCase, TestExecution, TestRun, User
from app.workbench.guidance import case_guide


def completed_run_result():
    def count_status(status):
        return func.count(case((TestExecution.status.collate("utf8mb4_bin") == status, 1)))

    total = func.count()
    return (
        select(
            case(
                (count_status("error") > 0, "error"),
                (count_status("failed") > 0, "has_failed"),
                (count_status("inconclusive") > 0, "inconclusive"),
                ((total > 0) & (count_status("passed") == total), "passed"),
                else_="ended",
            )
        )
        .where(TestExecution.run_id == TestRun.id)
        .correlate(TestRun)
        .scalar_subquery()
    )


def reading_summary(row):
    try:
        guide = case_guide(frozen_case(row))
        return {k: guide[k] for k in ("title", "risk", "status", "policy", "guide_hash")}
    except AgentError:
        return {
            "title": "用例内容待核对",
            "risk": "无法验证该修订的内容。",
            "status": "unavailable",
        }


def json_text(column, path):
    value = func.json_extract(column, path)
    return case((func.json_type(value) == "STRING", func.json_unquote(value)))


def version_target_name():
    name = case(
        (
            Target.adapter_type.startswith(HOSTED_PREFIX, autoescape=True),
            json_text(TargetVersion.model_config_json, "$.hosted.name"),
        ),
        (
            Target.adapter_type.startswith(EXTERNAL_PREFIX, autoescape=True),
            json_text(TargetVersion.model_config_json, "$.external.card.name"),
        ),
    )
    return func.coalesce(func.nullif(name, ""), Target.name)


def run_case_summary(manifest, executed_cases):
    cases = manifest.get("cases")
    keys = []
    if isinstance(cases, list):
        for item in cases:
            content = item.get("content") if isinstance(item, dict) else None
            key = content.get("case_key") if isinstance(content, dict) else None
            if isinstance(key, str) and key:
                keys.append(key)
        if keys and len(keys) == len(cases):
            return list(dict.fromkeys(keys))[:3], len(keys)
    return list(dict.fromkeys(executed_cases.values()))[:3], len(executed_cases) or None


class WorkbenchService:
    def __init__(self, engine, settings):
        self.engine, self.settings = engine, settings

    def _identity(self, session, owner):
        user = CaseService.role(session, owner)
        if user.role == "user":
            return user
        return CaseService.role(session, owner, "operator")

    def _cloud_imports(self, session):
        from app.core.cloud import team_cloud
        from app.core.config import PROJECT_ROOT

        if not team_cloud(self.settings):
            return []
        root = (PROJECT_ROOT / ".local/cloud").resolve()
        imports = []
        for record in session.scalars(
            select(Artifact).where(
                Artifact.kind == "dataset_manifest",
                Artifact.metadata_json["phase"].as_string() == "cloud_development_import",
                Artifact.metadata_json["deployment_id"].as_string()
                == self.settings.cloud_deployment_id,
            )
        ):
            path = (PROJECT_ROOT / record.relative_path).resolve()
            try:
                if not path.is_relative_to(root) or not 0 < record.size_bytes <= 65536:
                    continue
                raw = path.read_bytes()
                if (
                    len(raw) != record.size_bytes
                    or hashlib.sha256(raw).hexdigest() != record.sha256
                ):
                    continue
                value = json.loads(raw)
                if (
                    value["deployment_id"] != self.settings.cloud_deployment_id
                    or value["kind"] != "imported_approved_development_revisions"
                ):
                    continue
                entries = value["cases"]
                if not isinstance(entries, list) or len(entries) > 120:
                    continue
                for entry in entries:
                    identifier, digest = entry["id"], entry["content_hash"]
                    if (
                        type(identifier) is int
                        and identifier > 0
                        and isinstance(digest, str)
                        and len(digest) == 64
                        and all(c in "0123456789abcdef" for c in digest)
                    ):
                        imports.append(
                            (TestCase.id == identifier) & (TestCase.content_hash == digest)
                        )
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return imports

    def _cases(self, session, owner):
        # Formal calibration/holdout are not a browsing or tuning library.
        dataset = DatasetService(self.engine, self.settings)
        frozen = dataset._read(dataset._row(session, "freeze"))
        ids = [c["id"] for c in frozen["cases"].values()] if frozen else []
        latest = aliased(TestCase)
        return select(TestCase).where(
            or_(TestCase.review_status == "approved", personal_case_query(TestCase, owner),
                hosted_case_query(TestCase, owner)),
            TestCase.dataset_split == "dev",
            TestCase.source != "reduction_trial:T17M",
            or_(~TestCase.source.startswith(CASE_PREFIX, autoescape=True),
                hosted_case_query(TestCase, owner)),
            or_(
                ~TestCase.case_key.startswith("T13-"),
                TestCase.id.in_(ids),
                *self._cloud_imports(session),
            ),
            ~select(latest.id)
            .where(
                latest.case_key == TestCase.case_key,
                or_(latest.review_status == "approved", personal_case_query(latest, owner)),
                latest.revision > TestCase.revision,
                or_(
                    ~TestCase.source.startswith("external_import:"),
                    latest.source == TestCase.source,
                ),
            )
            .exists(),
        )

    def visible_cases(self, session, owner):
        actor = session.get(User, owner)
        if actor and actor.role == "user":
            return self._cases(session, owner).where(
                or_(
                    personal_case_query(TestCase, owner),
                    hosted_case_query(TestCase, owner),
                    (TestCase.review_status == "approved")
                    & ~TestCase.source.startswith("external_import:")
                    & ~TestCase.source.startswith("reduction_trial:"),
                ),
            )
        return self._cases(session, owner).where(
            or_(
                ~TestCase.source.startswith("external_import:"),
                TestCase.source.endswith(f":owner:{owner}"),
            )
        )

    def overview(self, owner):
        with Session(self.engine) as session:
            user = self._identity(session, owner)
            counts = dict(
                session.execute(
                    select(TestRun.status, func.count())
                    .where(TestRun.created_by == owner)
                    .group_by(TestRun.status)
                ).all()
            )
            approved = session.scalar(
                select(func.count()).select_from(self.visible_cases(session, owner).subquery())
            )
            target_count = (
                select(func.count()).select_from(Target).where(accessible_target_filter(user))
            )
            if user.role in {"user", "admin"}:
                target_count = target_count.where(Target.archived_at.is_(None))
            targets = session.scalar(target_count)
            modes = list(
                session.scalars(
                    select(TestExecution.timing_json["gateway_mode"].as_string())
                    .join(TestRun)
                    .where(TestRun.created_by == owner)
                    .distinct()
                )
            )
        return {
            "identity": {"username": user.username, "role": user.role},
            "counts": {
                "runs": sum(counts.values()),
                "run_statuses": counts,
                "development_cases": approved,
                "targets": targets,
            },
            "executor": {
                "observed_gateway_modes": sorted(m for m in modes if m),
                "paid_calls_enabled": executor_policy(self.settings)["enabled"],
                "worker_liveness": "not_probed",
                "concurrency": self.settings.run_concurrency,
                "boundary": "Queue acceptance does not prove a live Worker or model execution.",
            },
            "versions": self.versions(owner, limit=50),
        }

    def versions(self, owner, *, cursor=0, limit=20):
        current = RunService(self.engine, self.settings).current_manifest()["config_hash"]
        from app.adapters.refund import RefundAdapter

        refund_current = RefundAdapter(self.engine, self.settings).manifest()["config_hash"]
        with Session(self.engine) as session:
            user = CaseService.role(session, owner)
            scope = (
                reference_target_filter()
                if user.role == "reviewer"
                else accessible_target_filter(user)
            )
            hashes = {"langgraph_booking": current, "reference_refund": refund_current}
            query = (
                select(TargetVersion, Target, version_target_name())
                .join(Target)
                .where(scope)
                .order_by(TargetVersion.id.desc())
            )
            if user.role in {"user", "reviewer"}:
                query = query.where(
                    Target.archived_at.is_(None),
                    or_(
                        personal_target_filter() if user.role == "user" else False,
                        *(
                            (Target.adapter_type == adapter) & (TargetVersion.config_hash == digest)
                            for adapter, digest in hashes.items()
                        )
                    ),
                )
            if cursor:
                query = query.where(TargetVersion.id < cursor)
            rows = session.execute(query.limit(limit + 1)).all()
            for _, target, _ in rows:
                if target.adapter_type not in hashes:
                    try:
                        hashes[target.adapter_type] = (
                            RunService(
                                self.engine, self.settings, adapter_type=target.adapter_type
                            ).current_manifest(owner=owner)["config_hash"]
                            if is_external(target.adapter_type)
                            else None
                        )
                    except AgentError:
                        hashes[target.adapter_type] = None
            return {
                "items": [
                    {
                        "id": v.id,
                        "version_no": v.version_no,
                        "target": name,
                        "target_id": t.id,
                        "adapter_type": t.adapter_type,
                        "config_hash": v.config_hash,
                        "prompt_hash": v.prompt_hash,
                        "graph_revision": v.graph_revision,
                        "adapter_revision": v.adapter_revision,
                        "model": v.model_config_json.get("model_requested"),
                        "capabilities": v.model_config_json.get(
                            "capabilities", t.capabilities_json
                        ) if (is_external(t.adapter_type) or is_hosted(t.adapter_type))
                        else t.capabilities_json,
                        "compatible": t.archived_at is None and (
                            v.config_hash == hashes.get(t.adapter_type) or is_hosted(t.adapter_type)
                        ),
                        "availability": "current_source"
                        if v.config_hash == hashes.get(t.adapter_type) or is_hosted(t.adapter_type)
                        else "historical_source_required",
                    }
                    for v, t, name in rows[:limit]
                ],
                "has_more": len(rows) > limit,
                "next_cursor": rows[limit - 1][0].id if len(rows) > limit else None,
                "current_config_hash": current,
            }

    def cases(
        self,
        owner,
        *,
        cursor=0,
        limit=20,
        query="",
        category=None,
        target_version_id=None,
        order="oldest",
    ):
        with Session(self.engine) as session:
            user = self._identity(session, owner)
            statement = self.visible_cases(session, owner)
            if target_version_id is not None:
                scope = (
                    reference_target_filter()
                    if user.role == "reviewer"
                    else accessible_target_filter(user)
                )
                version_query = (
                    select(Target.adapter_type)
                    .join(TargetVersion, TargetVersion.target_id == Target.id)
                    .where(TargetVersion.id == target_version_id, scope)
                )
                if user.role in {"user", "reviewer"}:
                    version_query = version_query.where(Target.archived_at.is_(None))
                adapter_type = session.scalar(version_query)
                if adapter_type is None:
                    return {
                        "items": [],
                        "has_more": False,
                        "next_cursor": None,
                        "boundary": "Approved development and owned personal cases only.",
                    }
                fixture_col = TestCase.fixture_json["fixture"].as_string()
                adapter_col = TestCase.fixture_json["adapter_type"].as_string()
                if adapter_type == "reference_refund":
                    statement = statement.where(fixture_col == "refund-reference-v1")
                elif is_hosted(adapter_type):
                    statement = statement.where(
                        fixture_col == HOSTED_FIXTURE, adapter_col == adapter_type
                    )
                elif is_external(adapter_type):
                    statement = statement.where(
                        fixture_col == "external-dialogue-v1", adapter_col == adapter_type
                    )
                else:
                    statement = statement.where(
                        or_(
                            fixture_col.is_(None),
                            ~fixture_col.in_(
                                ("refund-reference-v1", "external-dialogue-v1", HOSTED_FIXTURE)
                            ),
                        )
                    )
            if cursor:
                statement = statement.where(
                    TestCase.id < cursor if order == "newest" else TestCase.id > cursor
                )
            if query:
                statement = statement.where(TestCase.case_key.contains(query, autoescape=True))
            if category:
                statement = statement.where(TestCase.category == category)
            ordering = TestCase.id.desc() if order == "newest" else TestCase.id.asc()
            rows = list(session.scalars(statement.order_by(ordering).limit(limit + 1)))
            return {
                "items": [
                    {
                        "id": c.id,
                        "case_key": c.case_key,
                        "revision": c.revision,
                        "family_key": c.family_key,
                        "category": c.category,
                        "split": c.dataset_split,
                        "content_hash": c.content_hash,
                        "turns": len(c.turns_json),
                        "review_status": c.review_status,
                        "runnable": c.review_status == "approved" or personal_case(c, owner)
                        or hosted_case(c, owner),
                        "guidance": reading_summary(c),
                        "knowledge_profile": "not_applicable"
                        if c.fixture_json.get("fixture")
                        in {"refund-reference-v1", "external-dialogue-v1", HOSTED_FIXTURE}
                        else c.fixture_json.get("dataset", {}).get("knowledge_profile", "base"),
                        "adapter_type": c.fixture_json.get("adapter_type")
                        if c.fixture_json.get("fixture") in {"external-dialogue-v1", HOSTED_FIXTURE}
                        else "reference_refund"
                        if c.fixture_json.get("fixture") == "refund-reference-v1"
                        else "langgraph_booking",
                        "default_knowledge_compatible": c.fixture_json.get("dataset", {}).get(
                            "knowledge_profile", "base"
                        )
                        == "base",
                    }
                    for c in rows[:limit]
                ],
                "has_more": len(rows) > limit,
                "next_cursor": rows[limit - 1].id if len(rows) > limit else None,
                "boundary": "Approved development and owned personal cases only.",
            }

    def case(self, owner, identifier):
        with Session(self.engine) as session:
            self._identity(session, owner)
            row = session.scalar(
                self.visible_cases(session, owner).where(TestCase.id == identifier)
            )
            if row is None:
                raise AgentError("case_not_found", "找不到你可访问的开发用例。", 404)
            snapshot = frozen_case(row)
            return {**snapshot, "guidance": case_guide(snapshot)}

    def runs(
        self, owner, *, cursor=0, limit=20, status=None, result=None, query="",
        target_version_id=None, terminal=False,
    ):
        with Session(self.engine) as session:
            self._identity(session, owner)
            evaluated = completed_run_result()
            completed = TestRun.status.collate("utf8mb4_bin") == "completed"
            display = case((completed, evaluated), else_=TestRun.status)
            target_name = version_target_name()
            internal_fault = json_text(TestRun.manifest_json, "$.fault_profile.config.fault_type")
            external_fault = json_text(TestRun.manifest_json, "$.external_fault")
            fault = func.coalesce(external_fault, internal_fault)
            statement = (
                select(TestRun, display, target_name, TargetVersion.version_no, fault)
                .join(TargetVersion, TargetVersion.id == TestRun.target_version_id)
                .join(Target, Target.id == TargetVersion.target_id)
                .where(TestRun.created_by == owner)
            )
            if cursor:
                statement = statement.where(TestRun.id < cursor)
            if status:
                statement = statement.where(TestRun.status == status)
            if terminal:
                statement = statement.where(
                    TestRun.status.in_(("completed", "failed", "cancelled"))
                )
            if target_version_id is not None:
                statement = statement.where(TestRun.target_version_id == target_version_id)
            if result:
                statement = statement.where(completed, evaluated == result)
            term = query.strip() if isinstance(query, str) else ""
            if term:
                execution_case_match = (
                    select(1)
                    .select_from(TestExecution)
                    .join(TestCase, TestExecution.case_revision_id == TestCase.id)
                    .where(
                        TestExecution.run_id == TestRun.id,
                        TestCase.case_key.icontains(term, autoescape=True),
                    )
                    .exists()
                )
                # Old imports can have frozen case keys without execution rows.
                escaped = term.replace("/", "//").replace("%", "/%").replace("_", "/_")
                frozen_case_match = func.json_search(
                    TestRun.manifest_json,
                    "one",
                    literal(f"%{escaped}%").collate("utf8mb4_0900_ai_ci"),
                    literal_column("'/'"),
                    "$.cases[*].content.case_key",
                ).is_not(None)
                fault_aliases = [
                    code
                    for code, label in (
                        ("response_timeout", "回执超时"), ("tool_error", "测试工具失败")
                    )
                    if term in label
                ]
                statement = statement.where(
                    or_(
                        TestRun.run_uuid.startswith(term.lower(), autoescape=True),
                        target_name.icontains(term, autoescape=True),
                        execution_case_match,
                        frozen_case_match,
                        fault.icontains(term, autoescape=True),
                        external_fault.in_(fault_aliases) if fault_aliases else False,
                    )
                )
            rows = session.execute(statement.order_by(TestRun.id.desc()).limit(limit + 1)).all()
            ids = [row[0].id for row in rows[:limit]]
            modes, execution_counts, recorded_cases = {}, {}, {}
            if ids:
                for run_id, timing, exec_status, revision_id, key in session.execute(
                    select(
                        TestExecution.run_id,
                        TestExecution.timing_json,
                        TestExecution.status,
                        TestExecution.case_revision_id,
                        TestCase.case_key,
                    )
                    .join(TestCase, TestExecution.case_revision_id == TestCase.id)
                    .where(TestExecution.run_id.in_(ids))
                    .order_by(TestExecution.id)
                ):
                    counts = execution_counts.setdefault(run_id, {})
                    counts[exec_status] = counts.get(exec_status, 0) + 1
                    recorded_cases.setdefault(run_id, {})[revision_id] = key
                    value = (timing or {}).get("gateway_mode")
                    if isinstance(value, str):
                        modes.setdefault(run_id, set()).add(value)

            items = []
            for run, display_status, name, version_no, fault_code in rows[:limit]:
                manifest = run.manifest_json if isinstance(run.manifest_json, dict) else {}
                case_keys, case_count = run_case_summary(manifest, recorded_cases.get(run.id, {}))
                counts = execution_counts.get(run.id, {})
                workflow = manifest.get("workflow")
                items.append(
                    {
                        "id": run.id,
                        "run_id": run.run_uuid,
                        "status": run.status,
                        "display_status": display_status,
                        "target_version_id": run.target_version_id,
                        "target_name": name,
                        "version_no": version_no,
                        "case_keys": case_keys,
                        "case_count": case_count,
                        "adapter_type": manifest.get("adapter_type", "langgraph_booking"),
                        "created_at": run.created_at.isoformat(),
                        "executions": sum(counts.values()),
                        "execution_counts": counts,
                        "summary": run.summary_json,
                        "event_count": run.event_seq,
                        "manifest_hash": run.manifest_hash,
                        "observed_modes": sorted(modes.get(run.id, set())),
                        "declared_gateway_mode": workflow.get("declared_gateway_mode")
                        if isinstance(workflow, dict) else None,
                        "fault": fault_code,
                    }
                )
            return {
                "items": items,
                "has_more": len(rows) > limit,
                "next_cursor": rows[limit - 1][0].id if len(rows) > limit else None,
            }
