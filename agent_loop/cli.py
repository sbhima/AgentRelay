"""Initialize, inspect, run a turn, or recover a saved quota wait."""
import argparse
from dataclasses import asdict
import fcntl
import json
import signal
import os
from pathlib import Path

from .goal import Goal
from .recovery import execute
from .state import State
from .loop import LoopState, initialize, run_loop
from .operations import export_launchd


def main() -> int:
    def terminate(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, terminate)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, default=Path(".runs/default"))
    sub = parser.add_subparsers(dest="action", required=True)
    init = sub.add_parser("init")
    init.add_argument("--goal", type=Path, required=True)
    init.add_argument("--workspace", type=Path, default=Path.cwd())
    init.add_argument("--sandbox", choices=["read-only", "workspace-write"], default="read-only")
    init.add_argument("--timezone", help="IANA timezone used by Codex reset messages, e.g. Asia/Kolkata")
    init.add_argument("--reset-buffer", type=int, default=90)
    init.add_argument("--max-limit-retries", type=int, default=5)
    sub.add_parser("status")
    turn = sub.add_parser("turn")
    turn.add_argument("--prompt", help="Required for continuation; initial turn uses GOAL.md")
    turn.add_argument("--codex", default="codex")
    turn.add_argument("--no-caffeinate", action="store_true")
    resume = sub.add_parser("resume", help="Continue a saved usage-limit wait or blocked desktop handoff")
    resume.add_argument("--codex", default="codex")
    resume.add_argument("--no-caffeinate", action="store_true")
    loop_init = sub.add_parser("loop-init", help="Create a dedicated Git worktree and worker/reviewer loop")
    loop_init.add_argument("--goal", type=Path, required=True)
    loop_init.add_argument("--workspace", type=Path, required=True)
    loop_init.add_argument("--timezone")
    loop_init.add_argument("--reset-buffer", type=int, default=90)
    loop_init.add_argument("--max-limit-retries", type=int, default=5)
    loop_init.add_argument("--max-cycles", type=int, default=30)
    loop_init.add_argument("--verifier-timeout", type=int, default=300)
    loop_init.add_argument("--max-wall-seconds", type=int, default=604800)
    loop_init.add_argument("--turn-timeout", type=int, default=1800)
    loop_init.add_argument("--protect-path", action="append", default=[], help="Repository-relative glob vetoed before verification")
    loop_init.add_argument("--no-notifications", action="store_true")
    loop_init.add_argument("--no-handoff", action="store_true")
    adopt = sub.add_parser("desktop-init", help="Select an exact desktop session for constrained CLI continuation")
    adopt.add_argument("--session-id", required=True)
    adopt.add_argument("--goal", type=Path, required=True)
    adopt.add_argument("--codex", default="codex")
    adopt.add_argument("--codex-home", type=Path, default=Path(os.environ.get("CODEX_HOME", Path.home()/".codex")))
    adopt.add_argument("--timezone")
    adopt.add_argument("--reset-buffer", type=int, default=90)
    adopt.add_argument("--max-limit-retries", type=int, default=5)
    desktop = sub.add_parser("desktop-inspect", help="Inspect one selected session; does not adopt or resume it")
    desktop.add_argument("--session-id", required=True)
    desktop.add_argument("--codex-home", type=Path, default=Path(os.environ.get("CODEX_HOME", Path.home()/".codex")))
    scan = sub.add_parser("session-scan", help="Read session metadata only; never resume external sessions")
    scan.add_argument("--codex-home", type=Path, default=Path(os.environ.get("CODEX_HOME", Path.home()/".codex")))
    service = sub.add_parser("service-export", help="Generate a launchd plist for this loop; does not install it")
    service.add_argument("--codex", default="codex")
    run = sub.add_parser("run", help="Run or resume the worker/reviewer loop")
    run.add_argument("--codex", default="codex")
    run.add_argument("--no-caffeinate", action="store_true")
    args = parser.parse_args()
    if args.action == "desktop-inspect":
        from .desktop import inspect_session
        try:
            print(json.dumps(inspect_session(args.codex_home, args.session_id), indent=2))
            return 0
        except (ValueError, OSError) as error:
            print(f"error: {error}")
            return 1
    if args.action == "session-scan":
        from .sessions import inventory
        print(json.dumps(inventory(args.codex_home), indent=2))
        return 0
    run_dir = args.run_dir.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / "state.json"
    try:
        with (run_dir / ".lock").open("a") as lock:
            try:
                if args.action != "status":
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("Another process owns this run") from None
            loop_path = run_dir / "loop.json"
            if args.action == "desktop-init":
                from .desktop import initialize_desktop
                state = initialize_desktop(run_dir, args.goal, args.session_id, args.codex_home,
                                           binary=args.codex, timezone_name=args.timezone,
                                           reset_buffer=args.reset_buffer, max_limit_retries=args.max_limit_retries)
                print(json.dumps(asdict(state), indent=2))
                return 0
            if args.action == "loop-init":
                state = initialize(run_dir, args.goal, args.workspace, max_cycles=args.max_cycles,
                                   verifier_timeout=args.verifier_timeout, timezone_name=args.timezone,
                                   reset_buffer=args.reset_buffer, max_limit_retries=args.max_limit_retries,
                                   max_wall_seconds=args.max_wall_seconds, turn_timeout=args.turn_timeout,
                                   protected_paths=args.protect_path, notifications=not args.no_notifications, handoffs=not args.no_handoff)
                print(json.dumps(asdict(state), indent=2))
                return 0
            if args.action == "service-export":
                print(export_launchd(run_dir, binary=args.codex))
                return 0
            if args.action == "run":
                state = run_loop(run_dir, binary=args.codex, awake=not args.no_caffeinate)
                print(json.dumps(asdict(state), indent=2))
                return 0 if state.phase == "done" else 1
            if loop_path.exists():
                if args.action != "status":
                    raise ValueError("This is a loop run; use run, not turn/resume/init")
                state = LoopState.load(loop_path)
                summary = asdict(state)
                child_path = (run_dir / "worker/state.json" if state.phase == "worker" else
                              run_dir / f"cycle-{state.cycle:04d}/reviewer/state.json"
                              if state.phase == "reviewing" else None)
                if child_path is not None and child_path.exists():
                    summary["active_session"] = asdict(State.load(child_path))
                print(json.dumps(summary, indent=2))
                return 0
            if args.action == "init":
                if path.exists():
                    raise ValueError("Run already exists; choose a new --run-dir")
                Goal.read(args.goal)
                if not args.workspace.is_dir():
                    raise ValueError("Workspace must be a directory")
                State(str(args.goal.resolve()), str(args.workspace.resolve()), args.sandbox,
                      timezone_name=args.timezone, reset_buffer_seconds=args.reset_buffer,
                      max_limit_retries=args.max_limit_retries).save(path)
            elif args.action in {"turn", "resume"}:
                state = execute(path, prompt=getattr(args, "prompt", None), binary=args.codex,
                                resume=args.action == "resume", awake=not args.no_caffeinate)
                if state.phase != "awaiting_review":
                    raise ValueError(state.last_error or state.phase)
            print(json.dumps(asdict(State.load(path)), indent=2))
        return 0
    except (ValueError, TypeError, OSError, KeyError) as error:
        print(f"error: {error}")
        return 1
    except KeyboardInterrupt:
        return 130
