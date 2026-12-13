"""Leased Workbench execution of the same hosted dialogue protocol as chat."""

from datetime import UTC, datetime
from uuid import UUID, uuid5

from app.evidence.recorder import append_event
from app.hosted import MODE
from app.hosted.conversations import HostedConversations, provider_requests
from app.hosted.schemas import SendTurn


def execute(engine, settings, claim, control, recorder):
    manifest = claim["manifest"]
    limits = manifest["limits"]
    chat = HostedConversations(engine, settings)
    case_turns = claim["case"]["dsl"]["turns"]
    total = len(case_turns)
    fault = manifest.get("external_fault")
    configured_turn = manifest.get("external_fault_turn")
    target_fault_index = (
        (min(configured_turn, total) - 1) if configured_turn else (total - 1)
    ) if fault else None
    turns = []
    for index, turn in enumerate(case_turns):
        with control.transaction() as (_, _, execution):
            deadline = datetime.fromisoformat(execution.timing_json["deadline"])
        request_id = str(uuid5(UUID(claim["session_id"]), f"hosted-turn:{index}"))
        turn_fault = fault if target_fault_index == index else None

        def record_dispatch(request_id=request_id):
            with control.transaction() as (session, run, execution):
                saved = execution.timing_json.get("hosted_model_events", {})
                if request_id in saved:
                    return
                started = append_event(
                    session, run, execution,
                    {"kind": "model.started", "call_id": request_id, **recorder.model_metadata},
                    settings=recorder.settings, node="hosted_model",
                )
                execution.timing_json = {
                    **execution.timing_json,
                    "hosted_model_events": {**saved, request_id: {"started": started.event_uuid}},
                }

        def on_tool_event(record, request_id=request_id):
            call_id = f"{request_id}:{record['id']}"
            requested = recorder.emit(
                "tool.requested",
                node="hosted_mock_tool",
                tool_call_id=call_id,
                tool=record["name"],
                arguments=record["arguments"],
            )
            code = (
                "simulated_tool_error" if record.get("fault_injected")
                else "unknown_mock_tool" if record.get("unknown_tool") else None
            )
            recorder.emit(
                "tool.error" if code else "tool.completed",
                node="hosted_mock_tool",
                tool_call_id=call_id,
                parent=requested,
                tool=record["name"],
                visible_result=record["mock_response"],
                code=code,
                dispatched=False,
            )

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
            max_calls=limits["max_model_calls"],
            max_tokens=limits["max_tokens"],
            before_send=lambda: control.step("hosted_model"),
            record_dispatch=record_dispatch,
            fault=turn_fault,
            on_tool_event=on_tool_event,
        )
        observed = receipt["turns"][index]
        turns.append(observed)
        if observed["status"] != "pending":
            record_receipt(control, recorder, request_id, observed, index + 1, turn_fault)
        if observed["status"] != "received":
            break
    final = turns[-1]
    unknown = final["status"] in {"pending", "unknown"}
    status = "error" if final["status"] == "failed" else "inconclusive"
    code = final.get("code") or ("hosted_receipt_unknown" if unknown else None)
    if final.get("finish") == "length" and not code:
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
                "requests": sum(provider_requests(row) for row in turns),
                "reported_input_tokens": sum(row["input_tokens"] for row in usage),
                "reported_output_tokens": sum(row["output_tokens"] for row in usage),
                "receipt_usage_missing": sum(
                    row.get(
                        "unreported_calls", provider_requests(row) if row["usage"] is None else 0
                    )
                    for row in turns
                ),
            },
        }
    return status, output, error


def record_receipt(control, recorder, request_id, observed, turn, fault):
    with control.transaction() as (session, run, execution):
        events = execution.timing_json.get("hosted_model_events", {})
        entry = events.get(request_id, {})
        if "finished" in entry:
            return
        parent = entry.get("started")
        if fault:
            applied = observed.get("simulated_fault") == fault
            source = (
                "mock_tool" if fault == "tool_error"
                else "platform_after_receipt" if fault == "truncated_response"
                else "platform_before_send"
            )
            fault_row = append_event(
                session, run, execution,
                {
                    "kind": "hosted.fault.injected" if applied else "hosted.fault.not_applied",
                    "fault_type": fault, "request_id": request_id, "turn": turn,
                    "source": source, "delay_ms": observed.get("delay_ms"),
                },
                settings=recorder.settings, node="hosted_model", parent=parent,
            )
            if parent is None:
                parent = fault_row.event_uuid
        row = append_event(
            session,
            run,
            execution,
            {
                "kind": "model.completed" if observed["status"] == "received" else "model.error",
                "call_id": request_id,
                "code": observed.get("code"),
                "usage": observed["usage"],
                "model_requests": provider_requests(observed),
                "response": observed.get("reply"),
                **recorder.model_metadata,
            },
            settings=recorder.settings,
            node="hosted_model",
            parent=parent,
        )
        execution.timing_json = {
            **execution.timing_json,
            "hosted_model_events": {**events, request_id: {**entry, "finished": row.event_uuid}},
        }
