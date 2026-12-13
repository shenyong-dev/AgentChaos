import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import TypeAdapter

from app.agents.registry import ToolRegistry
from app.schemas.assertions import Assertion
from app.schemas.cases import Candidate, CandidateReview
from app.schemas.contracts import TestCaseDraft
from app.schemas.contracts import TraceEvent as LegacyTraceEvent
from app.schemas.copilot import CopilotAnswer, CopilotAsk, CopilotCreate
from app.schemas.datasets import DatasetReview
from app.schemas.events import TraceEvent
from app.schemas.faults import FaultSpec
from app.schemas.guidance import GuideAction, GuideContext
from app.schemas.interactive import InteractionCreate
from app.schemas.judging import (
    DisagreementReview,
    ExecutionJudgeReview,
    HumanLabel,
    Judgment,
    JudgmentV2,
)
from app.schemas.metamorphic import RelationCatalog
from app.schemas.readiness import ReadinessReport
from app.schemas.workflow import CommitPlan, RunPlan
from app.tools.booking import booking_tool_contracts

destination = Path(__file__).resolve().parents[2] / "docs" / "architecture"


def openapi_schema():
    from app.main import app

    return app.openapi()


CONTRACTS = (
    ("openapi.json", openapi_schema),
    ("guidance-context.schema.json", lambda: GuideContext.model_json_schema()),
    ("guidance-action.schema.json", lambda: GuideAction.model_json_schema()),
    ("copilot-create.schema.json", lambda: CopilotCreate.model_json_schema()),
    ("copilot-ask.schema.json", lambda: CopilotAsk.model_json_schema()),
    ("copilot-answer.schema.json", lambda: CopilotAnswer.model_json_schema()),
    ("run-plan.schema.json", lambda: RunPlan.model_json_schema()),
    ("run-commit.schema.json", lambda: CommitPlan.model_json_schema()),
    ("readiness-v1.schema.json", lambda: ReadinessReport.model_json_schema()),
    ("interactive-create.schema.json", lambda: InteractionCreate.model_json_schema()),
    ("test-case.schema.json", lambda: TestCaseDraft.model_json_schema()),
    ("trace-event.schema.json", lambda: TraceEvent.model_json_schema()),
    ("trace-event-v1.0.schema.json", lambda: LegacyTraceEvent.model_json_schema()),
    ("fault-profile.schema.json", lambda: FaultSpec.model_json_schema()),
    ("metamorphic.schema.json", lambda: RelationCatalog.model_json_schema()),
    ("case-candidate.schema.json", lambda: Candidate.model_json_schema()),
    ("case-review.schema.json", lambda: CandidateReview.model_json_schema()),
    ("semantic-judgment.schema.json", lambda: Judgment.model_json_schema()),
    ("semantic-judgment-v2.schema.json", lambda: JudgmentV2.model_json_schema()),
    ("semantic-human-label.schema.json", lambda: HumanLabel.model_json_schema()),
    ("semantic-review.schema.json", lambda: DisagreementReview.model_json_schema()),
    ("execution-semantic-review.schema.json", lambda: ExecutionJudgeReview.model_json_schema()),
    ("dataset-review.schema.json", lambda: DatasetReview.model_json_schema()),
    ("assertion.schema.json", lambda: TypeAdapter(Assertion).json_schema()),
    ("booking-tools.schema.json", lambda: booking_tool_contracts()),
    (
        "agent-tools.schema.json",
        lambda: {"version": "booking-registry-v1", "tools": ToolRegistry(None, None).schemas},
    ),
)


def contract_bytes(path: Path, builder):
    newline = b"\r\n" if path.is_file() and b"\r\n" in path.read_bytes() else b"\n"
    content = json.dumps(builder(), ensure_ascii=False, indent=2) + "\n"
    return content.encode().replace(b"\n", newline)


def drifted_contracts(contracts):
    drifted = []
    for name, builder in contracts:
        path = destination / name
        if not path.is_file() or path.read_bytes() != contract_bytes(path, builder):
            drifted.append(name)
    return drifted


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Export or verify architecture contract files.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify existing docs/architecture contracts without modifying files.",
    )
    args = parser.parse_args(argv)
    if args.check:
        drifted = drifted_contracts(CONTRACTS)
        if drifted:
            print("Contract drift detected: " + ", ".join(drifted), file=sys.stderr)
            return 1
        print(f"All {len(CONTRACTS)} architecture contracts match current source.")
        return 0
    destination.mkdir(parents=True, exist_ok=True)
    for name, builder in CONTRACTS:
        path = destination / name
        path.write_bytes(contract_bytes(path, builder))
        print(f"Exported {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
