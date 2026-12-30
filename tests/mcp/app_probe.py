from wire import *
root=Path(__file__).parent/'probe'
cli=sys.argv[1]
assert Path(os.environ['CODEX_HOME']).resolve()==root/'.codex'
def run():
 with Client(root,[cli,'app-server','--stdio']) as c:
    def ask(name,**params):
        x=c.request(name,params)
        if 'error' in x:raise ValueError(str(x['error'])[:350])
        return x['result']
    ask('initialize',clientInfo=dict(name='shamela_probe',version='1.0'),capabilities=dict(experimentalApi=True))
    c.request('initialized',notify=True)
    th=ask('thread/start',cwd=str(root),ephemeral=True,approvalPolicy='never',sandbox='read-only')['thread']['id']
    stat=ask('mcpServerStatus/list',threadId=th)['data']
    print([(s['name'],list(s.get('tools',{}))[:3]) for s in stat],flush=True)
    server=next(s['name'] for s in stat if 'synthetic_probe' in s.get('tools',{}))
    z=ask('mcpServer/tool/call',threadId=th,server=server,tool='synthetic_probe',arguments={})
    assert 'SYNTHETIC-34' in str(z),str(z)[:200]
    print('Synthetic roundtrip OK',flush=True)
    return dict(server=server,synthetic=True,local_ephemeral_thread=True)
report=[run(),run()]
(root.parent/'probe-result.json').write_text(json.dumps(report,indent=2),'utf8')

