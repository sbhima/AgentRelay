"""Single-turn subprocess adapter; the recovery layer owns waiting and retries."""
from dataclasses import asdict, dataclass
from pathlib import Path
from collections.abc import Callable
import json
import subprocess
import fcntl
import os
import selectors
import signal
import time
from .storage import save_json
from uuid import UUID


@dataclass
class Result:
    session_id: str | None = None
    completed: bool = False
    turn_started: bool = False
    final_message: str = ""
    error: str | None = None
    returncode: int | None = None
    terminal_error: dict | None = None

    def accept(self, event: dict):
        kind = event.get("type")
        if kind == "thread.started":
            session_id = str(UUID(event["thread_id"]))
            if self.session_id and self.session_id != session_id:
                raise ValueError("Codex returned a different session ID")
            self.session_id = session_id
        elif kind == "turn.started":
            self.turn_started = True
        elif kind == "item.completed":
            item = event.get("item", {})
            if item.get("type") == "agent_message":
                self.final_message = item.get("text", "")
        elif kind == "turn.completed":
            self.completed = True
            self.error = None
            self.terminal_error = None
        elif kind in {"turn.failed", "error"}:
            self.terminal_error = event.get("error", event)
            if not isinstance(self.terminal_error, dict):
                raise ValueError("Expected an error object")
            self.error = json.dumps(self.terminal_error)
            self.completed = False


def command(binary: str, sandbox: str, session_id: str | None, output_schema: Path | None = None, desktop_context: dict | None = None) -> list[str]:
    if sandbox not in {"read-only", "workspace-write"}:
        raise ValueError("Unsupported sandbox")
    if desktop_context is not None:
        from .desktop_permissions import overrides
        if not session_id:
            raise ValueError('Desktop continuation requires an explicit session ID')
        args = [binary, *overrides(desktop_context), 'exec']
    else:
        args = [binary, "--ask-for-approval", "never", "exec", "--sandbox", sandbox]
    if session_id:
        args += ["resume", str(UUID(session_id))]
    if output_schema is not None:
        args += ["--output-schema", str(output_schema.resolve())]
    return args + ["--skip-git-repo-check", "--json", "-"]


def stop_group(process):
    """Only signal the process group created for this invocation."""
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def run_turn(*, prompt: str, workspace: Path, output_dir: Path,
             sandbox: str = "read-only", session_id: str | None = None,
             binary: str = "codex", output_schema: Path | None = None,
             on_session: Callable[[str], None] | None = None, timeout: float = 1800,
             desktop_context: dict | None = None, codex_home: Path | None = None) -> Result:
    args = command(binary, sandbox, session_id, output_schema, desktop_context)
    output_dir.mkdir(parents=True, exist_ok=False)
    result = Result(session_id=session_id)
    with (output_dir / "process.lock").open("a") as lock, \
         (output_dir / "prompt.txt").open("w+", encoding="utf-8") as prompt_file, \
         (output_dir / "events.jsonl").open("wb") as events, \
         (output_dir / "stderr.log").open("w", encoding="utf-8") as stderr:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        prompt_file.write(prompt)
        prompt_file.seek(0)
        process = subprocess.Popen(args, cwd=workspace, stdin=prompt_file,
                                   stdout=subprocess.PIPE, stderr=stderr,
                                   start_new_session=True, pass_fds=(lock.fileno(),),
                                   env=dict(os.environ, CODEX_HOME=str(codex_home)) if codex_home else None)
        deadline = time.monotonic() + timeout
        buffer = b""

        def accept(line):
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError("Expected a JSON event object")
            result.accept(event)
            if event.get("type") == "thread.started" and on_session:
                on_session(result.session_id)

        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Codex turn timeout reached")
                    if not selector.select(min(remaining, 0.5)):
                        continue
                    chunk = os.read(process.stdout.fileno(), 65536)
                    if not chunk:
                        if buffer.strip():
                            accept(buffer)
                        break
                    events.write(chunk)
                    events.flush()
                    buffer += chunk
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        accept(line)
                    if len(buffer) > 8_000_000:
                        raise ValueError("Codex event exceeds 8 MB")
            try:
                result.returncode = process.wait(timeout=max(0.01, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise TimeoutError("Codex turn timeout reached") from None
        except TimeoutError as error:
            result.error = str(error)
            result.completed = False
            result.terminal_error = None
        finally:
            stop_group(process)
            process.stdout.close()
        if result.returncode != 0 or not result.completed or not result.session_id:
            result.error = result.error or "Codex did not complete a turn; inspect stderr.log and events.jsonl"
        (output_dir / "final.txt").write_text(result.final_message, encoding="utf-8")
        # Receipt is written only after the process and its group have stopped.
        save_json(output_dir / "result.json", asdict(result))
    return result
