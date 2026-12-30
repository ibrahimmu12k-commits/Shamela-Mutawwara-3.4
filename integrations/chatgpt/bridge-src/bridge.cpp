// Build on Windows with Zig cc 0.14.1. No shell, database or network access.
#include <windows.h>
#include <wchar.h>
#include <stdio.h>

static HANDLE channel;
static void scrub() {
    LPWCH all=GetEnvironmentStringsW();
    if (!all) ExitProcess(18);
    for (wchar_t *p=all;*p;) {
        size_t n=wcslen(p);
        wchar_t *eq=wcschr(p,L'=');
        if(eq && eq>p) {
            *eq=0;
            if (_wcsicmp(p,L"SystemRoot") && _wcsicmp(p,L"WINDIR") &&
                _wcsicmp(p,L"LOCALAPPDATA") && _wcsicmp(p,L"TEMP") &&
                _wcsicmp(p,L"TMP") && _wcsicmp(p,L"PATH")) SetEnvironmentVariableW(p,NULL);
            *eq=L'=';
        }
        SecureZeroMemory(p,n*sizeof(wchar_t));p+=n+1;
    }
    FreeEnvironmentStringsW(all);
}
static bool sameUser(HANDLE other) {
    HANDLE h[2]={NULL,NULL};BYTE b[2][1024];DWORD size;
    bool ok=OpenProcessToken(GetCurrentProcess(),TOKEN_QUERY,&h[0]) &&
            OpenProcessToken(other,TOKEN_QUERY,&h[1]);
    for(int i=0;i<2 && ok;i++)
        ok=GetTokenInformation(h[i],TokenUser,b[i],sizeof b[i],&size)!=0;
    for(int i=0;i<2;i++) if(h[i])CloseHandle(h[i]);
    return ok && EqualSid(((TOKEN_USER*)b[0])->User.Sid,((TOKEN_USER*)b[1])->User.Sid);
}
static bool trusted(const wchar_t *instance,DWORD session) {
    ULONG pid;DWORD sid;
    if(!GetNamedPipeServerProcessId(channel,&pid) ||
       !ProcessIdToSessionId(pid,&sid) || sid!=session)return false;
    HANDLE proc=OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION,FALSE,pid);
    if(!proc)return false;
    wchar_t exe[4096],base[2048],file[4096],wanted[4096];
    DWORD n=4096,got=0;
    bool ok=sameUser(proc) && QueryFullProcessImageNameW(proc,0,exe,&n);
    CloseHandle(proc);
    DWORD len=GetEnvironmentVariableW(L"LOCALAPPDATA",base,2048);
    if(!ok || len==0 || len>=2048)return false;
    swprintf(file,4096,L"%ls\\ShamelaMutawwara\\3.4\\MCP\\%ls\\server-%lu.bin",base,instance,(unsigned long)session);
    HANDLE f=CreateFileW(file,GENERIC_READ,FILE_SHARE_READ,NULL,OPEN_EXISTING,FILE_ATTRIBUTE_NORMAL,NULL);
    if(f==INVALID_HANDLE_VALUE)return false;
    ok=ReadFile(f,wanted,sizeof(wanted)-2,&got,NULL)!=0;
    CloseHandle(f);
    if(!ok || got<8 || got%2)return false;
    wanted[got/2]=0;
    wchar_t prefix[32];swprintf(prefix,32,L"%lu|",(unsigned long)pid);
    size_t plen=wcslen(prefix);
    return wcsncmp(wanted,prefix,plen)==0 && _wcsicmp(exe,wanted+plen)==0;
}
static bool transfer(HANDLE handle,bool writing,char* buffer,DWORD n,DWORD* done) {
    if(handle!=channel)return writing?WriteFile(handle,buffer,n,done,NULL):ReadFile(handle,buffer,n,done,NULL);
    OVERLAPPED op={};op.hEvent=CreateEventW(NULL,TRUE,FALSE,NULL);
    if(!op.hEvent)return false;
    BOOL result=writing?WriteFile(handle,buffer,n,NULL,&op):ReadFile(handle,buffer,n,NULL,&op);
    if(result||GetLastError()==ERROR_IO_PENDING)result=GetOverlappedResult(handle,&op,done,TRUE);
    CloseHandle(op.hEvent);return result!=FALSE;
}
static void pump(HANDLE from,HANDLE to,DWORD limit) {
    char buf[8192];DWORD n,total=0;
    while(transfer(from,false,buf,sizeof(buf),&n) && n) {
        for(DWORD i=0;i<n;i++){
            if(buf[i]=='\n')total=0;
            else if(++total>limit || !buf[i])ExitProcess(9);
        }
        for(DWORD off=0,w=0;off<n;off+=w)
            if(!transfer(to,true,buf+off,n-off,&w)||!w)return;
    }
}
static DWORD WINAPI output(LPVOID){
    pump(channel,GetStdHandle(STD_OUTPUT_HANDLE),1048576);
    ExitProcess(0);
}
int wmain(int argc,wchar_t** argv){
    scrub();
    if(argc!=3||wcscmp(argv[1],L"--instance")||wcslen(argv[2])!=32 ||
       wcsspn(argv[2],L"0123456789abcdef")!=32)return 2;
    DWORD sid;
    if(!ProcessIdToSessionId(GetCurrentProcessId(),&sid))return 3;
    wchar_t path[200];swprintf(path,200,L"\\\\.\\pipe\\ShamelaMCP-%ls-%lu",argv[2],(unsigned long)sid);
    for(int i=0;i<20;i++){
        channel=CreateFileW(path,GENERIC_READ|GENERIC_WRITE,0,NULL,OPEN_EXISTING,
                            FILE_FLAG_OVERLAPPED|SECURITY_SQOS_PRESENT|SECURITY_IDENTIFICATION,NULL);
        if(channel!=INVALID_HANDLE_VALUE)break;
        if(GetLastError()!=ERROR_PIPE_BUSY)return 4;
        WaitNamedPipeW(path,150);
    }
    if(channel==INVALID_HANDLE_VALUE || !trusted(argv[2],sid))return 5;
    HANDLE t=CreateThread(NULL,0,output,NULL,0,NULL);
    if(!t)return 6;
    pump(GetStdHandle(STD_INPUT_HANDLE),channel,65536);
    CloseHandle(channel);CloseHandle(t);
    return 0;
}

