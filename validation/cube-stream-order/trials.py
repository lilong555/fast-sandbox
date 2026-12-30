"""Same released image and test in each arm, counterbalanced across two hosts."""
import itertools
from pathlib import Path
path=Path('exercise.py')
s=path.read_text()
assert s.count('        with build(i) as tid:')==1
s=s.replace('safe[-3:])[:480]','safe[-3:])[:1024]')
s=s.replace('        with build(i) as tid:', '''        import itertools
        blocks=list(itertools.permutations(["stock", "dispatch", "observe"]))
        if os.environ["PATH_CASE"]=="drain":
            blocks=blocks[::-1]
        method=blocks[((i-1)//3)%len(blocks)][(i-1)%3]
        sp.run(["sudo","tee","/data/log/Cubelet/read-order.txt"],input=method.encode(),check=True,stdout=sp.DEVNULL)
        emit("mode",trial=i,order=method)
        with build(i) as tid:''')
compile(s,str(path),'exec')
path.write_text(s)
