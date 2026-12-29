"""Write records through public storage, discard local caches and compare independent readers."""
import json, tempfile, time, gc, hashlib
from pathlib import Path
from deerflow.agents.memory.backends.deermem.deermem.config import DeerMemConfig
from deerflow.agents.memory.backends.deermem.deermem.core.storage import FileMemoryStorage,create_empty_memory
chars={"control":"-","nel":"\u0085","line":"\u2028","paragraph":"\u2029"}
data=[]
with tempfile.TemporaryDirectory(prefix='deermem-') as temp:
    root=Path(temp)
    cfg=DeerMemConfig(storage_path=str(root))
    current=FileMemoryStorage(cfg)
    try:
        for n,(label,ch) in enumerate(chars.items()):
            for escaped in (True,False):
                agent=f"reader-{n}-{int(escaped)}"
                value={"description": "invoice"+ch+"second record","items":["a", 2]}
                text=json.dumps(value,ensure_ascii=escaped,indent=2)
                doc=create_empty_memory()
                fact_id="fact_01HZZZZZZZZZZZZZZZZZZZZZZZ"
                doc['facts']=[dict(id=fact_id,content=text,title="Structured note",category="constraint",topics=["orders"],confidence=0.95,createdAt="2026-07-17T00:00:00Z",source={"type":"manual","threadId":"t1"},revision=1)]
                assert current.save(doc,agent,user_id="alice")
                [file]=list((root/'users'/'alice'/'agents'/agent).rglob(fact_id+'.md'))
                before=hashlib.sha256(file.read_bytes()).hexdigest()
                assert text.encode() in file.read_bytes()
                records={}
                for action in ['same','fresh1','fresh2','reload']:
                    cold=action.startswith("fresh")
                    reader=FileMemoryStorage(cfg) if cold else current
                    try:
                        method=reader.reload if action=='reload' else reader.load
                        [entry]=method(agent,user_id="alice")['facts']
                        assert entry['scope']=={'userId':'alice','agentName':agent}
                        assert entry['id']==fact_id and entry['title']=='Structured note'
                        try:valid=json.loads(entry['content'])==value
                        except json.JSONDecodeError:valid=False
                        records[action]=[entry['content']==text,valid]
                        assert not reader.load(agent,user_id="bob")['facts']
                    finally:
                        if cold:reader.close()
                assert before==hashlib.sha256(file.read_bytes()).hexdigest()
                data.append(dict(separator=label,escaped=escaped,results=records,on_disk_original=True,other_user_empty=True))
    finally:current.close()
assert not root.exists()
print("STORAGE",json.dumps(dict(examples=data,clean=True),sort_keys=True),flush=True)
