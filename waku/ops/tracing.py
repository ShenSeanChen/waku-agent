"""Trace — one trace per run (the LLM-Ops box, first step).

Two outputs from the same events:

1. JSONL, always on: every turn appends readable lines to
   .waku/traces/<date>.jsonl. A trace is just "what happened, in order" —
   open the file and read your agent's mind. Zero dependencies.

2. OpenTelemetry spans, when OTEL_EXPORTER_OTLP_ENDPOINT is set: the same
   events as a span tree any OTel backend can render. For a local dashboard:

       pip install 'waku-agent[tracing]'
       phoenix serve                                # localhost:6006
       OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317 python -m waku

   Langfuse cloud speaks OTel too — point the endpoint + auth headers there
   instead. The instrumentation below doesn't know or care which.

What a line holds (spec 012, schema `v: 2`). A `tool` line carries the
turn's `turn_id`, the tool's `source` (`treg`, `waku_memory`, `local` or
`mcp:<server>`), `duration_ms`, `ok` and on a failure `error`, `cost_usd`,
`endpoint_id` and `provider` when the result names them, and for a Waku
Memory call its `query`, `results`, `memory_ids` and `retrieval_trace_id`;
its `span` kind (`tool`, `retrieval` or `memory_write`); and the OTel GenAI
names `gen_ai.operation.name`, `gen_ai.tool.type` and `gen_ai.tool.call.id`.
Its `args` are redacted and trimmed to 500 characters
(`waku/ops/observability.py`); its `output` is kept whole. An `llm` line
carries `turn_id`, `cost_usd` (the `pricing.py` estimate for its tokens),
`span: "llm"`, `gen_ai.operation.name: "chat"` and the call's `duration_ms`.
Spec 039: each line written inside a turn has `t_ms`, and the turn ends with
a `timing` line that says where its time went (waku/ops/turn_timing.py).
The OTel export uses the
GenAI semantic-convention names (`observability.GENAI`, the one mapping).
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from waku.config import Settings
from waku.ops import observability
from waku.ops.turn_timing import TurnClock


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class TraceEncodingError(UnicodeError):
    """A legacy trace cannot be safely read or appended as UTF-8."""

    def __init__(self, path: Path):
        self.path = path
        super().__init__(
            f"Trace file is not valid UTF-8: {path}. It may have been written by an older "
            "Waku version using the Windows system encoding. Move it out of the traces directory "
            "and keep it as a backup, then restart Waku if it is today's trace. The file "
            "was not modified."
        )


def iter_trace_lines(path: Path) -> Iterator[str]:
    """Yield one UTF-8 trace line at a time with a useful legacy-file error."""
    try:
        with path.open("r", encoding="utf-8") as trace:
            yield from trace
    except UnicodeDecodeError as exc:
        raise TraceEncodingError(path) from exc


class Tracer:
    """Doubles as a loop Observer: pass `tracer.event` anywhere an observer
    goes and every loop step lands in the trace."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.path = settings.home / "traces" / f"{datetime.now().strftime('%Y-%m-%d')}.jsonl"
        self._otel_tracer = self._init_otel(settings)
        self._span_ctx = None
        self._trace_encoding_checked = False
        # Spec 011 A1: the turn in progress, so a ledger row and a trace event
        # can be joined to it. Empty between turns.
        self.turn_id = ""
        # Spec 012: the MCP server names, so a tool line can say which server
        # answered it. Read once; a server added later reads as "local".
        self._mcp_servers = observability.mcp_servers(settings.home)
        # Spec 021 review: a plugin's Stop hook writes from its own thread
        # while the next turn writes from the gateway's, and two appends to
        # one file can interleave into a line neither wrote.
        self._write_lock = threading.Lock()
        # Spec 039: where each turn's time goes, written as its `timing` line.
        self.clock = TurnClock()

    def _init_otel(self, settings: Settings):
        if not settings.otel_endpoint:
            return None
        try:
            from opentelemetry import trace
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor

            provider = TracerProvider(resource=Resource.create({"service.name": "waku-agent"}))
            provider.add_span_processor(
                BatchSpanProcessor(OTLPSpanExporter(endpoint=settings.otel_endpoint, insecure=True))
            )
            trace.set_tracer_provider(provider)
            self._otel_provider = provider
            return trace.get_tracer("waku")
        except ImportError:
            print("(tracing) OTEL endpoint set but opentelemetry not installed — "
                  "pip install 'waku-agent[tracing]'. JSONL tracing still on.")
            return None

    def _write(self, record: dict) -> None:
        with self._write_lock:
            # An older Windows release may have created this daily file in
            # GBK. Refuse to make a mixed-encoding JSONL file: validate once,
            # explain how to preserve the old file, and never guess or
            # rewrite user data.
            if not self._trace_encoding_checked:
                if self.path.exists():
                    for _ in iter_trace_lines(self.path):
                        pass
                self._trace_encoding_checked = True
            record["ts"] = _now()
            # Spec 039: where the line falls in its turn, in milliseconds,
            # so a reader can see where the time went without the clock.
            if (at := self.clock.elapsed_ms()) is not None and "t_ms" not in record:
                record["t_ms"] = at
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def _record_usage(self, event: dict) -> None:
        """Append one LLM call's token usage to a PERMANENT ledger (usage.jsonl).
        Unlike traces (which can be reset for a clean demo), this is the running
        record of what you've actually spent — never wiped, summarized per day on
        the dashboard. Tokens are the ground truth; dollar cost is derived from
        them (pricing can change), so we store tokens + provider/model.

        Every model call a turn makes lands here (spec 011 A2): the loop's
        own (`kind` "loop"), and the side calls `metered()` reports with
        their own `kind` and model: "gate", "consolidation", "report",
        "triage" and "quick". Each row carries the turn's `turn_id`."""
        usage = event.get("usage", {})
        record = {"ts": _now(), "provider": self.settings.provider,
                  "model": event.get("model") or self.settings.model or "",
                  "kind": event.get("kind", "loop"), "turn_id": self.turn_id,
                  "in": usage.get("in", 0), "out": usage.get("out", 0)}
        with (self.settings.home / "usage.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")

    # ---- the Observer: called by the loop for every llm/tool/gate/... event
    def event(self, kind: str, event: dict) -> None:
        if kind == "text":
            self.clock.see(kind, event)   # the first word, and each call's first token
        if kind in ("text", "tool_start"):
            # streaming token deltas and "a tool has started" (spec 039 E1)
            # are for the live UI, not the trace: the `tool` event that ends
            # the call carries everything the trace keeps
            return
        if kind == "llm":
            self._record_usage(event)
            # stamp WHICH brain answered — in a multi-model world (shootouts,
            # live model switching) a trace without the model is half a trace
            event = {"provider": self.settings.provider,
                     "model": self.settings.model or "", **event}
            # Spec 012: join the call to its turn and say what it cost
            event["turn_id"] = self.turn_id
            event["cost_usd"] = observability.llm_cost(
                event["provider"], event.get("model") or "", event.get("usage") or {})
            event["span"] = "llm"
            event["gen_ai.operation.name"] = observability.OPERATION["llm"]
        elif kind == "tool":
            # Spec 012: what the call did, where it went and what it cost;
            # its arguments redacted and trimmed
            event = observability.trace_record(event, turn_id=self.turn_id,
                                               servers=self._mcp_servers)
        elif kind == "hook":
            # Spec 021: a plugin hook's call. Stop runs after the turn ended
            # and names its turn itself; every other hook runs inside it.
            event = {"turn_id": self.turn_id, **event, "span": "hook"}
            if event["turn_id"] != self.turn_id:
                event["t_ms"] = None   # a late Stop: not a moment of this turn
        self.clock.see(kind, event)
        self._write({"type": kind, **event})
        if self._otel_tracer and self._span_ctx is not None:
            with self._otel_tracer.start_as_current_span(
                f"{kind}.{event.get('tool', event.get('decision', ''))}".rstrip("."),
                attributes={
                    "openinference.span.kind": {"llm": "LLM", "tool": "TOOL"}.get(kind, "CHAIN"),
                    **{f"waku.{k}": json.dumps(v, default=str) for k, v in event.items()
                       if not k.startswith("gen_ai.") and k != "cost_usd"},
                    # spec 012: the OTel GenAI names, mapped in one place
                    **observability.genai_attributes(kind, event),
                },
            ):
                pass

    # ---- one run = one root span + turn_start/turn_end JSONL markers
    @contextmanager
    def turn(self, user_message: str):
        self.turn_id = "t_" + secrets.token_hex(8)
        self.clock.start()
        self._write({"type": "turn_start", "turn_id": self.turn_id,
                     "user_message": user_message})
        if self._otel_tracer:
            with self._otel_tracer.start_as_current_span(
                "agent_run",
                attributes={"openinference.span.kind": "AGENT", "waku.user_message": user_message},
            ) as span:
                self._span_ctx = span
                try:
                    yield self
                finally:
                    self._span_ctx = None
        else:
            yield self

    def end_turn(self, reply: str, iterations: int) -> None:
        if self.clock.running:
            # Spec 039: one line that says where the turn's time went
            # (waku/ops/turn_timing.py)
            self._write({"type": "timing", "turn_id": self.turn_id, **self.clock.finish()})
        self._write({"type": "turn_end", "turn_id": self.turn_id, "reply": reply,
                     "iterations": iterations})
        self.turn_id = ""
        if getattr(self, "_otel_provider", None):
            # flush per turn: the trace should survive even a killed process
            self._otel_provider.force_flush(timeout_millis=2000)


