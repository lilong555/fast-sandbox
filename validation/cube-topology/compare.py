"""Compare diagnostics for the same packages and the same Rust toolchain."""
import json
import sys
from collections import Counter
from pathlib import Path


def records(path, candidate):
    entries = Counter()
    matched = False
    for line in Path(path).read_text().splitlines():
        e = json.loads(line)
        if e['reason'] == 'compiler-artifact' and e['target']['name'] == 'arch':
            matched = True
        if e['reason'] != 'compiler-message':
            continue
        m = e['message']
        if m['level'] not in ('error', 'warning'):
            continue
        for s in m['spans']:
            if not s['is_primary']:
                continue
            file, pos = s['file_name'], s['line_start']
            if candidate and file.endswith('arch/src/x86_64/mod.rs'):
                assert not (1180 <= pos < 1186 or 1271 <= pos < 1297), m['rendered']
                pos -= (6 if pos > 1185 else 0) + (26 if pos > 1296 else 0)
            entry = (m['level'], e['target']['name'], file, pos, (m.get('code') or {}).get('code'), m['message'])
            if m['level'] == 'error':
                print('DIAGNOSTIC', 'candidate' if candidate else 'stock', *entry)
            entries[entry] += 1
    assert matched, 'arch was not checked'
    return Counter({key: 1 for key in entries})


a = records(sys.argv[1], False)
b = records(sys.argv[2], True)
print('CLIPPY_DELTA', sum(a.values()), sum(b.values()), 'new', sum((b - a).values()))
for entry in b - a:
    print('NEW_DIAGNOSTIC', *entry)
assert b == a
