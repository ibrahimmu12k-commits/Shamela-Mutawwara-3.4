"""Credential Manager only. Never overwrite on a failed read."""
import json,secrets,re
import pywintypes,win32cred as wc
from .security import Fault,check
from .config import installation,ROOT
def target(home,kind):
    check(kind in ('local','tunnel'))
    return 'ShamelaMutawwara:MCP:'+installation(home)+':'+kind
def failure(err,default):
    return Fault({1168:'CREDENTIAL_NOT_FOUND',5:'CREDENTIAL_ACCESS_DENIED',1312:'CREDENTIAL_SESSION_UNAVAILABLE'}.get(err.winerror,default))
def validate(kind,item):
    valid=isinstance(item,dict) and item.get('version')==1
    if valid and kind=='local':
        valid=set(item)=={'token','version'} and re.fullmatch('[a-zA-Z0-9_-]{40,100}',str(item['token']))
    elif valid:
        valid=set(item)=={'id','key','version'} and re.fullmatch(r'tunnel_([a-z0-9]{4}_)?[a-z0-9]{32}',str(item['id'])) and isinstance(item['key'],str) and re.fullmatch('[!-~]{16,2200}',item['key'])
    check(valid,'CREDENTIAL_INVALID_FORMAT')
    return item
def read(home,kind):
    try:r=wc.CredRead(target(home,kind),wc.CRED_TYPE_GENERIC,0)
    except pywintypes.error as exc:raise failure(exc,'CREDENTIAL_READ_FAILED') from None
    try:return validate(kind,json.loads(r['CredentialBlob'] if isinstance(r['CredentialBlob'],str) else bytes(r['CredentialBlob']).decode('utf-16-le')))
    except (ValueError,TypeError,KeyError):raise Fault('CREDENTIAL_INVALID_FORMAT') from None
def write(home,kind,**data):
    payload=validate(kind,dict(version=1,**data))
    blob=json.dumps(payload,separators=(',',':'))
    check(len(blob.encode('utf-16-le'))<=2560,'CREDENTIAL_INVALID_FORMAT')
    try:wc.CredWrite(dict(Type=wc.CRED_TYPE_GENERIC,TargetName=target(home,kind),CredentialBlob=blob,UserName='Shamela 3.4',Persist=wc.CRED_PERSIST_LOCAL_MACHINE),0)
    except pywintypes.error as exc:raise failure(exc,'CREDENTIAL_WRITE_FAILED') from None
    check(read(home,kind)==payload,'CREDENTIAL_WRITE_FAILED')
def forget(home,kind):
    try:wc.CredDelete(target(home,kind),wc.CRED_TYPE_GENERIC,0)
    except pywintypes.error as exc:raise failure(exc,'CREDENTIAL_DELETE_FAILED') from None
    try:read(home,kind)
    except Fault as err:
        if str(err)=='CREDENTIAL_NOT_FOUND':return
        raise
    raise Fault('CREDENTIAL_DELETE_FAILED')
def local_token(home=ROOT,rotate=False):
    try:
        old=read(home,'local')
        if not rotate:return old['token']
    except Fault as err:
        if str(err)!='CREDENTIAL_NOT_FOUND':raise
    token=secrets.token_urlsafe(36)
    write(home,'local',token=token)
    return token

