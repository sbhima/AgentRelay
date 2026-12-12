"""Checkpointed worker / independent reviewer loop with per-role quota recovery."""
from dataclasses import asdict, dataclass, field
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from . import checkpoint as checkpoints
from .goal import Goal
from .recovery import execute
from .review import SCHEMA, parse_decision, prompt_for_review
from .state import State
from .storage import save_json
from .verifier import verify
from .operations import audit, notify_terminal
from .guardrails import check_paths, validate_patterns
from .reconcile import ActiveInvocationError
from .handoff import write_handoff


@dataclass
class LoopState:
    source: str
    workspace: str
    branch: str
    goal_file: str
    goal_sha256: str
    last_checkpoint: str
    max_wall_seconds: int = 604800
    turn_timeout: int = 1800
    started_at: str | None = None
    failure_streak: int = 0
    failure_fingerprint: str | None = None
    protected_paths: list = field(default_factory=list)
    notifications: bool = True
    handoffs: bool = True
    schema_version: int = 1
    phase: str = 'worker'
    cycle: int = 1
    max_cycles: int = 30
    verifier_timeout: int = 300
    worker_turn: int = 0
    review_turn: int = 0
    review_invalid_count: int = 0
    next_prompt: str = ''
    diff_base: str = ''
    decision: dict | None = None
    history: list = field(default_factory=list)
    last_error: str | None = None

    def save(self, path):
        save_json(path, asdict(self))

    @classmethod
    def load(cls, path):
        state = cls(**json.loads(path.read_text(encoding='utf-8')))
        if state.schema_version != 1 or state.phase not in {
            'worker', 'checkpointing', 'verifying', 'reviewing', 'deciding',
            'done', 'escalated', 'capped', 'failed',
        }:
            raise ValueError('Invalid loop state schema or phase')
        if any(type(n) is not int or n < 1 for n in (state.cycle, state.max_cycles, state.verifier_timeout, state.max_wall_seconds, state.turn_timeout)):
            raise ValueError('Loop counts and timeout must be positive integers')
        validate_patterns(state.protected_paths)
        return state


def initialize(run_dir: Path, goal_file: Path, source: Path, *, max_cycles=30,
               verifier_timeout=300, timezone_name=None, reset_buffer=90, max_limit_retries=5,
               max_wall_seconds=604800, turn_timeout=1800, protected_paths=(), notifications=True, handoffs=True):
    source = source.resolve()
    run_dir = run_dir.resolve()
    if run_dir.is_relative_to(source) or source.is_relative_to(run_dir):
        raise ValueError('Loop run directory and source repository must be separate directory trees')
    if (run_dir / 'loop.json').exists() or (run_dir / 'state.json').exists():
        raise ValueError('Run already exists; choose a new --run-dir')
    validate_patterns(protected_paths)
    if min(max_cycles, verifier_timeout, max_wall_seconds, turn_timeout) < 1:
        raise ValueError('Cycle cap and verifier timeout must be positive')
    goal = Goal.read(goal_file)
    worktree = run_dir / 'worktree'
    worker = State(str(run_dir / 'GOAL.md'), str(worktree), sandbox='workspace-write',
                   timezone_name=timezone_name, reset_buffer_seconds=reset_buffer,
                   max_limit_retries=max_limit_retries, turn_timeout=turn_timeout)
    worker.validate()
    run_dir.mkdir(parents=True, exist_ok=True)
    branch = 'agent-loop/' + uuid4().hex[:12]
    head = checkpoints.prepare(source, worktree, branch)
    (run_dir / 'GOAL.md').write_text(goal.text, encoding='utf-8')
    save_json(run_dir / 'review-schema.json', SCHEMA)
    state = LoopState(str(source), str(worktree), branch, str(run_dir / 'GOAL.md'),
                      hashlib.sha256(goal.text.encode()).hexdigest(), head,
                      max_cycles=max_cycles, verifier_timeout=verifier_timeout, max_wall_seconds=max_wall_seconds,
                      turn_timeout=turn_timeout, protected_paths=list(protected_paths), notifications=notifications, handoffs=handoffs,
                      next_prompt=goal.text + '\nWork in small steps. Do not commit, switch branches, push, or change Git configuration. The orchestrator owns checkpoints.')
    worker.save(run_dir / 'worker/state.json')
    state.save(run_dir / 'loop.json')
    return state


def last_output(path):
    state = State.load(path)
    return (path.parent / f'turn-{state.turn:04d}' / 'final.txt').read_text(encoding='utf-8')


def advance_child(path, *, prompt, consumed_turn, binary, awake, executor):
    child = State.load(path)
    if child.phase == 'awaiting_review' and child.turn > consumed_turn:
        return child  # Completed before the parent recorded the phase transition.
    if child.phase not in {'ready', 'awaiting_review', 'waiting_for_limit', 'running'}:
        return child
    return executor(path, prompt=prompt, binary=binary, awake=awake,
                    resume=child.phase in {'waiting_for_limit', 'running'})


