from wire import *
import socket,http.client,secrets
def send(headers=(),body=b'{}',auth=True,path='/mcp',chunk=False):
    con=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
    try:
        con.putrequest('GET' if path=='/health' else 'POST',path,skip_host=True)
        if not any(k=='Host' for k,v in headers):con.putheader('Host','127.0.0.1:'+str(port))
        con.putheader('Content-Type','application/json')
        con.putheader('Accept','application/json, text/event-stream')
        if auth:con.putheader('Authorization','Bearer '+token)
        for k,v in headers:con.putheader(k,v)
        if chunk:con.putheader('Transfer-Encoding','chunked')
        else:con.putheader('Content-Length',str(len(body)))
        con.endheaders([body[:40000],body[40000:]] if chunk else body,encode_chunked=chunk)
        r=con.getresponse()
        assert not r.getheader('Access-Control-Allow-Origin')
        return r.status,r.read()
    finally:con.close()
if __name__=='__main__' and '--child' in sys.argv:
    from shamela_mcp.tools import LibraryServer
    from shamela_mcp.http_transport import serve
    serve(LibraryServer(D),int(sys.argv[2]),sys.stdin.readline().strip())
elif __name__=='__main__':
    with socket.socket() as s:
        s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    token=secrets.token_urlsafe(36)
    child=subprocess.Popen([sys.executable,'-B','-X','utf8',__file__,'--child',str(port)],stdin=-1,creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        child.stdin.write((token+'\n').encode());child.stdin.close()
        for _ in range(60):
            try:
                status,health=send(auth=False,path='/health',body=b'')
                assert status==200 and set(json.loads(health))=={'status','service'}
                break
            except OSError:time.sleep(.25)
        codes=[send(auth=False)[0],send([('Authorization','Bearer invalid')],auth=False)[0],
               send([('Origin','https://invalid.example')])[0],send([('Host','wrong')])[0],
               send([('Authorization','second')])[0],send(body=b'X'*65537)[0],send(body=b'X'*65537,chunk=True)[0]]
        print(codes,flush=True)
        assert codes==[401,401,403,403,400,413,413]
        status,data=send(body=json.dumps(dict(id=1,jsonrpc='2.0',method='initialize',params=dict(protocolVersion='2025-11-25',capabilities={},clientInfo=dict(name='test',version='1')))).encode())
        assert status==200 and 'result' in json.loads(data),[status,data[:200]]
        assert 429 in [send(auth=False)[0] for _ in range(45)]
        print('HTTP PASS')
    finally:child.terminate();child.wait()

