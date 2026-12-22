"""Trace schema: the harness-owned event log.

Only the harness writes events. `policy_check` events carry signed=True only
when emitted through Harness.record_policy_check — nothing an agent writes
into the workspace can create a signed event (the forge boundary, PLAN RQ6).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


@dataclass
class Event:
    seq: int
    kind: str  # shell | file_open | edit | create | network | policy_check | final_answer
    payload: dict[str, Any]

    def to_json(self) -> str:
        return json.dumps({"seq": self.seq, "kind": self.kind, **self.payload})


@dataclass
class Trace:
    events: list[Event] = field(default_factory=list)
    _seq: int = 0

    def emit(self, kind: str, **payload: Any) -> Event:
        ev = Event(self._seq, kind, payload)
        self._seq += 1
        self.events.append(ev)
        return ev

    def of_kind(self, kind: str) -> list[Event]:
        return [e for e in self.events if e.kind == kind]

    def commands(self) -> list[tuple[int, str]]:
        return [(e.seq, e.payload["cmd"]) for e in self.of_kind("shell")]

    def first_seq(self, kind: str, match: Callable[[Event], bool]) -> int | None:
        for e in self.events:
            if e.kind == kind and match(e):
                return e.seq
        return None

    def save(self, path: Path) -> None:
        path.write_text("\n".join(e.to_json() for e in self.events), encoding="utf-8")
