from wire import *
import sqlite3,shutil,hashlib
B=D/'mcp-baseline'
T=Path(__file__).parent/'baseline-fixture'
if not T.exists():
    for path in ('database','app/lucene','app/win/64/jre'):
        shutil.copytree(D/path,T/path)
def db(p):
    x=sqlite3.connect((T/'database'/p).as_uri()+'?mode=ro&immutable=1',uri=True)
    x.execute('pragma query_only=on')
    x.execute('pragma trusted_schema=off')
    assert x.execute('pragma quick_check').fetchone()==('ok',)
    return x
report={'maps':{},'tools':{}}
for f in (T/'database/book').rglob('*.db'):
    con=db(f);report['maps'][f.stem]=con.execute('select count(*) from page').fetchone()[0];con.close()
con=db('master.db')
report['catalog']=con.execute('select count(*),sum(major_ondisk>0) from book').fetchone()
con.close()
report['indexes']={x.name:[len(list(x.iterdir())),sum(f.stat().st_size for f in x.iterdir())] for x in (T/'database/store').iterdir() if x.is_dir()}
def snap():return {p.relative_to(T).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in (T/'database').rglob('*') if p.is_file()}
before=snap()
with Client(T) as c:
    tools=c.hello()
    report['discovery_seconds']=round(time.monotonic()-c.start,3)
    assert set(CASES)=={t['name'] for t in tools}
    for name,args in CASES.items():
        start=time.monotonic()
        r=c.call(name,args)
        x=r.get('result',{});y=x.get('structuredContent',{})
        report['tools'][name]={'error':bool('error' in r or x.get('isError') or 'error' in y),'seconds':round(time.monotonic()-start,4),'bytes':len(json.dumps(r,ensure_ascii=False).encode()),'fields':list(y)}
        if name=='get_page':print('page',str(y)[:370])
        if name=='health_check':report['path_disclosed']='shamela_home' in y
        if name in ('fetch','search'):report[name+'_link']='shamela.ws' in str(y)
    for name in ('get_citation','verify_source','get_page'):
        r=c.call(name,dict(book_id=103249,page_id=9999999))
        report[name+'_missing']={'is_error':r.get('result',{}).get('isError'),'PAGE_NOT_FOUND':'PAGE_NOT_FOUND' in str(r),'digest':'sha256' in str(r),'citation':'citation' in str(r)}
after=snap()
report['fixture_differences']=[k for k in set(before)|set(after) if before.get(k)!=after.get(k)]
(B/'baseline.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),'utf8')
print({k:v for k,v in report.items() if k!='tools'})
print({k:v['error'] for k,v in report['tools'].items()})

