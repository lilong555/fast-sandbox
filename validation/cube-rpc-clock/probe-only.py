"""Inspect the template build in isolation from subsequent restoration."""
from pathlib import Path
p=Path("exercise.py")
s=p.read_text()
a=s.index('        with build(i) as tid:')
b=s.index('        assert not instances and not templates',a)
s=s[:a]+'''        with build(i) as tid:
            assert tid in templates
'''+s[b:]
s=s[:s.index('assert len({r[')]+'''emit("summary", templates=total, instances=0)
'''
compile(s,str(p),'exec')
p.write_text(s)