def run_loop(run_dir: Path, *, binary='codex', awake=True, executor=execute):
    """Caller holds run_dir/.lock. Child sessions are private to this loop."""
    path = run_dir / 'loop.json'
    state = LoopState.load(path)
    if state.started_at is None:
        state.started_at = datetime.now(timezone.utc).isoformat()
        state.save(path)
    wall_deadline = datetime.fromisoformat(state.started_at) + timedelta(seconds=state.max_wall_seconds)
    if state.phase in {'done', 'escalated', 'capped', 'failed'}:
        notify_terminal(run_dir, state)
        return state
    workspace = Path(state.workspace)
    goal = Goal.read(Path(state.goal_file))
    if hashlib.sha256(goal.text.encode()).hexdigest() != state.goal_sha256:
        state.phase = 'failed'
        state.last_error = 'Saved goal changed; refusing to change completion criteria during a run'
        state.save(path)
        notify_terminal(run_dir, state)
        raise ValueError(state.last_error)
    worker_path = run_dir / 'worker/state.json'
    worker_config = State.load(worker_path)
    worker_config.wall_deadline = wall_deadline.isoformat()
    worker_config.turn_timeout = state.turn_timeout
    worker_config.save(worker_path)
    def ensure_time():
        if datetime.now(timezone.utc) >= wall_deadline:
            raise TimeoutError('Wall-clock deadline reached')

    try:
        while True:
            if datetime.now(timezone.utc) >= wall_deadline:
                state.phase = 'capped'
                state.last_error = 'Wall-clock deadline reached'
                state.save(path)
                return state
            audit(run_dir, 'phase', phase=state.phase, cycle=state.cycle)
            cycle_dir = run_dir / f'cycle-{state.cycle:04d}'
            reviewer_path = cycle_dir / 'reviewer/state.json'
            if state.phase == 'worker':
                ensure_time()
                checkpoints.assert_head(workspace, state.branch, state.last_checkpoint)
                child = advance_child(worker_path, prompt=state.next_prompt,
                                      consumed_turn=state.worker_turn, binary=binary,
                                      awake=awake, executor=executor)
                if child.phase != 'awaiting_review':
                    state.phase = 'capped' if datetime.now(timezone.utc) >= wall_deadline else 'escalated'
                    state.last_error = f'Worker stopped in {child.phase}: {child.last_error}'
                else:
                    state.worker_turn = child.turn
                    state.phase = 'checkpointing'
                state.save(path)
            if state.phase == 'checkpointing':
                ensure_time()
                try:
                    check_paths(workspace, state.protected_paths)
                except ValueError as error:
                    state.phase = 'escalated'
                    state.last_error = str(error)
                    state.save(path)
                    return state
                state.diff_base = state.last_checkpoint
                reason = state.history[-1]['reason'] if state.history else 'Initial goal work'
                state.last_checkpoint = checkpoints.checkpoint(workspace, state.branch, state.last_checkpoint,
                                                               state.cycle, reason, cycle_dir / 'checkpoint-intent.json')
                if state.handoffs:
                    worker = State.load(worker_path)
                    handoff = write_handoff(run_dir, state, worker, last_output(worker_path),
                                            Path(os.environ.get('CODEX_HOME', Path.home()/'.codex')))
                    if handoff:
                        worker.handoff_file = str(handoff)
                        worker.save(worker_path)
                        audit(run_dir, 'handoff', cycle=state.cycle, checkpoint=state.last_checkpoint)
                state.phase = 'verifying'
                state.save(path)
            if state.phase == 'verifying':
                ensure_time()
                checkpoints.assert_head(workspace, state.branch, state.last_checkpoint)
                checkpoints.require_clean(workspace)
                report_path = cycle_dir / 'verification/result.json'
                intent_path = cycle_dir / 'verification/intent.json'
                expected = dict(checkpoint=state.last_checkpoint, goal=state.goal_sha256)
                if intent_path.exists():
                    if json.loads(intent_path.read_text()) != expected or not report_path.exists():
                        raise ValueError('Interrupted verification has no matching receipt; inspect before replay')
                else:
                    save_json(intent_path, expected)
                    remaining = max(0.01, (wall_deadline - datetime.now(timezone.utc)).total_seconds())
                    verify(goal.verifier_commands, workspace, cycle_dir / 'verification',
                           min(state.verifier_timeout, remaining), deadline=wall_deadline)
                verification = json.loads(report_path.read_text())
                failure = [dict(command=c['command'], returncode=c['returncode'], timed_out=c['timed_out'],
                                output=c['output_tail']) for c in verification['checks'] if c['returncode'] != 0 or c['timed_out']]
                fingerprint = hashlib.sha256(json.dumps(failure, sort_keys=True).encode()).hexdigest() if failure else None
                # Phase is persisted with the streak, so completed verification is counted once.
                state.failure_streak = state.failure_streak + 1 if fingerprint and fingerprint == state.failure_fingerprint else int(bool(fingerprint))
                state.failure_fingerprint = fingerprint
                if state.failure_streak >= 3:
                    state.phase = 'escalated'
                    state.last_error = 'Same verification failure on three consecutive cycles'
                    state.save(path)
                    return state
                checkpoints.assert_head(workspace, state.branch, state.last_checkpoint)
                checkpoints.require_clean(workspace)
                state.phase = 'reviewing'
                state.save(path)
            if state.phase == 'reviewing':
                ensure_time()
                checkpoints.assert_head(workspace, state.branch, state.last_checkpoint)
                checkpoints.require_clean(workspace)
                if not reviewer_path.exists():
                    worker = State.load(worker_path)
                    State(state.goal_file, state.workspace, sandbox='read-only',
                          output_schema=str(run_dir / 'review-schema.json'),
                          timezone_name=worker.timezone_name,
                          reset_buffer_seconds=worker.reset_buffer_seconds,
                          max_limit_retries=worker.max_limit_retries, turn_timeout=state.turn_timeout,
                          wall_deadline=wall_deadline.isoformat()).save(reviewer_path)
                verification = json.loads((cycle_dir / 'verification/result.json').read_text())
                prompt = prompt_for_review(goal=goal.text, worker_output=last_output(worker_path),
                                           diff=checkpoints.diff(workspace, state.diff_base, state.last_checkpoint),
                                           verification=verification, history=state.history)
                if state.review_invalid_count:
                    prompt = 'Your previous response was invalid. Return only the required JSON object.\n' + prompt
                child = advance_child(reviewer_path, prompt=prompt, consumed_turn=state.review_turn,
                                      binary=binary, awake=awake, executor=executor)
                if child.phase != 'awaiting_review':
                    state.phase = 'capped' if datetime.now(timezone.utc) >= wall_deadline else 'escalated'
                    state.last_error = f'Reviewer stopped in {child.phase}: {child.last_error}'
                    state.save(path)
                    return state
                checkpoints.assert_head(workspace, state.branch, state.last_checkpoint)
                checkpoints.require_clean(workspace)
                state.review_turn = child.turn
                try:
                    state.decision = parse_decision(last_output(reviewer_path))
                except ValueError as error:
                    state.review_invalid_count += 1
                    state.last_error = str(error)
                    if state.review_invalid_count >= 2:
                        state.phase = 'escalated'
                    state.save(path)
                    if state.phase == 'escalated':
                        return state
                    continue
                state.last_error = None
                state.phase = 'deciding'
                state.save(path)
            if state.phase == 'deciding':
                ensure_time()
                # A resumed decision must still describe the exact verified checkpoint.
                checkpoints.assert_head(workspace, state.branch, state.last_checkpoint)
                checkpoints.require_clean(workspace)
                if datetime.now(timezone.utc) >= wall_deadline:
                    state.phase = 'capped'
                    state.last_error = 'Wall-clock deadline reached'
                    state.save(path)
                    return state
                decision = state.decision
                verification = json.loads((cycle_dir / 'verification/result.json').read_text())
                state.history.append(dict(cycle=state.cycle, checkpoint=state.last_checkpoint,
                                          verifier_passed=verification['passed'], **decision))
                if decision['status'] == 'escalate' or decision['risk'] == 'high':
                    state.phase = 'escalated'
                    state.last_error = decision['reason']
                elif decision['status'] == 'done' and verification['passed']:
                    state.phase = 'done'
                elif state.cycle >= state.max_cycles:
                    state.phase = 'capped'
                    state.last_error = 'Cycle cap reached before verified completion'
                else:
                    state.next_prompt = decision['next_prompt'] if decision['status'] == 'continue' else (
                        'The independent verifier failed. Fix the failures before claiming completion.\n' +
                        json.dumps(verification, indent=2))
                    state.cycle += 1
                    state.review_turn = 0
                    state.review_invalid_count = 0
                    state.decision = None
                    state.phase = 'worker'
                state.save(path)
            if state.phase in {'done', 'escalated', 'capped', 'failed'}:
                return state
    except TimeoutError as error:
        state.phase = 'capped'
        state.last_error = str(error)
        state.save(path)
        return state
    except ActiveInvocationError:
        raise
    except KeyboardInterrupt:
        # Child recovery preserves waiting state and marks interrupted execution failed.
        raise
    except Exception as error:
        state.phase = 'failed'
        state.last_error = str(error)
        state.save(path)
        raise
    finally:
        notify_terminal(run_dir, state)

