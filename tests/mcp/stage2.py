from wire import *
import hashlib,statistics,win32file,win32con,win32api,win32process
results={};writes=[]
def monitor():
 h=win32file.CreateFile(str(D/'database'),1,7,None,3,win32con.FILE_FLAG_BACKUP_SEMANTICS,None)
 while True:
    for event in win32file.ReadDirectoryChangesW(h,65536,True,1|2|8|16,None,None):writes.append(event)
threading.Thread(target=monitor,daemon=True).start()
def snapshot():return {p.relative_to(D).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in (D/'database').rglob('*') if p.is_file()}
before=json.loads((D/'mcp-baseline/protected-before.json').read_text('utf8'))
db={k:v for k,v in before.items() if k.startswith('database/')}
assert snapshot()==db
def run(name,args,error=None):
    r=c.call(name,args)
    if error:
        assert r.get('error') or (r['result']['isError'] and error in r['result']['content'][0]['text']),(name,str(r)[:220])
        return
    z=r['result']
    assert not z['isError'],(name,z['content'][0]['text'])
    data=z['structuredContent']
    assert json.loads(z['content'][0]['text'])==data
    assert 'shamela.ws' not in str(data) and 'Shamela-Mutawwara-' not in str(data)
    return data.get('data',data)
with Client(cmd=[sys.executable,'-B','-X','utf8',str(Path(__file__).with_name('full_server.py'))]) as c:
    ts=c.hello()
    results['discovery_seconds']=time.monotonic()-c.start
    assert set(CASES)=={t['name'] for t in ts}
    for t in ts:
        assert t['annotations']['readOnlyHint'] and not t['annotations']['destructiveHint'] and not t['annotations']['openWorldHint'] and t['annotations']['idempotentHint']
        assert all(t[k]['additionalProperties']==False for k in ('inputSchema','outputSchema'))
    results['tools']={}
    for n,a in CASES.items():
        now=time.monotonic()
        z=run(n,a)
        results['tools'][n]=round(time.monotonic()-now,4)
        if n=='get_page':
            ref=z['citation']
            assert [ref[k] for k in ('part','printed_page','page_id','pdf_page','has_local_pdf')]==['1',1,49,49,False]
        if n=='library_stats':
            assert z['ready_books']==8 and z['ready_pages']==4659
            results['statistics']=z
        if n=='search':assert list(z)==['results']
        if n=='search_expanded':assert z['results'] and z['results'][0]['match_verified']
    for n in ['get_page','get_citation','verify_source','get_context_window']:run(n,dict(book_id=103249,page_id=9999999),'PAGE_NOT_FOUND')
    assert run('get_book_info',dict(book_id=108085))['readiness_status']=='CATALOG_ONLY'
    run('get_page',dict(book_id=500008,page_id=1),'POLICY_DENIED')
    assert run('get_book_info',dict(book_id=500007))['total_pages_on_disk']==2
    assert run('verify_source',dict(book_id=500007,page_id=1,recompute=True))['verification']=='recomputed_match'
    run('search_expanded',dict(query='الله',match_mode='bad'),'INVALID_ARGUMENT')
    run('get_page',dict(**PAGE,sql='DROP TABLE page'),'INVALID_ARGUMENT')
    run('get_page',dict(book_id='D:/a',page_id=1),'INVALID_ARGUMENT')
    run('unknown',{},'UNKNOWN_TOOL')
    args=dict(phrase='الله',book_ids=[103249],limit=100)
    x=run('search_exact',args)
    tok=x['coverage']['next_cursor'];assert tok
    for extra in [dict(phrase='الفقه'),dict(book_ids=[500007])]:run('search_exact',dict(args,cursor=tok,**extra),'CURSOR_MISMATCH')
    run('search_exact',dict(args,cursor=('a' if tok[0]!='a' else 'b')+tok[1:]),'CURSOR_INVALID')
    ids=[]
    while True:
        ids.extend(t['page_id'] for t in x['results'])
        tok=x['coverage']['next_cursor']
        if not tok:break
        x=run('search_exact',dict(args,cursor=tok))
    results['paged']=len(ids)
    assert len(ids)==len(set(ids))==x['coverage']['total_hits'] and x['coverage']['is_complete'] and len(ids)>=1000
    print('paged',len(ids),flush=True)
    for phrase in ['الصَّلَاة','الصلاة','123!','مسؤولية']:
        y=run('search_exact',dict(args,phrase=phrase,mode='strict_characters',limit=3))
        assert all(i['match_verified'] for i in y['results'])
    times=[]
    for _ in range(30):
        st=time.perf_counter();run('get_page',PAGE);times.append(time.perf_counter()-st)
    results['p95_seconds']=sorted(times)[28]
    results['peak_working_set']=win32process.GetProcessMemoryInfo(int(c.proc._handle))['PeakWorkingSetSize']
with Client() as c:
    meta={'io.modelcontextprotocol/protocolVersion':'2026-07-28','io.modelcontextprotocol/clientInfo':dict(name='test',version='1'),'io.modelcontextprotocol/clientCapabilities':{}}
    for m,params in [('server/discover',{}),('tools/list',{}),('tools/call',dict(name='health_check',arguments={}))]:
        r=c.request(m,dict(params,_meta=meta))
        assert 'result' in r,str(r)[:350]
        if m=='tools/call':
            assert r['result']['structuredContent']['available_books']==1
            for name,arguments in [('get_book_info',dict(book_id=500007)),('get_book_chunk',dict(book_id=103249))]:
                z=c.request('tools/call',dict(name=name,arguments=arguments,_meta=meta))
                assert 'POLICY_DENIED' in str(z)
    results['protocols']=['2025-11-25','2026-07-28']
assert snapshot()==db and not writes,writes
results['write_events']=writes
results['files']=len(db)
print(results)
(Path(__file__).parent/'stage2.json').write_text(json.dumps(results,indent=2),'utf8')

