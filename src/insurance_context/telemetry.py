"""Logging and OpenTelemetry tracing for the analyst (the same settings as tigerclaw's backend/orchestrator/tracing.py).

Logging, always on:

    LOG_LEVEL=INFO           DEBUG, INFO, WARNING, ...
    LOG_FORMAT=text          or json: one object per line, with the trace and span ids of the span it was written in
    LOG_FILE=path            also written to this file (the console keeps it too)

Tracing, where the spans go is a setting:

    OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:6006    any OTLP/HTTP collector, e.g. Arize Phoenix or Jaeger
                                                         (base URL: the exporter adds /v1/traces)
    OTEL_TRACES_EXPORTER=console                         spans printed to the log, for a look without a collector
    neither                                              tracing off, no overhead

    OTEL_SERVICE_NAME (ctx-studio), OTEL_PROJECT_NAME (Phoenix's project, tce-analyst), APP_ENV (local).
    OTEL_CAPTURE_TEXT=on puts the question and the answer on the spans; off by default (they stay in the log).

Spans of one question: analyst.turn > jev.read, tool.compute / tool.explain / tool.describe (> ontiq.run), llm.write.
`setup()` is idempotent and never raises: observability must not take the app down.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
import time
from typing import Any, Iterator

_STATE: dict[str, Any] = {"logging": False, "tracing": "off", "detail": ""}
_tracer = None


class _Stderr(logging.StreamHandler):
    """To whatever sys.stderr is when the line is written (a test's capture, a redirected server log)."""

    def __init__(self):
        super().__init__(sys.stderr)

    @property
    def stream(self):
        return sys.stderr

    @stream.setter
    def stream(self, _):
        pass


class _Json(logging.Formatter):
    def format(self, r: logging.LogRecord) -> str:
        out = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(r.created)) + f".{int(r.msecs):03d}Z",
               "level": r.levelname, "logger": r.name, "msg": r.getMessage()}
        out.update(getattr(r, "fields", None) or {})
        ids = _ids()
        if ids:
            out.update(ids)
        if r.exc_info:
            out["exc"] = self.formatException(r.exc_info)
        return json.dumps(out, default=str)


class _Text(logging.Formatter):
    def format(self, r: logging.LogRecord) -> str:
        line = r.getMessage()
        f = getattr(r, "fields", None)
        if f:
            line += "  " + " ".join(f"{k}={v}" for k, v in f.items())
        if r.exc_info:
            line += "\n" + self.formatException(r.exc_info)
        return line


def _ids() -> dict:
    if _tracer is None:
        return {}
    try:
        from opentelemetry import trace
        c = trace.get_current_span().get_span_context()
        return {"trace_id": f"{c.trace_id:032x}", "span_id": f"{c.span_id:016x}"} if c.is_valid else {}
    except Exception:  # noqa: BLE001
        return {}


def setup() -> dict[str, Any]:
    """Logging and tracing from the environment. Idempotent; never raises."""
    setup_logging()
    return _setup_tracing()


def setup_logging() -> None:
    if not _STATE["logging"]:
        try:
            root = logging.getLogger("ctx")
            root.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())
            root.propagate = False
            fmt = _Json() if os.environ.get("LOG_FORMAT", "text").lower() == "json" else _Text()
            handlers: list[logging.Handler] = [_Stderr()]
            if path := os.environ.get("LOG_FILE"):
                handlers.append(logging.FileHandler(path, encoding="utf-8"))
            for h in handlers:
                h.setFormatter(fmt)
                root.addHandler(h)
            _STATE["logging"] = True
        except Exception as exc:  # noqa: BLE001
            print(f"[telemetry] logging not set up: {exc}", file=sys.stderr)


def _setup_tracing() -> dict[str, Any]:
    global _tracer
    if _STATE["tracing"] != "off":
        return _STATE
    otlp = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    console = os.environ.get("OTEL_TRACES_EXPORTER", "").lower() == "console"
    if not otlp and not console:
        return _STATE
    try:
        from opentelemetry import trace
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
        service = os.environ.get("OTEL_SERVICE_NAME", "ctx-studio")
        provider = TracerProvider(resource=Resource.create({
            "service.name": service,
            "openinference.project.name": os.environ.get("OTEL_PROJECT_NAME", "tce-analyst"),  # Phoenix groups by this
            "deployment.environment": os.environ.get("APP_ENV", "local"),
        }))
        if otlp:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
            _STATE.update(tracing="otlp", detail=otlp)
        else:
            from opentelemetry.sdk.trace.export import ConsoleSpanExporter
            provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter(
                out=sys.stderr, formatter=lambda s: s.to_json(indent=None) + "\n")))
            _STATE.update(tracing="console", detail="stderr")
        trace.set_tracer_provider(provider)
        _tracer = trace.get_tracer("tce.analyst")
        logging.getLogger("ctx.telemetry").info(f"tracing to {_STATE['tracing']} ({_STATE['detail']})")
    except Exception as exc:  # noqa: BLE001 - tracing must never take the app down
        _STATE.update(tracing="off", detail=f"disabled: {type(exc).__name__}: {exc}")
        logging.getLogger("ctx.telemetry").warning(f"tracing off: {_STATE['detail']}")
    return _STATE


def status() -> dict[str, Any]:
    return dict(_STATE)


def text_allowed() -> bool:
    return os.environ.get("OTEL_CAPTURE_TEXT", "off").lower() == "on"


def logger(name: str) -> logging.Logger:
    """A logger under "ctx", set up from the environment on first use (the server sets it up at start)."""
    if not _STATE["logging"]:
        setup_logging()
    return logging.getLogger(f"ctx.{name}")


def info(log: logging.Logger, msg: str, **fields: Any) -> None:
    """A log line with fields (columns in json, key=value in text)."""
    log.info(msg, extra={"fields": {k: v for k, v in fields.items() if v is not None}})


def _attr(v: Any):
    return v if isinstance(v, (str, int, float, bool)) else json.dumps(v, default=str)[:2000]


@contextlib.contextmanager
def span(name: str, **attrs: Any) -> Iterator[Any]:
    """A span, the current one inside the block; a no-op when tracing is off. Started explicitly and attached, not
    `start_as_current_span`: a turn is an async generator, and a context token detached in another context raises.
    Worst case one turn loses its nesting; the turn is never broken."""
    if _tracer is None:
        yield None
        return
    from opentelemetry import context as otel_context
    from opentelemetry import trace
    sp = _tracer.start_span(name)
    for k, v in attrs.items():
        if v is not None:
            sp.set_attribute(k, _attr(v))
    try:
        token = otel_context.attach(trace.set_span_in_context(sp))
    except Exception:  # noqa: BLE001
        token = None
    try:
        yield sp
    except BaseException as exc:
        with contextlib.suppress(Exception):
            sp.record_exception(exc)
            sp.set_status(trace.Status(trace.StatusCode.ERROR, str(exc)[:200]))
        raise
    finally:
        if token is not None:
            with contextlib.suppress(Exception):
                otel_context.detach(token)
        with contextlib.suppress(Exception):
            sp.end()


def mark(sp, **attrs: Any) -> None:
    """Attributes set on a span once they are known; nothing when tracing is off."""
    if sp is None:
        return
    for k, v in attrs.items():
        if v is not None:
            with contextlib.suppress(Exception):
                sp.set_attribute(k, _attr(v))
