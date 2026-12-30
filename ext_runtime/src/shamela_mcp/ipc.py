"""Private line-delimited MCP pipe. No control actions are accepted on this pipe."""
import ctypes,os,sys,threading,secrets,json,hashlib,time
from pathlib import Path
import win32api as api,win32file as file,win32pipe as pipe,win32security as sec,pywintypes
from .config import ROOT,installation,folder
from .process_manager import session,kernel,mutex
from .security import check,Fault
from .pagination import encode
from . import diagnostics,schemas
BRIDGE=ROOT/'ext_runtime/bin/shamela-mcp-bridge.exe'
def hash_file(f):
    with f.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()
def expected():
    return (ROOT/'integrations/chatgpt/bridge-src/bridge.sha256').read_text('ascii').strip()
def logon():
    token=sec.OpenProcessToken(api.GetCurrentProcess(),8)
    return next(sec.ConvertSidToStringSid(sid) for sid,attr in sec.GetTokenInformation(token,sec.TokenGroups) if attr&0xc0000000==0xc0000000)
def acl():
    a=sec.SECURITY_ATTRIBUTES()
    a.SECURITY_DESCRIPTOR=sec.ConvertStringSecurityDescriptorToSecurityDescriptor('D:P(A;;GA;;;'+logon()+')',1)
    a.bInheritHandle=False
    return a
def process_path(pid):
    proc=api.OpenProcess(0x1000,False,pid)
    buf=ctypes.create_unicode_buffer(32768);size=ctypes.c_ulong(len(buf))
    try:
        check(kernel.QueryFullProcessImageNameW(ctypes.c_void_p(int(proc)),0,buf,ctypes.byref(size)),'POLICY_DENIED')
        return Path(buf.value)
    finally:proc.Close()
def client(h):
    pid=pipe.GetNamedPipeClientProcessId(h)
    check(session(pid)==session(),'POLICY_DENIED')
    exe=process_path(pid)
    check(exe.name.lower()==BRIDGE.name and hash_file(exe)==expected(),'BRIDGE_BINARY_INVALID')
    return pid
def transfer(h,payload=None):
    import win32event
    op=pywintypes.OVERLAPPED()
    op.hEvent=win32event.CreateEvent(None,True,False,None)
    if payload is None:
        buf=file.AllocateReadBuffer(8192)
        file.ReadFile(h,buf,op)
    else:file.WriteFile(h,payload,op)
    n=file.GetOverlappedResult(h,op,True)
    if payload is None:return bytes(buf[:n])
    check(n==len(payload),'BROKEN_PIPE')

def lines(h):
    buf=b''
    while True:
        data=transfer(h)
        if not data:break
        buf+=data
        while b'\n' in buf:
            msg,buf=buf.split(b'\n',1)
            check(len(msg)<=65536,'MESSAGE_TOO_LARGE')
            yield msg
        check(len(buf)<=65536,'MESSAGE_TOO_LARGE')

class Endpoint:
    def __init__(self,jobs,notify,authorize):
        self.jobs=jobs;self.notify=notify;self.authorize=authorize
        self.alive=True;self.pipes=set();self.children=set()
        self.name=r'\\.\pipe\ShamelaMCP-'+installation()+'-'+str(session())
        self.info=folder()/('server-'+str(session())+'.bin')
        self.instance=mutex('Server.'+installation())
        check(hash_file(BRIDGE)==expected(),'BRIDGE_BINARY_INVALID')
        h=self.create(True)
        self.info.write_bytes((str(os.getpid())+'|'+sys.executable).encode('utf-16-le'))
        threading.Thread(target=self.listen,args=(h,),daemon=True).start()
    def create(self,first=False):
        h=pipe.CreateNamedPipe(self.name,3|0x40000000|(0x80000 if first else 0),8,5,65536,65536,1000,acl())
        self.pipes.add(h)
        return h
    def listen(self,h):
        while self.alive:
            try:
                try:
                    import win32event
                    ov=pywintypes.OVERLAPPED()
                    ov.hEvent=win32event.CreateEvent(None,True,False,None)
                    code=pipe.ConnectNamedPipe(h,ov)
                    if code==997:file.GetOverlappedResult(h,ov,True)
                except pywintypes.error as ex:
                    if ex.winerror!=535:raise
                if not self.alive:return
                new=self.create()
                threading.Thread(target=self.relay,args=(h,),daemon=True).start()
                h=new
            except Exception:
                if self.alive:
                    self.drop(h)
                    try:h=self.create()
                    except Exception:self.notify('ERROR',None);return
    def drop(self,h):
        if h not in self.pipes:return
        self.pipes.discard(h)
        try:file.CancelIoEx(h,None)
        except Exception:pass
        try:pipe.DisconnectNamedPipe(h)
        except Exception:pass
        try:h.Close()
        except Exception:pass
    def relay(self,h):
        p=None;channel=None
        try:
            pid=client(h)
            channel=self.authorize(pid)
            check(channel in ('local','tunnel') and len(self.children)<2,'POLICY_DENIED')
            p=self.jobs.server(channel)
            self.children.add(p)
            self.notify('CONNECTING',p)
            pending={};slots=threading.BoundedSemaphore(4)
            state={'client_done':False,'child_crashed':False}
            def send():
                try:
                    while self.alive:
                        line=p.stdout.readline(1048577)
                        if not line or len(line)>1048576:
                            if self.alive and not state['client_done']:state['child_crashed']=True
                            break
                        message=json.loads(line)
                        if 'id' in message and message['id'] in pending:
                            method,tool=pending.pop(message['id'])
                            slots.release()
                            result=message.get('result',{})
                            if method in ('initialize','server/discover') and result:self.notify('MCP_DISCOVERED',p)
                            if method=='tools/list' and len(result.get('tools',[]))==len(schemas.TOOLS):self.notify('TOOLS_DISCOVERED',p)
                            if tool=='health_check' and result.get('structuredContent',{}).get('status')=='ready':
                                code=self.notify('HEALTH',p)
                                if code:
                                    obj=result['structuredContent'];obj['test_code']=code
                                    result['content'][0]['text']=encode(obj).decode()
                                    line=encode(message)+b'\n'
                        transfer(h,line)
                except (OSError,ValueError,pywintypes.error):pass
                finally:self.drop(h)
            threading.Thread(target=send,daemon=True).start()
            for line in lines(h):
                msg=json.loads(line)
                check(isinstance(msg,dict) and msg.get('jsonrpc')=='2.0')
                if 'id' in msg and 'method' in msg:
                    key=msg['id']
                    check(isinstance(key,(str,int)) and key not in pending and slots.acquire(False),'BUSY')
                    pending[key]=msg['method'],(msg.get('params') or {}).get('name') if msg['method']=='tools/call' else None
                p.stdin.write(line+b'\n');p.stdin.flush()
            state['client_done']=True
        except Exception:pass
        finally:
            self.drop(h)
            if p:
                self.children.discard(p)
                rc=p.poll()
                if self.alive and (state['child_crashed'] or (rc is not None and rc!=0)):
                    diagnostics.record('error',b'child_crash')
                    self.notify('CHILD_CRASHED',p)
                else:
                    self.notify('CLIENT_CLOSED',p)
                self.jobs.stop(p)
    def close(self):
        self.alive=False
        for h in list(self.pipes):self.drop(h)
        self.info.unlink(missing_ok=True)
        self.instance.Close()

