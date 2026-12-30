from wire import *
from shamela_mcp.supervisor import Supervisor
from shamela_mcp.ipc import BRIDGE,installation
from shamela_mcp.credentials import write,forget,read,Fault
import win32api,win32event,secrets
s=Supervisor()
def action(a,**kw):return s.handle(dict(action=a,request_id='test',schema_version=1,**kw))
test_home=Path(__file__).resolve().parent/('tmp-'+secrets.token_hex(8))
token=secrets.token_urlsafe(40)
write(test_home,'local',token=token)
assert read(test_home,'local')['token']==token
forget(test_home,'local')
try:read(test_home,'local');raise AssertionError
except Fault as err:assert str(err)=='CREDENTIAL_NOT_FOUND'
report=[]
try:
 for i in range(int(sys.argv[1])):
    action('connect',mode='desktop')
    action('prepare_connection_test')
    with Client(cmd=[str(BRIDGE),'--instance',installation()]) as c:
        ts=c.hello()
        assert len(ts)==len(CASES)
        assert not s.verified
        z=c.call('health_check',{})['result']
        assert s.verified and z['structuredContent']['test_code'] and z['structuredContent']['available_books']==1
        assert json.loads(z['content'][0]['text'])==z['structuredContent']
        child=s.generation
        assert child and child.poll() is None
    action('disconnect')
    assert child.wait(8) is not None and not s.verified
    report.append(round(time.monotonic()-c.start,3))
    print(i+1,report[-1],flush=True)
    (Path(__file__).parent/'stage3.json').write_text(json.dumps(report),'utf8')
finally:s.close()

