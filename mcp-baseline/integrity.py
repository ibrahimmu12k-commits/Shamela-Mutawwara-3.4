import sys,hashlib,json,shutil
from pathlib import Path
D=Path(__file__).resolve().parents[1]
S=D.with_name('Shamela-Mutawwara-3.3')
B=D/'mcp-baseline'
def digest(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def save(k,x):
    (B/(k+'.json')).write_text(json.dumps(x,indent=1,ensure_ascii=False),'utf8')
def read(k):return json.loads((B/(k+'.json')).read_text('utf8'))
def scan(base):
    return {p.relative_to(base).as_posix():digest(p) for top in base.iterdir() if top.name not in ('mcp-baseline','tests') for p in ([top] if top.is_file() else top.rglob('*')) if p.is_file()}
if __name__=='__main__':
    stage=sys.argv[1]
    hashes=scan(D)
    if stage=='before':
        cmp={k:v for k,v in hashes.items() if digest(S/k)!=v}
        save('copy-differences',cmp)
        assert not cmp,cmp
        edits=['bootstrap.py','mcp_cred_store.py','ui_mcp_intelligence.py','shamela_mcp_server.py','start_shamela_tunnel.py','Setup-And-Launch.cmd','CHATGPT_MCP_GUIDE_AR.md','ARCHITECTURE_AND_LICENSES_AR.md','HANDOFF.md','README.md']
        backup={k:v for k,v in hashes.items() if Path(k).name in edits and (k.startswith(('ext_runtime/src/','app/win/64/112/lib/shamela_ext/')) or '/' not in k)}
        assert len(backup)==11,backup
        for k,v in backup.items():
            dst=B/'original'/k
            dst.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(D/k,dst)
            assert digest(dst)==v
        save('backup',backup)
        save('before',hashes)
        save('protected-before',{k:v for k,v in hashes.items() if k not in backup})
        print(len(hashes),len(backup),len(cmp))
    else:
        original=read('protected-before')
        changed=[k for k,v in original.items() if hashes.get(k)!=v]
        extra=[k for k in hashes if k not in original and k.startswith(('database/','app/lucene/','ext_runtime/python/','app/win/64/jre/','ext_runtime/ocr_core/'))]
        save('protected-'+stage,{k:hashes.get(k) for k in sorted(set(original)|set(extra))})
        print('checked',len(original),'differences',changed,extra)
        assert not changed and not extra

