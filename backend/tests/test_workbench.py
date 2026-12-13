"""Real SQL discovery/control checks with no model or broker dispatch."""

import os
from uuid import uuid4

import pytest
from agent_test_support import REFERENCE
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from test_database import TEST_PASSWORD, disposable_database, migrate
from test_executor import add_case

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash, register_version
from app.api.booking import get_booking_service
from app.api.cases import get_case_service
from app.api.runs import get_run_service
from app.api.workbench import get_workbench_service
from app.cases.service import CaseService
from app.core.config import Settings
from app.db.seeds import seed_database
from app.executors.service import RunService, case_content
from app.main import create_app
from app.models import Booking, Target, TargetVersion, TestCase, TestExecution, TestRun, User
from app.schemas.runs import CreateRun
from app.services.booking import BookingService
from app.workbench.service import WorkbenchService

pytestmark = pytest.mark.skipif(os.getenv("AC_INTEGRATION") != "1", reason="disposable MySQL")


def test_discovery_pages_versions_and_no_model_side_effects():
    s = Settings()
    with disposable_database("T14") as engine:
        migrate(engine)
        seed_database(engine, TEST_PASSWORD)
        ids = [add_case(engine) for _ in range(23)]
        legacy = add_case(engine, approved=False)
        with Session(engine) as session, session.begin():
            reviewed_at = session.get(TestCase, ids[0]).reviewed_at
            row = session.get(TestCase, legacy)
            row.fixture_json = {**row.fixture_json, "dataset": {"knowledge_profile": "legacy"}}
            row.review_status = "approved"
            row.reviewer_id = 2
            row.reviewed_at = reviewed_at
            row.content_hash = canonical_hash(case_content(row))
        ids.append(legacy)
        draft = add_case(engine, approved=False)
        holdout = add_case(engine, approved=False)
        with Session(engine) as session, session.begin():
            reviewed_at = session.get(TestCase, ids[0]).reviewed_at
            row = session.get(TestCase, holdout)
            row.dataset_split = "holdout"
            row.family_key = "independent-holdout-access-control-fixture"
            row.review_status = "approved"
            row.reviewer_id = 2
            row.reviewed_at = reviewed_at
            row.content_hash = canonical_hash(case_content(row))
        svc = WorkbenchService(engine, s)
        first = svc.cases(1, limit=20)
        second = svc.cases(1, cursor=first["next_cursor"], limit=20)
        assert len(first["items"]) == 20 and len(second["items"]) == 4
        legacy_row = next(r for r in second["items"] if r["id"] == legacy)
        assert legacy_row["knowledge_profile"] == "legacy"
        assert not legacy_row["default_knowledge_compatible"]
        assert first["items"][0]["default_knowledge_compatible"]
        assert {r["id"] for r in first["items"] + second["items"]} == set(ids)
        newest = svc.cases(1, order="newest")
        remainder = svc.cases(1, order="newest", cursor=newest["next_cursor"])
        assert [r["id"] for r in newest["items"] + remainder["items"]] == sorted(ids, reverse=True)
        assert not remainder["has_more"]
        assert svc.cases(1, order="newest", query="EXEC-")["items"] == newest["items"]
        assert not second["has_more"] and svc.overview(1)["counts"]["runs"] == 0
        with pytest.raises(AgentError):
            svc.case(1, draft)
        with pytest.raises(AgentError):
            svc.case(1, holdout)
        with pytest.raises(AgentError):
            svc.overview(2)
        manifest = RunService(engine, s).current_manifest()
        current = register_version(engine, manifest)
        historical = {**manifest, "model_requested": "historical-not-current"}
        historical["config_hash"] = canonical_hash(
            {k: v for k, v in historical.items() if k != "config_hash"}
        )
        old = register_version(engine, historical)
        versions = svc.versions(1)["items"]
        assert next(v for v in versions if v["id"] == current)["compatible"]
        assert not next(v for v in versions if v["id"] == old)["compatible"]
        with Session(engine) as session:
            for model in (TestRun, TestExecution, Booking):
                assert session.scalar(select(func.count()).select_from(model)) == 0


