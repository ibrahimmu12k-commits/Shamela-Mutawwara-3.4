from wire import *
from shamela_mcp import credentials as cr
from shamela_mcp.process_manager import *
from shamela_mcp.diagnostics import record,folder
from shamela_mcp.ipc import BRIDGE,expected,hash_file
import secrets,win32job
j=Jobs()
canary=secrets.token_urlsafe(40)
os.environ['CONTROL_PLANE_API_KEY']=canary
key='sk-'+canary
proc=j.start([sys.executable,'-B','-c',"import os;print('CONTROL_PLANE_API_KEY' in os.environ)"])
assert proc.stdout.readline().strip()==b'False'
j.stop(proc)
assert hash_file(BRIDGE)==expected()
record('child',('Authorization: Bearer '+canary+' '+key).encode())
assert canary not in (folder()/'events.log').read_text('utf8')
assert canary not in str(proc.args)
def deny(*args):raise cr.pywintypes.error(5,'CredRead','denied')
old=cr.wc.CredRead
cr.wc.CredRead=deny
try:
    try:cr.local_token(ROOT);raise AssertionError
    except Fault as err:assert str(err)=='CREDENTIAL_ACCESS_DENIED'
finally:cr.wc.CredRead=old
p=j.start([sys.executable,'-B','-c',"import time;time.sleep(90)"])
assert win32job.IsProcessInJob(int(p._handle),j.job)
j.job.Close()
assert p.wait(5) is not None
assert subprocess.run([str(BRIDGE),'--instance','invalid'],creationflags=subprocess.CREATE_NO_WINDOW).returncode==2
# Child shutdown by job close is independent of the normal path above.
print('PASS isolation, log, credential denial, job, bridge id')

