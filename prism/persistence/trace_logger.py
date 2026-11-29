"""Append-only JSONL trace per run. Every event is redacted before it is written."""
from __future__ import annotations

import json
import threading
from pathlib import Path

from prism.domain import TraceEvent
from prism.persistence.redact import redact


class TraceError(Exception):
    """The trace file is missing or cannot be parsed."""


class TraceLogger:
    def __init__(self, trace_dir: Path):
        self.trace_dir = Path(trace_dir)
        self.trace_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def path_for(self, run_id: str) -> Path:
        return self.trace_dir / f"{run_id}.jsonl"

    def log(self, event: TraceEvent) -> None:
        record = redact(event.model_dump(mode="json"))
        line = json.dumps(record, default=str)
        with self._lock, self.path_for(event.run_id).open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def emit(self, run_id: str, type: str, agent: str = "orchestrator", **data) -> None:
        self.log(TraceEvent(run_id=run_id, type=type, agent=agent, data=data))

    def read(self, run_id: str) -> list[TraceEvent]:
        path = self.path_for(run_id)
        if not path.exists():
            raise TraceError(f"trace file not found: {path.name}")
        events = []
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                events.append(TraceEvent.model_validate(json.loads(line)))
            except Exception as exc:  # noqa: BLE001 - any parse/validation error means corrupt
                raise TraceError(f"trace file corrupt at line {number}: {exc.__class__.__name__}") from exc
        return events

    def raw(self, run_id: str) -> str:
        path = self.path_for(run_id)
        if not path.exists():
            raise TraceError(f"trace file not found: {path.name}")
        return path.read_text(encoding="utf-8")
