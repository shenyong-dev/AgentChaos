"""Unit tests for Workbench case version filtering and cross-owner isolation."""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import create_engine, event
from sqlalchemy.dialects.mysql import BIGINT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session

from app.agents.versions import canonical_hash
from app.core.config import Settings
from app.core.member_targets import REFERENCE_NAMES
from app.hosted import FIXTURE as HOSTED_FIXTURE
from app.hosted import case_source as hosted_case_source
from app.models import Artifact, Target, TargetVersion, TestCase, User
from app.workbench.service import WorkbenchService


def _sqlite_engine():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _compat(dbapi_conn, _record):
        dbapi_conn.create_collation("utf8mb4_bin", lambda a, b: (a > b) - (a < b))

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _ddl(conn, cursor, statement, parameters, context, executemany):
        if "CURRENT_TIMESTAMP(6)" in statement:
            statement = statement.replace("CURRENT_TIMESTAMP(6)", "CURRENT_TIMESTAMP")
        return statement, parameters

    @compiles(BIGINT, "sqlite")
    def _bigint(element, compiler, **kw):
        return "INTEGER"

    for tbl in (
        User.__table__,
        Target.__table__,
        TargetVersion.__table__,
        TestCase.__table__,
        Artifact.__table__,
    ):
        tbl.create(engine, checkfirst=True)
    return engine


def test_cases_filter_by_target_version_and_owner_isolation():
    engine = _sqlite_engine()
    settings = Settings(_env_file=None)
    svc = WorkbenchService(engine, settings)

    hosted_adapter = f"hosted_dialogue:{uuid4().hex}"
    other_hosted_adapter = f"hosted_dialogue:{uuid4().hex}"
    external_adapter = "external_http:demo-service"
    with Session(engine) as session, session.begin():
        u1 = User(id=1, username="demo_operator", password_hash="x", role="operator", enabled=True)
        u2 = User(id=2, username="op2", password_hash="x", role="operator", enabled=True)
        u3 = User(id=3, username="usr1", password_hash="x", role="user", enabled=True)
        session.add_all([u1, u2, u3])
        session.flush()

        t_book = Target(
            name=REFERENCE_NAMES["langgraph_booking"],
            adapter_type="langgraph_booking",
            owner_id=1,
        )
        t_ref = Target(
            name=REFERENCE_NAMES["reference_refund"],
            adapter_type="reference_refund",
            owner_id=1,
        )
        t_host = Target(name="物品管理", adapter_type=hosted_adapter, owner_id=1)
        t_ext = Target(name="售后接口", adapter_type=external_adapter, owner_id=1)
        t_other = Target(name="别人模型", adapter_type=other_hosted_adapter, owner_id=2)
        t_arch = Target(
            name="已归档模型",
            adapter_type=f"hosted_dialogue:{uuid4().hex}",
            owner_id=3,
            archived_at=datetime.now(UTC),
        )
        session.add_all([t_book, t_ref, t_host, t_ext, t_other, t_arch])
        session.flush()

        def mk_ver(target, no):
            v = TargetVersion(
                target_id=target.id,
                version_no=no,
                model_config_json={},
                prompt_hash="a" * 64,
                graph_revision="g",
                kb_manifest_json={},
                tool_revision="t",
                adapter_revision="a",
                config_hash=canonical_hash({"target": target.id, "no": no}),
            )
            session.add(v)
            session.flush()
            return v.id

        v_book = mk_ver(t_book, 1)
        v_ref = mk_ver(t_ref, 1)
        v_host = mk_ver(t_host, 1)
        v_ext = mk_ver(t_ext, 1)
        v_other = mk_ver(t_other, 1)
        v_arch = mk_ver(t_arch, 1)

        def mk_case(key, fixture, *, source="manual", status="approved"):
            row = TestCase(
                case_key=key,
                revision=1,
                family_key=key,
                category="normal",
                dataset_split="dev",
                fixture_json=fixture,
                turns_json=[{"user": "hi"}],
                expected_json={},
                source=source,
                review_status=status,
                reviewer_id=1 if status == "approved" else None,
                reviewed_at=datetime.now(UTC) if status == "approved" else None,
                content_hash=canonical_hash({"key": key, "fixture": fixture}),
            )
            session.add(row)
            session.flush()
            return row.case_key

        c_book = mk_case(
            "BOOK-1",
            {"fixture": "booking-default", "dataset": {"knowledge_profile": "base"}},
        )
        c_ref = mk_case("REF-1", {"fixture": "refund-reference-v1"})
        c_host = mk_case(
            "HOST-1",
            {"fixture": HOSTED_FIXTURE, "adapter_type": hosted_adapter},
            source=hosted_case_source(hosted_adapter, 1),
            status="draft",
        )
        c_ext = mk_case(
            "EXT-1",
            {"fixture": "external-dialogue-v1", "adapter_type": external_adapter},
            source="external_import:demo:owner:1",
            status="approved",
        )
        mk_case(
            "OTHER-1",
            {"fixture": HOSTED_FIXTURE, "adapter_type": other_hosted_adapter},
            source=hosted_case_source(other_hosted_adapter, 2),
            status="draft",
        )
        mk_case(
            "ARCH-1",
            {"fixture": HOSTED_FIXTURE, "adapter_type": t_arch.adapter_type},
            source=hosted_case_source(t_arch.adapter_type, 3),
            status="draft",
        )

    assert [r["case_key"] for r in svc.cases(1, target_version_id=v_book)["items"]] == [c_book]
    assert [r["case_key"] for r in svc.cases(1, target_version_id=v_ref)["items"]] == [c_ref]
    assert [r["case_key"] for r in svc.cases(1, target_version_id=v_host)["items"]] == [c_host]
    assert [r["case_key"] for r in svc.cases(1, target_version_id=v_ext)["items"]] == [c_ext]
    # Cross-owner private target version returns empty, never leaks another owner's cases.
    assert svc.cases(1, target_version_id=v_other)["items"] == []
    assert svc.cases(1, target_version_id=999999)["items"] == []
    # Archived target version is hidden from regular user role.
    assert svc.cases(3, target_version_id=v_arch)["items"] == []
    assert [r["case_key"] for r in svc.cases(3, target_version_id=v_book)["items"]] == [c_book]
