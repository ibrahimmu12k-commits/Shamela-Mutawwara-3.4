from wire import *
with Client(cmd=[sys.executable,'-B','-X','utf8',str(Path(__file__).with_name('full_server.py'))]) as c:
    ts=c.hello()
    print('tools',len(ts),time.monotonic()-c.start,flush=True)
    for n,a in CASES.items():
        r=c.call(n,a);z=r.get('result',{})
        print(n,str(r)[:240] if z.get('isError',True) else str(z.get('structuredContent'))[:225] if n in ('health_check','library_stats') else 'ok',flush=True)

