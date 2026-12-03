"""Leased Workbench execution of the same hosted dialogue protocol as chat."""

from datetime import UTC, datetime
from uuid import UUID, uuid5

from app.hosted import MODE
from app.hosted.conversations import HostedConversations
from app.hosted.schemas import SendTurn


def execute(engine, settings, claim, control, recorder):
    manifest = claim["manifest"]
    limits = manifest["limits"]
    chat = HostedConversations(engine, settings)
    turns = []
    for index, turn in enumerate(claim["case"]["dsl"]["turns"]):
        with control.transaction() as (_, _, execution):
            deadline = datetime.fromisoformat(execution.timing_json["deadline"])
        request_id = str(uuid5(UUID(claim["session_id"]), f"hosted-turn:{index}"))

        def before_send(request_id=request_id):
            control.step("hosted_model")
            event_id = recorder.emit(
                "model.started", node="hosted_model", call_id=request_id, **recorder.model_metadata
            )
            with control.transaction() as (_, _, execution):
                saved = execution.timing_json.get("hosted_model_events", {})
                execution.timing_json = {
                    **execution.timing_json,
                    "hosted_model_events": {**saved, request_id: {"started": event_id}},
                }

        receipt = chat.send(
            claim["owner_id"],
            SendTurn(
                request_id=request_id,
                session_id=claim["session_id"],
                text=turn["user"],
                version_id=manifest["target_version_id"],
                expected_turns=index,
            ),
            batch=True,
            generation=manifest["credential_generation"],
            timeout=(deadline - datetime.now(UTC)).total_seconds(),
            max_turns=limits["max_model_calls"],
            max_tokens=limits["max_tokens"],
            before_send=before_send,
        )
        observed = receipt["turns"][index]
        turns.append(observed)
        if observed["status"] != "pending":
            record_receipt(control, recorder, request_id, observed)
        if observed["status"] != "received":
            break
    final = turns[-1]
    unknown = final["status"] in {"pending", "unknown"}
    status = "error" if final["status"] == "failed" else "inconclusive"
    code = "hosted_receipt_unknown" if unknown else final.get("code")
    if final.get("finish") == "length":
        code = "hosted_reply_truncated"
    error = {"category": "model", "code": code} if code else None
    output = {
        "status": "unknown" if unknown else final["status"],
        "assistant_text": final.get("reply") if final.get("finish") == "stop" else None,
        "hosted_receipt": {"session_id": claim["session_id"], "turns": turns, "code": code},
    }
    with control.transaction() as (_, _, execution):
        usage = [turn["usage"] for turn in turns if turn.get("usage") is not None]
        execution.usage_json = {
            **execution.usage_json,
            "hosted": {
                "billing": MODE,
                "requests": sum(not row.get("not_sent") for row in turns),
                "reported_input_tokens": sum(row["input_tokens"] for row in usage),
                "reported_output_tokens": sum(row["output_tokens"] for row in usage),
                "receipt_usage_missing": sum(
                    row.get("usage") is None and not row.get("not_sent") for row in turns
                ),
            },
        }
    return status, output, error


def record_receipt(control, recorder, request_id, observed):
    from app.evidence.recorder import append_event

    with control.transaction() as (session, run, execution):
        events = execution.timing_json.get("hosted_model_events", {})
        entry = events.get(request_id)
        if not entry or "finished" in entry:
            return
        row = append_event(
            session,
            run,
            execution,
            {
                "kind": "model.completed" if observed["status"] == "received" else "model.error",
                "call_id": request_id,
                "code": observed.get("code"),
                "usage": observed["usage"],
                "response": observed.get("reply"),
                **recorder.model_metadata,
            },
            settings=recorder.settings,
            node="hosted_model",
            parent=entry["started"],
        )
        execution.timing_json = {
            **execution.timing_json,
            "hosted_model_events": {**events, request_id: {**entry, "finished": row.event_uuid}},
        }