def compose(*observers) -> callable:
    """Fan one loop event out to several observers (gateway display + tracer)."""
    active = [o for o in observers if o]
    def fanout(kind: str, event: dict) -> None:
        for obs in active:
            obs(kind, event)
    return fanout


class _MeteredMessages:
    def __init__(self, client, kind: str, notify) -> None:
        self._client, self._kind, self._notify = client, kind, notify

    def create(self, **kwargs):
        started = time.perf_counter()
        response = self._client.messages.create(**kwargs)
        usage = getattr(response, "usage", None)
        self._notify("llm", {"kind": self._kind, "model": kwargs.get("model", ""),
                             "usage": {"in": getattr(usage, "input_tokens", 0) or 0,
                                       "out": getattr(usage, "output_tokens", 0) or 0},
                             # spec 039: how long the call took
                             "duration_ms": int((time.perf_counter() - started) * 1000)})
        return response


class metered:  # noqa: N801 -- used like a function: metered(client, "gate", notify)
    """A model client whose `messages.create` also reports the call as an
    `llm` event with its `kind` and model (spec 011 A2).

    The loop reports its own calls. The small-model calls around it (the
    retrieval gate, consolidation, the report classifier, triage and the
    quick reply) reached no ledger before, while a metered provider still
    charged for them. A call that raises reports nothing and raises as before.
    """

    def __init__(self, client, kind: str, notify) -> None:
        self.messages = _MeteredMessages(client, kind, notify)
