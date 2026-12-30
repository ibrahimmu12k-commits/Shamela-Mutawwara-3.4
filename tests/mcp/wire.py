"""Integration harness. Store only metrics, never raw request/response text."""
import subprocess,sys,time,json,threading,queue,os
from pathlib import Path
D=Path(__file__).resolve().parents[2]
SRC=D/'ext_runtime/src'
PAGE=dict(book_id=103249,page_id=49)
CASES=dict(health_check={},library_stats={},list_categories={},list_authors={},list_books={},get_book_info=dict(book_id=103249),get_book_toc=dict(book_id=103249,limit=3),search_exact={'phrase':'الصلاة','book_ids':[103249]},search_expanded={'query':'الصلاة','book_ids':[103249]},search={'query':'الصلاة'},fetch={'id':'103249-49'},get_page=PAGE,get_context_window=PAGE,get_book_chunk=dict(book_id=103249,start_page_id=49,chunk_pages=2),get_citation=PAGE,verify_source=PAGE,search_semantic=dict(book_id=103249,query='بر الوالدين',limit=5))
class Client:
 def __init__(self,home=D,cmd=None,env=None):
    self.start=time.monotonic()
    self.proc=subprocess.Popen(cmd or [sys.executable,'-B','-X','utf8',str(SRC/'shamela_mcp_server.py'),'--shamela-home',str(home)],cwd=home,stdin=-1,stdout=-1,stderr=-1,env=env,creationflags=subprocess.CREATE_NO_WINDOW)
    self.err=[];self.q=queue.Queue();self.i=0
    def drain():
        for line in self.proc.stdout:self.q.put(line)
        self.q.put(None)
    def errors():
        for line in self.proc.stderr:self.err.append(line.decode('utf8','replace').strip()[:240])
    for fn in (drain,errors):threading.Thread(target=fn,daemon=True).start()
 def request(self,method,params=None,notify=False):
    self.i+=1
    msg=dict(jsonrpc='2.0',method=method,params=params or {})
    if not notify:msg.update(id=self.i)
    self.proc.stdin.write((json.dumps(msg,ensure_ascii=False)+'\n').encode());self.proc.stdin.flush()
    if notify:return
    while True:
        data=self.q.get(timeout=60)
        if not data:raise RuntimeError(self.err[-5:])
        res=json.loads(data)
        if res.get('id')==self.i:return res
 def hello(self):
    result=self.request('initialize',dict(protocolVersion='2025-11-25',capabilities={},clientInfo=dict(name='ShamelaDiagnostics',version='1.0')))
    assert result['result']['protocolVersion']=='2025-11-25',result
    self.request('notifications/initialized',notify=True)
    return self.request('tools/list')['result']['tools']
 def call(self,name,args):return self.request('tools/call',dict(name=name,arguments=args))
 def __enter__(self):return self
 def __exit__(self,*exc):
    self.proc.stdin.close()
    try:self.proc.wait(12)
    except subprocess.TimeoutExpired:self.proc.kill();self.proc.wait();raise
    if not exc[0]:assert self.proc.returncode==0,self.err[-3:]

