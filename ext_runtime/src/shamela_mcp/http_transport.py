from collections import deque
import secrets,time,uvicorn
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse

class Loopback:
    def __init__(self,app,port,token):
        self.app=app;self.host=('127.0.0.1:'+str(port)).encode()
        self.auth=('Bearer '+token).encode('ascii')
        self.buckets=[deque(),deque()]
    async def __call__(self,scope,receive,send):
        if scope['type']!='http':
            return await self.app(scope,receive,send)
        def permitted(ok):
            q=self.buckets[int(ok)];now=time.monotonic()
            while q and now-q[0]>10:q.popleft()
            if len(q)>=(120 if ok else 40):return False
            q.append(now);return True
        async def deny(code):
            return await JSONResponse({'status':'rejected'},status_code=code if permitted(False) else 429)(scope,receive,send)
        h={}
        for k,v in scope['headers']:
            k=k.lower()
            if k in h and k in (b'host',b'origin',b'authorization',b'content-length',b'content-type',b'transfer-encoding',b'mcp-protocol-version',b'mcp-method',b'mcp-name'):
                return await deny(400)
            h[k]=v
        if h.get(b'host')!=self.host or (b'origin' in h and h[b'origin']!=b'http://'+self.host):
            return await deny(403)
        public=scope['path']=='/health' and scope['method']=='GET'
        if not public and not secrets.compare_digest(h.get(b'authorization',b''),self.auth):
            return await deny(401)
        length=h.get(b'content-length',b'0')
        if not length.isdigit() or len(length)>10 or int(length)>65536:return await deny(413)
        if not permitted(True):return await deny(429)
        if public:
            if int(length) or b'transfer-encoding' in h:return await deny(413)
            return await JSONResponse(dict(status='alive',service='shamela-original-mcp'))(scope,receive,send)
        if scope['path']!='/mcp':return await deny(404)
        # SDK's RequestBodyLimitMiddleware counts fragmented requests as well.
        return await self.app(scope,receive,send)

def serve(server,port,token,stream=False):
    if not token or len(token)<32:raise RuntimeError('CREDENTIAL_INVALID_FORMAT')
    addr='127.0.0.1:'+str(port)
    app=server.streamable_http_app(host='127.0.0.1',streamable_http_path='/mcp',stateless_http=True,
        json_response=not stream,max_request_body_size=65536,transport_security=TransportSecuritySettings(
        allowed_hosts=[addr],allowed_origins=['http://'+addr]))
    uvicorn.run(Loopback(app,port,token),host='127.0.0.1',port=port,proxy_headers=False,access_log=False,log_config=None,
        ws='none',limit_concurrency=16,timeout_keep_alive=5,server_header=False)