def test_owned_run_filter_and_http_auth_bounds():
    s = Settings()
    with disposable_database("T14") as engine:
        migrate(engine)
        seed_database(engine, TEST_PASSWORD)
        case = add_case(engine)
        runs = RunService(engine, s)
        svc = WorkbenchService(engine, s)
        version = register_version(engine, runs.current_manifest())
        identifiers = [
            runs.create(
                1,
                CreateRun(
                    request_id=uuid4(),
                    target_version_id=version,
                    case_revision_ids=[case],
                    budgets={"agent_microusd": 0},
                ),
            )
            for _ in range(3)
        ]
        runs.cancel(1, identifiers[0])
        assert len(svc.runs(1, status="cancelled")["items"]) == 1
        assert svc.runs(1, query=identifiers[1][:8])["items"][0]["run_id"] == identifiers[1]
        with Session(engine) as session, session.begin():
            owner = session.get(User, 1)
            other = User(
                username="workbench_other", password_hash=owner.password_hash, role="operator"
            )
            session.add(other)
            session.flush()
            other_id = other.id
        assert not svc.runs(other_id)["items"]
        assert {row["id"] for row in svc.versions(other_id)["items"]} == {version}
        app = create_app()
        app.dependency_overrides[get_workbench_service] = lambda: svc
        app.dependency_overrides[get_case_service] = lambda: CaseService(engine, None, s)
        app.dependency_overrides[get_booking_service] = lambda: BookingService(engine)
        app.dependency_overrides[get_run_service] = lambda: runs
        with TestClient(app) as client:
            assert client.get("/api/v1/workbench/runs").status_code == 401
            auth = ("demo_operator", TEST_PASSWORD)
            assert client.get("/api/v1/workbench/runs?limit=51", auth=auth).status_code == 400
            assert client.get("/api/v1/workbench/cases?order=invalid", auth=auth).status_code == 400
            assert (
                client.get("/api/v1/workbench/cases?order=newest", auth=auth).json()["data"][
                    "items"
                ][0]["id"]
                == case
            )
            assert (
                client.get("/api/v1/workbench/runs?status=invented", auth=auth).status_code == 400
            )
            assert client.get(
                "/api/v1/workbench/runs", params={"q": identifiers[1]}, auth=auth
            ).json()["data"]["items"][0]["run_id"] == identifiers[1]
            assert client.get(
                "/api/v1/workbench/runs", params={"q": identifiers[1]},
                auth=("workbench_other", TEST_PASSWORD),
            ).json()["data"]["items"] == []
            assert (
                client.get(
                    "/api/v1/workbench/overview", auth=("demo_reviewer", TEST_PASSWORD)
                ).status_code
                == 403
            )
            assert (
                client.get("/api/v1/workbench/cases", auth=auth).json()["data"]["items"][0]["id"]
                == case
            )
            assert (
                client.get(
                    "/api/v1/runs/" + identifiers[1], auth=("workbench_other", TEST_PASSWORD)
                ).status_code
                == 404
            )


