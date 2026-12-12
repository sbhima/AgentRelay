"""Versioned state persisted by atomic replacement."""
from dataclasses import asdict, dataclass
from pathlib import Path
import json
from .storage import save_json


@dataclass
class State:
    goal_file: str
    workspace: str
    sandbox: str = "read-only"
    schema_version: int = 1
    worker_session_id: str | None = None
    phase: str = "ready"
    turn: int = 0
    last_error: str | None = None

    desktop_snapshot: dict | None = None
    codex_home: str | None = None
    handoff_file: str | None = None
    turn_timeout: int = 1800
    wall_deadline: str | None = None
    invocation_started_at: str | None = None
    output_schema: str | None = None
    timezone_name: str | None = None
    reset_buffer_seconds: int = 90
    max_limit_retries: int = 5
    limit_retries: int = 0
    limit_reset_at: str | None = None
    limit_source: str | None = None
    pending_prompt: str | None = None

    def validate(self):
        if self.schema_version != 1:
            raise ValueError("Unsupported state schema")
        if self.phase not in {"ready", "running", "awaiting_review", "failed", "waiting_for_limit", "limit_paused", "desktop_busy"}:
            raise ValueError("Unsupported phase")
        if self.sandbox not in {"read-only", "workspace-write"}:
            raise ValueError("Unsupported sandbox")
        if type(self.turn) is not int or self.turn < 0:
            raise ValueError("Invalid turn counter")
        if not all(isinstance(v, str) and v for v in (self.goal_file, self.workspace)):
            raise ValueError("Invalid goal or workspace")
        from .limits import timestamp
        from zoneinfo import ZoneInfo
        if self.timezone_name is not None:
            ZoneInfo(self.timezone_name)
        for value in (self.reset_buffer_seconds, self.max_limit_retries, self.limit_retries):
            if type(value) is not int or value < 0:
                raise ValueError("Retry counts and buffer must be nonnegative integers")
        if type(self.turn_timeout) is not int or self.turn_timeout < 1:
            raise ValueError("Turn timeout must be a positive integer")
        if self.wall_deadline is not None:
            timestamp(self.wall_deadline)
        if self.limit_reset_at is not None:
            timestamp(self.limit_reset_at)
        if self.phase == "waiting_for_limit" and not (
                self.worker_session_id and self.limit_reset_at and self.pending_prompt):
            raise ValueError("Waiting state requires a session, reset, and prompt")
        if self.desktop_snapshot is not None:
            from .desktop_permissions import overrides
            overrides(self.desktop_snapshot['recorded_permissions'])
            if self.worker_session_id != self.desktop_snapshot['session_id'] or self.workspace != self.desktop_snapshot['cwd']:
                raise ValueError('Desktop session/workspace cannot change after selection')
            if not self.codex_home or not Path(self.codex_home).is_absolute():
                raise ValueError('Desktop session requires its explicit local session store')
        if self.worker_session_id is not None:
            from uuid import UUID
            UUID(self.worker_session_id)

    def save(self, path: Path):
        self.validate()
        save_json(path, asdict(self))

    @classmethod
    def load(cls, path: Path) -> "State":
        state = cls(**json.loads(path.read_text(encoding="utf-8")))
        state.validate()
        return state
