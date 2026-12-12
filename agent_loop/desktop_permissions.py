"""Compile a conservative subset of recorded desktop profiles into explicit CLI settings."""
import json
from pathlib import Path

PROFILE = 'agentrelay_desktop_snapshot'
TESTED_VERSION = '0.173.0-alpha.4.1'


def filesystem_map(context):
    profile = context.get('permission_profile', {})
    if set(profile) != {'type', 'file_system', 'network'} or profile['type'] != 'managed' or profile['network'] != 'restricted':
        raise ValueError('Desktop adoption requires a managed, network-restricted permission profile')
    fs = profile['file_system']
    if not isinstance(fs, dict) or set(fs) != {'type', 'entries'} or fs['type'] != 'restricted':
        raise ValueError('Unsupported desktop filesystem policy')
    result = {}
    for entry in fs['entries']:
        if set(entry) - {'path', 'access', 'missing_path_behavior'} or entry.get('access') not in {'read', 'write'}:
            raise ValueError('Unsupported desktop permission entry')
        if entry.get('missing_path_behavior') not in (None, 'skip'):
            raise ValueError('Unsupported missing-path policy')
        if entry.get('missing_path_behavior') == 'skip' and entry['access'] != 'read':
            raise ValueError('Only read protection entries may skip missing paths')
        path = entry['path']
        if path.get('type') == 'special' and set(path) == {'type', 'value'}:
            value = path['value']
            if set(value) != {'kind'} or value['kind'] not in {'root', 'tmpdir', 'slash_tmp'}:
                raise ValueError('Unsupported special desktop path')
            key = ':' + value['kind']
        elif path.get('type') == 'path' and set(path) == {'type', 'path'}:
            key = path['path']
            if not isinstance(key, str) or not Path(key).is_absolute() or any(c in key for c in '*?[]{}'):
                raise ValueError('Desktop paths must be absolute literal paths')
        else:
            raise ValueError('Unsupported desktop path entry')
        if key in result and result[key] != entry['access']:
            raise ValueError('Conflicting desktop permission entries')
        result[key] = entry['access']
    if result.get(':root') != 'read':
        raise ValueError('Only explicit read-root desktop profiles have been validated')
    return result


def overrides(context):
    entries = filesystem_map(context)
    policy = context.get('approval_policy')
    reviewer = context.get('approvals_reviewer')
    if policy not in {'never', 'on-request'} or reviewer not in {'user', 'auto_review'}:
        raise ValueError('Unsupported desktop approval policy or reviewer')
    filesystem = '{' + ', '.join(json.dumps(k) + '=' + json.dumps(v) for k, v in sorted(entries.items())) + '}'
    return [
        '--ask-for-approval', 'never',
        '-c', f'default_permissions={json.dumps(PROFILE)}',
        '-c', f'permissions.{PROFILE}={{filesystem={filesystem}, network={{enabled=false}}}}',
        '-c', f'approvals_reviewer={json.dumps(reviewer)}',
        '--strict-config',
    ]


def compare_permissions(expected, actual):
    """Require identical path/access rules; skip-missing -> unconditional read is stricter."""
    return (filesystem_map(expected) == filesystem_map(actual)
            and actual.get('approval_policy') == 'never'
            and expected.get('approvals_reviewer') == actual.get('approvals_reviewer')
            and expected.get('cwd') == actual.get('cwd'))
