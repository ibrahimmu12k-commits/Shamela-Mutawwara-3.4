"""Create suspended, assign to a kill-on-close Job, then resume the sole thread."""
import ctypes,os,subprocess,sys,threading,time,random
from ctypes import wintypes as W
import win32api,win32con,win32job,win32process,win32event
from .security import check,Fault
from .config import ROOT
from .diagnostics import record
kernel=ctypes.WinDLL('kernel32',use_last_error=True)

class ThreadEntry(ctypes.Structure):
    _fields_=[(k,W.DWORD) for k in 'size usage tid pid priority delta flags'.split()]
kernel.CreateToolhelp32Snapshot.restype=W.HANDLE
def thread_of(pid):
    snap=kernel.CreateToolhelp32Snapshot(4,0)
    check(snap not in (0,None,ctypes.c_void_p(-1).value),'PROCESS_FAILED')
    try:
        row=ThreadEntry(ctypes.sizeof(ThreadEntry))
        more=kernel.Thread32First(W.HANDLE(snap),ctypes.byref(row))
        while more:
            if row.pid==pid:return row.tid
            more=kernel.Thread32Next(W.HANDLE(snap),ctypes.byref(row))
    finally:kernel.CloseHandle(W.HANDLE(snap))
    raise Fault('PROCESS_FAILED')
def session(pid=None):
    sid=W.DWORD()
    check(kernel.ProcessIdToSessionId(pid or os.getpid(),ctypes.byref(sid)),'SESSION_UNAVAILABLE')
    return sid.value
def mutex(name):
    m=win32event.CreateMutex(None,False,'Local\\ShamelaMCP.'+name)
    if win32api.GetLastError()==183:
        m.Close();raise Fault('ALREADY_RUNNING')
    return m
def clean_env():
    env={k:v for k,v in os.environ.items() if k.upper() in {
        'SYSTEMROOT','WINDIR','SYSTEMDRIVE','TEMP','TMP','LOCALAPPDATA','APPDATA','USERPROFILE','PROGRAMDATA','PROGRAMFILES','PROGRAMFILES(X86)','COMSPEC','NUMBER_OF_PROCESSORS','PROCESSOR_ARCHITECTURE'}}
    env['PATH']=os.environ['SystemRoot']+'\\System32;'+os.environ['SystemRoot']
    return env
def delay(n):return [1,2,4,8,15,30,60][min(n,6)]+random.random()*.25
class Jobs:
    def __init__(self):
        self.job=win32job.CreateJobObject(None,'Local\\ShamelaMCP.Job.'+os.urandom(16).hex())
        code=win32job.JobObjectExtendedLimitInformation
        data=win32job.QueryInformationJobObject(self.job,code)
        data['BasicLimitInformation']['LimitFlags']|=win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.job,code,data)
        self.owned=set();self.lock=threading.RLock();self.closing=False
    def start(self,argv,secret=None,drain=False):
        with self.lock:
            check(not self.closing,'STOPPING')
            env=clean_env()
            if secret:env['CONTROL_PLANE_API_KEY']=secret
            p=subprocess.Popen(argv,cwd=ROOT,env=env,creationflags=subprocess.CREATE_NO_WINDOW|4,
                  shell=False,stdin=-1,stdout=-1,stderr=-1,close_fds=True)
            try:
                win32job.AssignProcessToJobObject(self.job,int(p._handle))
                handle=win32api.OpenThread(2,False,thread_of(p.pid))
                try:check(win32process.ResumeThread(handle)==1,'PROCESS_FAILED')
                finally:handle.Close()
            except BaseException:
                p.kill();p.wait();raise
            self.owned.add(p)
            for stream in (p.stderr,p.stdout) if drain else (p.stderr,):
                threading.Thread(target=self.read_log,args=(stream,),daemon=True).start()
            return p
    def read_log(self,stream):
        while line:=stream.readline(8192):
            record('child',line)
    def server(self,channel,extra=(),drain=False):
        return self.start([sys.executable,'-B','-X','utf8',str(ROOT/'ext_runtime/src/shamela_mcp_server.py'),'--channel',channel,*extra],drain=drain)
    def stop(self,p):
        with self.lock:
            if p not in self.owned:return
            self.owned.remove(p)
        try:p.stdin.close()
        except OSError:pass
        try:p.wait(3)
        except subprocess.TimeoutExpired:p.terminate();p.wait(3)
    def close(self):
        with self.lock:
            self.closing=True
            children=list(self.owned)
        try:
            for p in children:self.stop(p)
        finally:self.job.Close()

