"""Shared contract between the three parts of the swarm build. Do not change signatures; add fields only.

World (swarm/world.py, scenarios.py)      writes a sandbox stream db, executes actions at tick boundaries.
Swarm  (swarm/agents.py, governor.py, executor.py, run.py)   reads the stream db, proposes, governs, sends, logs.
Logpage (swarm/logpage.py)                reads the JSONL decision log, writes one HTML page.

Stream db: sqlite file with the SAME `packets` table as data/stream.db (columns stream_epoch, seq, tick, kind, data JSON text,
source, received_at). Kinds used: telemetry_pulse, action_receipt, event, flight_playback. Readers open it read-only.
"""
from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, asdict


@dataclass
class Proposal:
    agent: str                       # strategist | navigator | risk | market | scribe
    kind: str                        # 'actions' | 'veto' | 'note'
    reason: str                      # one plain-language sentence
    actions: list = field(default_factory=list)   # validated action dicts (client/actions.py builders)
    est_cost_usd: float = 0.0        # estimated cash spent if sent (0 for veto/note)
    evidence: dict = field(default_factory=dict)  # numbers the decision was based on
    intent: str = ""                 # stable id of the intent, e.g. 'build_sat_2' (used in idempotency keys)

    def to_dict(self): return asdict(self)


# Decision log: one JSON object per line in swarm/logs/<run>.jsonl, append-only. Schema (all rows):
#   {"ts": float, "tick": int, "run": str, "agent": str,
#    "event": "proposal"|"veto"|"held"|"send"|"receipt"|"halt"|"note"|"stop"|"start"|"state",
#    "reason": str, "evidence": dict, "cost_usd": float, "result": "ok"|"fail"|"held"|"blocked"|"" , "keys": [str],
#    "state": {"cash": float, "budget_left": float, "spent": float, "alive": int, "revenue_per_tick": float}}   # 'state' on 'state' rows
# The log page needs only these fields.


class Transport(ABC):
    """How the swarm talks to a game. SandboxTransport (world.py) and LiveTransport (executor.py) implement it."""
    live: bool = False

    @abstractmethod
    def send(self, actions: list, key: str) -> dict:
        """Queue an action batch for the next tick boundary. Returns {'ok': bool, 'queued': int, 'deduplicated': bool}.
        A repeated key must return deduplicated=True and queue nothing."""

    @abstractmethod
    def db_path(self) -> str:
        """Path of the stream db the swarm reads (sandbox db or data/stream.db)."""

    @abstractmethod
    def tick(self) -> int:
        """Current world tick."""

    @abstractmethod
    def advance(self, n: int = 1) -> None:
        """Sandbox: run the world n ticks as fast as possible. Live: wait for n ticks of wall clock."""
