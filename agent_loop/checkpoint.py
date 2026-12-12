"""Isolated Git workspace and local-only checkpoint operations."""
from pathlib import Path
import subprocess
import json
from .storage import save_json


def git(workspace, *args):
    result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false',
                             '-C', str(workspace), *args], capture_output=True, text=True)
    if result.returncode:
        raise ValueError(f'git {args[0]} failed: {result.stderr.strip()}')
    return result.stdout.strip()


def require_clean(workspace):
    if git(workspace, 'status', '--porcelain', '--untracked-files=all'):
        raise ValueError('Workspace has uncommitted changes; refusing to verify a different checkpoint')


def prepare(source: Path, destination: Path, branch: str):
    source = source.resolve()
    if Path(git(source, 'rev-parse', '--show-toplevel')).resolve() != source:
        raise ValueError('Workspace must be the Git repository root')
    require_clean(source)
    head = git(source, 'rev-parse', '--verify', 'HEAD')
    # Fail before creating a worktree if local checkpoint commits cannot be authored.
    git(source, 'var', 'GIT_AUTHOR_IDENT')
    git(source, 'var', 'GIT_COMMITTER_IDENT')
    git(source, 'worktree', 'add', '-b', branch, str(destination), head)
    return head


def assert_head(workspace: Path, branch: str, expected: str):
    if git(workspace, 'symbolic-ref', '--short', 'HEAD') != branch:
        raise ValueError('Worker changed the checkpoint branch')
    if git(workspace, 'rev-parse', 'HEAD') != expected:
        raise ValueError('Git HEAD changed unexpectedly; inspect before recovery')


def checkpoint(workspace: Path, branch: str, expected: str, cycle: int, reason: str,
               journal: Path | None = None):
    if journal is not None and journal.exists():
        intent = json.loads(journal.read_text())
        head = git(workspace, 'rev-parse', 'HEAD')
        if head != expected:
            require_clean(workspace)
            assert_head(workspace, branch, head)
            if (intent['parent'] != expected or git(workspace, 'show', '-s', '--format=%P', head) != expected
                    or git(workspace, 'show', '-s', '--format=%T', head) != intent['tree']
                    or git(workspace, 'show', '-s', '--format=%B', head) != intent['message']):
                raise ValueError('Checkpoint recovery does not match saved commit intent')
            return head
    assert_head(workspace, branch, expected)
    if git(workspace, 'status', '--porcelain', '--untracked-files=all'):
        git(workspace, 'add', '--all', '--', '.')
        message = f'Agent loop cycle {cycle}\n\n{reason[:2000]}'
        tree = git(workspace, 'write-tree')
        if journal is not None:
            if journal.exists():
                intent = json.loads(journal.read_text())
                if intent != dict(parent=expected, tree=tree, message=message):
                    raise ValueError('Checkpoint inputs changed after interruption')
            else:
                save_json(journal, dict(parent=expected, tree=tree, message=message))
        git(workspace, 'commit', '-m', message)
    return git(workspace, 'rev-parse', 'HEAD')


def diff(workspace, before, after):
    return git(workspace, 'diff', '--no-ext-diff', '--no-textconv', '--binary', before, after, '--', '.')
