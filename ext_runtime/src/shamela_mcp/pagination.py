import secrets,json,hashlib,hmac,base64,time
from .security import check,Fault
KEY=secrets.token_bytes(32)
def encode(obj):
    return json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
def digest(obj):return hashlib.sha256(encode(obj)).hexdigest()
class Cursor:
    def __init__(self,tool,args,scope,policy,generation):
        self.base=dict(cursor_version=1,tool_name=tool,query_digest=digest({k:v for k,v in args.items() if k not in ('cursor','limit')}),
                       scope_digest=digest(scope),policy_version=policy.revision,index_generation=generation)
        self.doc=-1;self.score=0.;self.hits=0
        if token:=args.get('cursor'):
            try:
                raw=base64.b64decode(token,altchars=b'-_',validate=True)
                check(base64.urlsafe_b64encode(raw).decode()==token and hmac.compare_digest(raw[-32:],hmac.digest(KEY,raw[:-32],'sha256')),'CURSOR_INVALID')
                data=json.loads(raw[:-32])
            except Exception:raise Fault('CURSOR_INVALID') from None
            check(data['expiry']>time.time(),'CURSOR_EXPIRED')
            check(data['index_generation']==generation,'INDEX_CHANGED')
            check(all(data.get(k)==v for k,v in self.base.items()),'CURSOR_MISMATCH')
            self.doc=data['last_document'];self.score=data['last_score'];self.hits=data['verified_hits']
    def token(self,doc,score=0.,hits=0):
        msg=encode(dict(**self.base,last_document=doc,last_score=score,verified_hits=hits,expiry=int(time.time()+900)))
        return base64.urlsafe_b64encode(msg+hmac.digest(KEY,msg,'sha256')).decode()

