"""Select development cases and prepare bounded, owner-scoped test runs."""

import re
from typing import Literal
from uuid import UUID

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.core.member_targets import accessible_target_filter
from app.evidence.recorder import redact
from app.executors.service import RunService, frozen_case
from app.hosted import FIXTURE, is_hosted
from app.hosted.schemas import Strict, UserText
from app.hosted.service import clean_text, connection, key_for
from app.models import Target, TargetVersion, TestCase
from app.schemas.runs import CreateRun, Limits, RoleBudgets
from app.schemas.workflow import CommitPlan, RunPlan
from app.workbench.guidance import case_guide
from app.workbench.service import WorkbenchService


class SuggestTrial(Strict):
    version_id: int = Field(ge=1)
    goal: UserText = Field(max_length=1200)


class PreviewTrial(SuggestTrial):
    request_id: UUID
    case_ids: list[int] = Field(min_length=1, max_length=4)
    max_calls: int = Field(default=12, ge=1, le=12)
    max_tokens: int = Field(default=30_000, ge=2000, le=120_000)
    platform_budget_microusd: int = Field(default=100_000, ge=0, le=1_000_000)
    fault_profile_id: int | None = Field(default=None, ge=1)
    external_fault: Literal["response_timeout", "tool_error"] | None = None


class ApproveTrial(CommitPlan):
    confirmed: Literal[True]


def terms(text):
    words = re.findall(r"[a-z0-9]{2,}|[\u3400-\u9fff]{2,}", text.casefold())
    return {
        token
        for word in words
        for token in (
            [word[i : i + 2] for i in range(len(word) - 1)]
            if "\u3400" <= word[0] <= "\u9fff"
            else [word]
        )
    }


