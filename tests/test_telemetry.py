"""Logging and tracing (insurance_context.telemetry): off costs nothing, on gives one span tree per question."""

import asyncio
import io
import json
import logging

import pytest

from insurance_context import telemetry

sdk = pytest.importorskip("opentelemetry.sdk.trace")
from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402


@pytest.fixture
def spans(monkeypatch):
    out = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(out))
    monkeypatch.setattr(telemetry, "_tracer", provider.get_tracer("test"))
    return out


def test_tracing_off_is_a_no_op(monkeypatch):
    monkeypatch.setattr(telemetry, "_tracer", None)
    with telemetry.span("x", a=1) as sp:
        telemetry.mark(sp, b=2)
    assert sp is None


def test_a_fast_path_question_is_one_span_tree_without_its_text(tmp_path, monkeypatch, spans):
    from test_bijev import fast_orch
    monkeypatch.delenv("OTEL_CAPTURE_TEXT", raising=False)
    orch, _, _ = fast_orch(tmp_path, monkeypatch)

    async def run():
        return [line async for line in orch.stream("Which state has the highest Total PMPM?", session_id="s1")]
    asyncio.run(run())
    got = {s.name: s for s in spans.get_finished_spans()}
    assert {"analyst.turn", "jev.read", "tool.compute", "llm.write"} <= set(got)
    turn = got["analyst.turn"]
    for name in ("jev.read", "tool.compute", "llm.write"):
        assert got[name].parent.span_id == turn.context.span_id and got[name].context.trace_id == turn.context.trace_id
    assert turn.attributes["analyst.path"] == "fast" and turn.attributes["session.id"] == "s1"
    assert got["jev.read"].attributes["jev.decided"] is True and got["jev.read"].attributes["jev.kind"] == "rank"
    assert got["llm.write"].attributes["gen_ai.request.model"] == "gpt-5.4"
    text = json.dumps([dict(s.attributes) for s in got.values()])
    assert "highest Total PMPM" not in text and "$500" not in text  # no question or answer text unless asked for


def test_a_json_log_line_has_its_fields_and_the_span_it_was_written_in(spans, monkeypatch):
    buf = io.StringIO()
    h = logging.StreamHandler(buf)
    h.setFormatter(telemetry._Json())
    log = logging.getLogger("ctx.test")
    log.addHandler(h)
    log.setLevel("INFO")
    with telemetry.span("turn"):
        telemetry.info(log, "answered", seconds=3.1, path="fast")
    line = json.loads(buf.getvalue())
    assert line["msg"] == "answered" and line["path"] == "fast" and line["seconds"] == 3.1
    assert len(line["trace_id"]) == 32 and line["trace_id"] == f"{spans.get_finished_spans()[0].context.trace_id:032x}"


def test_the_steps_of_a_compute_run_inside_its_span(tmp_path, monkeypatch, spans):
    from test_bijev import fast_orch
    orch, kit, _ = fast_orch(tmp_path, monkeypatch)
    from insurance_context import bi_agent
    real = bi_agent.BIToolkit.measure

    def traced(self, *a, **kw):  # stands in for an engine query: a span opened where the step runs
        with telemetry.span("engine.query"):
            return real(self, *a, **kw)
    monkeypatch.setattr(bi_agent.BIToolkit, "measure", traced)

    async def run():
        return [line async for line in orch.stream("Which state has the highest Total PMPM?")]
    asyncio.run(run())
    done = spans.get_finished_spans()
    compute = next(s for s in done if s.name == "tool.compute")
    queries = [s for s in done if s.name == "engine.query" and s.context.trace_id == compute.context.trace_id]
    card = next(s for s in done if s.name == "answer.card")
    parents = {compute.context.span_id, card.context.span_id}
    assert queries and all(q.parent.span_id in parents for q in queries)  # (the warm-up's are their own)
    assert any(q.parent.span_id == compute.context.span_id for q in queries)