def test_run_search_mysql_json_names_literal_queries_and_owner_cursor():
    settings = Settings()
    with disposable_database("T14") as engine:
        migrate(engine)
        seed_database(engine, TEST_PASSWORD)
        svc = WorkbenchService(engine, settings)
        revisions = [add_case(engine, approved=False) for _ in range(4)]
        with Session(engine) as session, session.begin():
            owner = session.get(User, 1)
            other = User(
                username="search_other", password_hash=owner.password_hash, role="operator"
            )
            session.add(other)
            session.flush()
            other_id = other.id
            target = Target(
                name="当前个人模型名称", adapter_type=f"hosted_dialogue:{uuid4().hex}", owner_id=1
            )
            session.add(target)
            session.flush()
            version_config = {"hosted": {"name": "冻结客服 %_ V"}}
            version = TargetVersion(
                target_id=target.id, version_no=7, model_config_json=version_config,
                prompt_hash="a" * 64, graph_revision="fixture", kb_manifest_json={},
                tool_revision="fixture", adapter_revision="fixture",
                config_hash=canonical_hash(version_config),
            )
            session.add(version)
            session.flush()
            cases = []
            for index, case_id in enumerate(revisions, 1):
                row = session.get(TestCase, case_id)
                row.case_key = f"CASE-SEARCH-{index}"
                if index == 4:
                    row.case_key += "/%_"
                row.content_hash = canonical_hash(case_content(row))
                row.review_status, row.reviewer_id, row.reviewed_at = "approved", 2, REFERENCE
                cases.append({"case_revision_id": case_id, "content": {"case_key": row.case_key}})

            # Imported history may omit the manifest keys while retaining execution revisions.
            def run_for(creator, manifest, *, records=False, version_id=version.id):
                row = TestRun(
                    run_uuid=str(uuid4()), target_version_id=version_id,
                    created_by=creator, status="completed",
                    manifest_json=manifest, manifest_hash=canonical_hash(manifest), budget_json={},
                )
                session.add(row)
                session.flush()
                if records:
                    for case in cases:
                        for repetition in (1, 2):
                            key = uuid4().hex
                            session.add(TestExecution(
                                execution_uuid=str(uuid4()), run_id=row.id,
                                case_revision_id=case["case_revision_id"], repeat_no=repetition,
                                seed=42, scope_id=key, session_id=key, status="passed",
                                input_snapshot_json=case,
                            ))
                return row.run_uuid

            normal = run_for(
                1, {"cases": [], "fault_profile": None, "external_fault": None}, records=True
            )
            fault = run_for(1, {"cases": cases, "fault_profile": {"config": {"fault_type": "F04"}}})
            external = run_for(1, {"external_fault": "response_timeout"})
            legacy = run_for(
                1, {"cases": [{"content": ["invalid"]}], "fault_profile": {"config": None}}
            )
            hidden = run_for(
                other_id, {"cases": cases, "external_fault": "response_timeout"}, records=True
            )

            remote = Target(
                name="首次接入名称", adapter_type="external_http:fixed-search", owner_id=1,
                capabilities_json={"http_faults": False, "tool_faults": False},
            )
            session.add(remote)
            session.flush()
            remote_config = {
                "external": {"card": {"name": "外部服务二版"}},
                "capabilities": {"http_faults": True, "tool_faults": True},
            }
            remote_version = TargetVersion(
                target_id=remote.id, version_no=2, model_config_json=remote_config,
                prompt_hash="b" * 64, graph_revision="fixture", kb_manifest_json={},
                tool_revision="fixture", adapter_revision="fixture",
                config_hash=canonical_hash(remote_config),
            )
            session.add(remote_version)
            session.flush()
            remote_version_id = remote_version.id
            remote_run = run_for(1, {}, version_id=remote_version_id)

        def keys(owner=1, **query):
            return [row["run_id"] for row in svc.runs(owner, **query)["items"]]

        first = svc.runs(1, limit=2, query="冻结客服 %_")
        rest = svc.runs(1, limit=2, query="冻结客服 %_", cursor=first["next_cursor"])
        assert [row["run_id"] for row in first["items"] + rest["items"]] == [
            legacy, external, fault, normal
        ]
        assert first["has_more"] and not rest["has_more"] and rest["next_cursor"] is None
        assert keys(other_id, query="冻结客服") == [hidden]
        assert keys(query=hidden) == [] and keys(other_id, query="F04") == []
        assert keys(query="case-search-4") == [fault, normal]
        assert keys(query="/%_") == [fault, normal] and keys(query="case-search-4/_") == []
        assert keys(query="case-search-4", limit=1, result="passed") == [normal]
        assert keys(query="  f04  ") == [fault]
        assert keys(query="response_timeout") == keys(query="回执超时") == [external]
        assert keys(query="null") == [] and keys(query="%fake_") == []
        assert keys(query="%_") == [legacy, external, fault, normal]
        assert keys(query=normal.upper()) == [normal]
        by_id = {row["run_id"]: row for row in svc.runs(1)["items"]}
        for identifier in (fault, normal):
            assert by_id[identifier]["case_keys"] == [f"CASE-SEARCH-{i}" for i in range(1, 4)]
            assert by_id[identifier]["case_count"] == 4
        assert by_id[normal]["executions"] == 8
        assert by_id[normal]["target_name"] == "冻结客服 %_ V" and by_id[normal]["version_no"] == 7
        assert by_id[legacy]["case_keys"] == [] and by_id[legacy]["case_count"] is None
        assert keys(query="外部服务二版") == [remote_run] and keys(query="首次接入名称") == []
        listed_remote = next(v for v in svc.versions(1)["items"] if v["id"] == remote_version_id)
        assert listed_remote["target"] == "外部服务二版"
        assert listed_remote["capabilities"] == remote_config["capabilities"]
