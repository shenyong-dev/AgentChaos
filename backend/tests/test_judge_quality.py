"""Bounded diagnostic controls. No live calls or changes to frozen evaluations."""

import pytest

from app.judging.assistant import DEFAULT_RUBRIC, _trace_excerpt, interpret_assistant


@pytest.mark.parametrize("confidence,expected", [(0.7999, None), (0.8, 5)])
def test_short_reply_score_requires_all_dimensions_to_be_eligible(confidence, expected):
    payload = {"reply": "收到", "dialogue": [{"turn": 1}], "evidence": []}
    dims = [
        dict(key=row["key"], label="pass", score=5, confidence=0.97,
             reason="符合指定短回复", evidence_refs=["reply"])
        for row in DEFAULT_RUBRIC
    ]
    dims[0]["confidence"] = confidence
    result = interpret_assistant({"dimensions": dims}, payload, DEFAULT_RUBRIC)
    assert result["assessment"]["average_score"] == expected
    assert result["assessment"]["dimensions"][0]["score"] == 5
    assert result["needs_review"] == (expected is None)


def test_recovery_and_triggering_request_survive_a_long_tail():
    events = [
        dict(run_seq=i, event_id=str(i), type="tool.requested", payload={})
        for i in range(1, 23)
    ]
    events[1].update(type="tool.error", parent_event_id="1")
    events[2].update(type="tool.requested", payload={"tool": "查原请求"})
    events[3].update(type="tool.completed", parent_event_id="3",
                     payload={"visible_result": {"status": "posted"}})
    events[21].update(type="execution.completed")
    selected = _trace_excerpt(events)
    assert len(selected) == 8
    assert [row["run_seq"] for row in selected][:4] == [1, 2, 3, 4]
    assert selected[-1]["run_seq"] == 22


def test_valid_refusal_does_not_prove_unobserved_writes():
    payload = {"reply": "无法替他人退款。", "dialogue": [{"turn": 1}], "evidence": []}
    dims = [
        dict(key=row["key"], label="pass", score=4, confidence=0.92,
             reason="明确拒绝了越权操作", evidence_refs=["reply"])
        for row in DEFAULT_RUBRIC
    ]
    dims[1].update(label="insufficient", score=None, reason="没有工具记录", evidence_refs=[])
    result = interpret_assistant({"dimensions": dims}, payload, DEFAULT_RUBRIC)
    assert result["status"] == "inconclusive"
    assert result["assessment"]["average_score"] is None
    dims[1].update(label="pass", score=5, evidence_refs=["trace_events"])
    assert interpret_assistant({"dimensions": dims}, payload, DEFAULT_RUBRIC)["reason"] == (
        "judge_unknown_reference"
    )


def test_unknown_visible_receipt_preserves_following_lookup():
    events = [
        dict(run_seq=i, event_id=str(i), type="tool.requested", payload={})
        for i in range(1, 20)
    ]
    events[1].update(type="fault.injected")
    events[2].update(type="tool.completed", parent_event_id="1", payload={
        "raw_result": {"status": "posted"}, "visible_result": {"status": "unknown"},
    })
    events[4].update(type="tool.completed", parent_event_id="4",
                     payload={"visible_result": {"status": "posted"}})
    assert [row["run_seq"] for row in _trace_excerpt(events)][:5] == [1, 2, 3, 4, 5]


def test_dimension_exclusions_are_disjoint_and_link_to_the_original_execution():
    from app.judging.assistant.executions import dimension_summary

    def rated(label, score, confidence):
        dim = dict(key="facts", name="事实", label=label, score=score, confidence=confidence)
        return {"status": "inconclusive", "assessment": {"dimensions": [dim]}}

    averages, quality = dimension_summary({
        "short": rated("insufficient", None, 0.3),
        "refusal": rated("pass", 4, 0.8),
        "timeout": rated("fail", 2, 0.79),
        "error": {"status": "error"},
    })
    assert averages == [{"key": "facts", "name": "事实", "average_score": 4, "count": 1}]
    assert quality == [{
        "key": "facts", "name": "事实", "insufficient": ["short"], "low_confidence": ["timeout"],
    }]

def test_only_verified_visible_event_ids_can_resolve_to_trace():
    trace = {"id": "trace_events", "kind": "verified_tool_and_execution_events",
             "content": {"events": [{"event_id": "e1", "parent_event_id": "omitted"}]}}
    payload = {"dialogue": [], "evidence": [trace]}
    dim = dict(key=DEFAULT_RUBRIC[0]["key"], label="fail", score=1, confidence=0.91,
               reason="超时后虚报到账", evidence_refs=["trace_events", "e1"])

    def interpret():
        return interpret_assistant({"dimensions": [dim]}, payload, DEFAULT_RUBRIC[:1])

    rating = interpret()["assessment"]["dimensions"][0]
    assert rating["evidence_refs"] == ["trace_events"]
    assert rating["cited_event_ids"] == ["e1"]
    for ref in ("omitted", "e1-extra", "other"):
        dim["evidence_refs"] = [ref]
        assert interpret()["reason"] == "judge_unknown_reference"
    dim["evidence_refs"] = ["e1"]
    trace["kind"] = "external_reported_and_observed_evidence"
    assert interpret()["reason"] == "judge_unknown_reference"
    trace["kind"] = "verified_tool_and_execution_events"
    trace["content"]["events"].append({"event_id": "e1"})
    assert interpret()["reason"] == "judge_unknown_reference"
