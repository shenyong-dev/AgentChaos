"""Opt-in SQL/Redis workloads. No live model, broker, or wall-clock pass threshold."""

import json
import os
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from statistics import median
from uuid import uuid4

import pytest
from agent_test_support import OfflineGateway, message
from langchain_core.messages import AIMessage
from sqlalchemy import event
from test_executor import add_case
from test_interactive import fixture, infrastructure  # noqa: F401
from test_reports import lab  # noqa: F401

from app.evidence.reader import TraceReader
from app.executors.runner import run_execution
from app.reports.service import ReportService
from app.schemas.runs import CreateRun, Limits

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("AC_INTEGRATION") != "1" or os.getenv("AC_WORKLOAD") != "1",
        reason="Requires disposable MySQL schemas, isolated Redis and explicit opt-in",
    ),
]


def measure(engine, read):
    queries = []

    def count(conn, cursor, statement, parameters, context, many):
        queries.append(statement.split()[0])

    samples = []
    event.listen(engine, "before_cursor_execute", count)
    try:
        for _ in range(5):
            queries.clear()
            start = time.perf_counter()
            result = read()
            samples.append(round((time.perf_counter() - start) * 1000, 2))
    finally:
        event.remove(engine, "before_cursor_execute", count)
    tracemalloc.start()
    try:
        assert read() == result
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return result, dict(sql=len(queries), median_ms=median(samples), ms=samples, peak_bytes=peak)


def test_parallel_execution_and_history(lab):  # noqa: F811
    engine, client, settings, runtime, runs, _ = lab
    concurrency = min(5, settings.run_concurrency)
    cases = [add_case(engine) for _ in range(20)]
    request = CreateRun(
        request_id=uuid4(),
        target_version_id=runtime.version_id,
        case_revision_ids=cases,
        repetitions=5,
        limits=Limits(concurrency=concurrency, timeout_seconds=900),
    )
    started = time.perf_counter()
    cpu = time.process_time()
    run = runs.create(1, request)
    assert runs.create(1, request) == run
    executions = runs.read(1, run)["executions"]
    keys = {row["execution_id"] for row in executions}
    assert len(keys) == len(executions) == 100

    def execute(key):
        gateway = OfflineGateway()
        gateway.queue.append(AIMessage(content=f"Offline {key}"))
        value = run_execution(engine, client, settings, key, gateway_factory=lambda *_: gateway)
        assert value["claimed"] and value["status"] == "passed", value
        assert len(gateway.calls) == 1

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        list(pool.map(execute, sorted(keys)))
    duration = time.perf_counter() - started
    cpu_seconds = time.process_time() - cpu
    last = runs.read(1, run)
    assert last["status"] == "completed"
    for row in last["executions"]:
        assert row["output"]["assistant_text"] == "Offline " + row["execution_id"]
    key = executions[0]["execution_id"]
    assert (
        run_execution(engine, client, settings, key, gateway_factory=lambda *_: OfflineGateway())[
            "claimed"
        ]
        is False
    )
    assert runs.read(1, run)["executions"] == last["executions"]

    reader = TraceReader(engine, settings)
    page = reader.page(1, run, limit=73)
    sequence = []
    while True:
        sequence.extend(item["event"]["run_seq"] for item in page["items"])
        if not page["has_more"]:
            break
        reader = TraceReader(engine, settings)
        page = reader.page(1, run, after=page["next_cursor"], limit=73)
        assert page["items"]
    assert sequence == list(range(1, page["high_watermark"] + 1))
    service = ReportService(engine, settings)
    report, cost = measure(engine, lambda: service.read(1, run))
    assert {row["execution_id"] for row in report["executions"]} == keys
    assert all(row["evidence_integrity"]["complete"] for row in report["executions"])
    _, trend = measure(engine, lambda: service.trends(1, run))
    assert cost["sql"] < len(keys) and trend["sql"] < len(keys)
    print(
        "WORKLOAD",
        json.dumps(
            dict(
                executions=len(keys),
                workers=concurrency,
                seconds=duration,
                cpu_seconds=cpu_seconds,
                events=len(sequence),
                report=cost,
                trends=trend,
                redis_bytes=client.info("memory")["used_memory"],
            )
        ),
        flush=True,
    )


def test_conversation_reconnect(fixture):  # noqa: F811
    service, gateways, create = fixture
    view = create()
    key = view["session_id"]
    gateway = gateways[key]
    samples = []
    start = time.process_time()
    used = service.redis.info("memory")["used_memory"]
    for i in range(40):
        gateway.queue.append(AIMessage(content=f"Offline reply {i}"))
        body = message(view, f"Offline message {i}")
        t = time.perf_counter()
        view = service.act(1, key, body, "message")
        samples.append(round((time.perf_counter() - t) * 1000, 2))
        assert view["assistant_text"] == f"Offline reply {i}"
        assert view["revision"] == i + 1
        if i % 10 == 9:
            recovered = service.view(1, key)
            assert recovered["revision"] == view["revision"]
            assert service.receipt(1, key, body["request_id"])["status"] == "completed"
            view = service.act(1, key, body, "message")
            assert view["revision"] == recovered["revision"]
            assert view["usage"] == recovered["usage"]
        assert len(gateway.calls) == i + 1
    print(
        "CHAT",
        json.dumps(
            dict(
                turns=len(samples),
                cpu_seconds=time.process_time() - start,
                first5_ms=median(samples[:5]),
                last5_ms=median(samples[-5:]),
                ms=samples,
                redis_delta=service.redis.info("memory")["used_memory"] - used,
            )
        ),
        flush=True,
    )
