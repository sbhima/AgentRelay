"""Read-only compatibility inventory; never adopts or resumes external sessions."""
import json
from pathlib import Path


def inventory(codex_home: Path):
    records = []
    for path in (codex_home / 'sessions').rglob('*.jsonl'):
        try:
            with path.open(encoding='utf-8') as stream:
                record = json.loads(stream.readline())
            if record.get('type') != 'session_meta':
                continue
            meta = record['payload']
            records.append(dict(session_id=meta.get('id'), source=meta.get('source'),
                                originator=meta.get('originator'), cli_version=meta.get('cli_version'),
                                ownership='unknown'))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return records
