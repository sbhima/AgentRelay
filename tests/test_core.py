import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent_loop.goal import Goal
from agent_loop.runner import Result, command, run_turn
from agent_loop.state import State

SESSION = "01a21729-d9bd-7da0-a2ec-8d0a97a96334"


class CoreTests(unittest.TestCase):
    def test_example_goal(self):
        goal = Goal.read(Path("examples/GOAL.md"))
        self.assertEqual(goal.verifier_commands[0][:3], ("python3", "-m", "unittest"))
        self.assertEqual(len(goal.done_when), 2)

    def test_missing_verifier_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "goal.md"
            path.write_text("# Goal\nDo work\n# Done when\n- [ ] Work done\n")
            with self.assertRaises(ValueError):
                Goal.read(path)

    def test_state_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            state = State("/goal.md", directory, worker_session_id=SESSION)
            state.save(path)
            self.assertEqual(state, State.load(path))

    def test_failed_replace_preserves_old_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            state = State("/goal.md", directory)
            state.save(path)
            state.turn = 1
            with patch("agent_loop.storage.os.replace", side_effect=OSError("disk failure")):
                with self.assertRaises(OSError):
                    state.save(path)
            self.assertEqual(State.load(path).turn, 0)
            self.assertEqual(list(Path(directory).glob(".state-*")), [])

    def test_future_schema_rejected(self):
        with self.assertRaises(ValueError):
            State("/goal.md", "/workspace", schema_version=2).validate()

    def test_resume_uses_exact_id_and_sandbox(self):
        args = command("codex", "read-only", SESSION)
        self.assertIn(SESSION, args)
        self.assertNotIn("--last", args)
        self.assertNotIn("--ephemeral", args)
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
        with self.assertRaises(ValueError):
            command("codex", "read-only", "--last")

    def test_session_mismatch_rejected(self):
        result = Result(session_id=SESSION)
        with self.assertRaises(ValueError):
            result.accept({"type": "thread.started", "thread_id": "00000000-0000-0000-0000-000000000000"})

    def fake_run(self, directory, lines, exitcode=0):
        binary = Path(directory) / "fake-codex"
        binary.write_text("#!/usr/bin/env python3\nimport sys\nsys.stdin.read()\n"
                          + "\n".join(f"print({json.dumps(json.dumps(line))}, flush=True)" for line in lines)
                          + f"\nsys.exit({exitcode})\n")
        binary.chmod(0o700)
        captured = []
        result = run_turn(prompt="literal $(no-shell)", workspace=Path(directory),
                          output_dir=Path(directory) / "output", binary=str(binary),
                          on_session=captured.append)
        return result, captured

    def test_subprocess_stream_and_session_capture(self):
        with tempfile.TemporaryDirectory() as directory:
            result, captured = self.fake_run(directory, [
                {"type": "thread.started", "thread_id": SESSION},
                {"type": "future.event", "value": 42},
                {"type": "item.completed", "item": {"type": "agent_message", "text": "hello"}},
                {"type": "turn.completed"},
            ])
            self.assertEqual(captured, [SESSION])
            self.assertIsNone(result.error)
            self.assertEqual(result.final_message, "hello")
            self.assertEqual(len((Path(directory) / "output/events.jsonl").read_text().splitlines()), 4)

    def test_exit_zero_without_completion_is_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            result, _ = self.fake_run(directory, [{"type": "thread.started", "thread_id": SESSION}])
            self.assertIsNotNone(result.error)

    def test_nonzero_exit_is_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            result, _ = self.fake_run(directory, [
                {"type": "thread.started", "thread_id": SESSION}, {"type": "turn.completed"}], 1)
            self.assertIsNotNone(result.error)

    def test_synthetic_limit_preserved_without_guessing_reset(self):
        # Synthetic adapter contract, NOT a captured Codex limit event.
        with tempfile.TemporaryDirectory() as directory:
            result, _ = self.fake_run(directory, [
                {"type": "thread.started", "thread_id": SESSION},
                {"type": "turn.failed", "error": {"code": "usage_limit_exceeded"}}], 1)
            self.assertIn("usage_limit_exceeded", result.error)


if __name__ == "__main__":
    unittest.main()