class TrialCards:
    def __init__(self, workflow):
        self.workflow = workflow
        self.engine = workflow.engine
        self.settings = workflow.settings
        self.workbench = WorkbenchService(self.engine, self.settings)

    def target(self, db, owner, version_id):
        actor = self.workbench._identity(db, owner)
        row = db.execute(
            select(TargetVersion, Target)
            .join(Target)
            .where(
                TargetVersion.id == version_id,
                accessible_target_filter(actor),
                Target.archived_at.is_(None),
            )
        ).one_or_none()
        if row is None:
            raise AgentError("trial_target_unavailable", "找不到所选测试对象版本。", 404)
        return row

    @staticmethod
    def case_filter(kind):
        fixture = TestCase.fixture_json["fixture"].as_string()
        if kind in {"langgraph_booking", "reference_refund"}:
            return (
                fixture
                == ("refund-reference" if kind == "reference_refund" else "booking-default") + "-v1"
            )
        return TestCase.fixture_json["adapter_type"].as_string() == kind

    def suggest(self, owner, body):
        with Session(self.engine) as db:
            version, target = self.target(db, owner, body.version_id)
            goal = self.goal(db, owner, body.goal)
            query = terms(goal)
            rows = db.scalars(
                self.workbench.visible_cases(db, owner)
                .where(self.case_filter(target.adapter_type))
                .order_by(TestCase.id.desc())
                .limit(200)
            )
            ranked = []
            for row in rows:
                try:
                    snapshot = frozen_case(row)
                    guide = case_guide(snapshot)
                except AgentError:
                    continue
                if not guide["prerequisites"]["default_knowledge_compatible"]:
                    continue
                searchable = " ".join(
                    [
                        row.case_key,
                        guide["title"],
                        guide["risk"],
                        *(turn["user"] for turn in row.turns_json),
                    ]
                )
                matches = sorted(query & terms(searchable))
                ranked.append(
                    (
                        len(matches),
                        row.id,
                        {
                            "id": row.id,
                            "key": row.case_key,
                            "revision": row.revision,
                            "title": guide["title"],
                            "turns": len(row.turns_json),
                            "matches": matches[:5],
                            "checks": [a["title"] for a in guide["assertions"]][:8],
                            "private": row.fixture_json.get("fixture") == FIXTURE,
                        },
                    )
                )
            ranked.sort(reverse=True)
            recommended = [row["id"] for score, _, row in ranked[:2] if score >= 2]
            return {
                "goal": goal,
                "version_id": version.id,
                "name": target.name,
                "hosted": is_hosted(target.adapter_type),
                "cases": [r[2] for r in ranked[:16]],
                "recommended": recommended,
                "draft": {
                    "title": goal[:90],
                    "turns": re.findall(r'[「『“"]([^」』”"]{1,1000})[」』”"]', goal)[:4],
                    "prompt": "写出触发问题的原话，再补一条正常对照。"
                    "明确最后一轮应出现或省略的结果。",
                }
                if not recommended
                else None,
            }

    async def preview(self, owner, body, *, chat_request=False):
        with Session(self.engine) as db:
            version, target = self.target(db, owner, body.version_id)
            hosted = is_hosted(target.adapter_type)
            goal = self.goal(db, owner, body.goal)
        if len(set(body.case_ids)) != len(body.case_ids) or min(body.case_ids) < 1:
            raise AgentError("trial_case_ids_invalid", "请核对要执行的用例修订。", 400)
        config = CreateRun(
            request_id=body.request_id,
            target_version_id=version.id,
            case_revision_ids=body.case_ids,
            fault_profile_id=body.fault_profile_id,
            external_fault=body.external_fault,
            limits=Limits(
                concurrency=1,
                timeout_seconds=300,
                max_model_calls=body.max_calls,
                # Chat uses the Workbench default. Redis reserves a conservative token
                # upper bound, which can exceed the legacy 30k limit on the first call.
                max_tokens=Limits().max_tokens if chat_request else body.max_tokens,
            ),
            budgets=RoleBudgets(agent_microusd=0 if hosted else body.platform_budget_microusd),
        )
        return await self.workflow.preview(
            owner,
            RunPlan(configuration=config),
            trial={
                "goal": goal,
                "case_revision_ids": config.case_revision_ids,
                "version_id": version.id,
                "config_hash": version.config_hash,
                **({"source": "copilot_chat"} if chat_request else {}),
            },
        )

    def goal(self, db, owner, text):
        active = connection(db, owner)
        key = key_for(self.settings, active) if active and active.ciphertext else None
        return clean_text(self.settings, redact(text, self.settings), key)

    def result(self, owner, run_id, *, chat_plan=None):
        run = RunService(self.engine, self.settings).read(owner, run_id)
        workflow = run["manifest"].get("workflow") or {}
        trial = workflow.get("trial")
        if not trial or chat_plan and (
            trial.get("source") != "copilot_chat" or workflow["plan_id"] != chat_plan
        ):
            raise AgentError("trial_not_found", "找不到这次操作的运行回执。", 404)
        items = [
            {
                "id": row["execution_id"],
                "key": row["case_key"],
                "status": row["status"],
                "code": (row["error"] or {}).get("code"),
            }
            for row in run["executions"]
        ]
        terminal = run["status"] in {"cancelled", "failed", "completed"}
        if not terminal:
            next_step = (
                "本次执行等待人工确认。打开证据核对当前草稿及原请求。"
                if any(item["status"] == "waiting_input" for item in items) else None
            )
        elif any(item["status"] == "inconclusive" for item in items):
            next_step = "打开证据核对缺失来源和原请求回执，再决定这条用例是否需要补测。"
        elif any(item["status"] == "failed" for item in items):
            next_step = "查看未通过断言，保留触发输入与实际回复，整理缺陷草稿。"
        elif any(item["status"] == "error" for item in items):
            next_step = "先核对错误来源。模型回执未确认时，沿原请求查看。"
        elif run["status"] == "cancelled":
            next_step = "核对取消前已完成的执行及调用记录。"
        else:
            next_step = "可以用同一预期补一条改写输入作为下一轮对照。"
        return {
            "id": run["run_id"],
            "status": run["status"],
            "goal": trial["goal"],
            "version_id": trial["version_id"],
            "items": items,
            "terminal": terminal,
            "next_step": next_step,
        }
