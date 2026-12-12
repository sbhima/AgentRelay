"""Explicit path vetoes before checkpointing, verification, or review."""
import fnmatch
from .checkpoint import git


def validate_patterns(patterns):
    for pattern in patterns:
        if not isinstance(pattern, str) or not pattern or pattern.startswith('/') or '..' in pattern.split('/'):
            raise ValueError('Protected paths must be nonempty repository-relative globs')


def check_paths(workspace, patterns):
    # NUL framing preserves whitespace/newlines in repository filenames.
    changed = git(workspace, 'diff', '--name-only', '--no-renames', '-z', 'HEAD', '--').split('\0')
    changed += git(workspace, 'ls-files', '--others', '--exclude-standard', '-z').split('\0')
    violations = [name for name in changed if name and any(fnmatch.fnmatchcase(name, p) for p in patterns)]
    if violations:
        raise ValueError('Protected paths changed; human review required: ' + repr(sorted(set(violations))))
