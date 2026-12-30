"""Per-user non-secret configuration, keyed by canonical installation path."""
import os,json,secrets,hashlib,re,tempfile
from pathlib import Path
from .access_policy import Policy
from .security import check
ROOT=Path(__file__).resolve().parents[3]
BASE=Path(os.environ['LOCALAPPDATA'])/'ShamelaMutawwara/3.4/MCP'
def atomic(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        f.write(json.dumps(data,ensure_ascii=False,indent=2).encode())
        f.flush();os.fsync(f.fileno())
    try:os.replace(f.name,path)
    finally:Path(f.name).unlink(missing_ok=True)
def installation(home=ROOT):
    ref=BASE/('installation-'+hashlib.sha256(str(home.resolve()).casefold().encode()).hexdigest()[:24]+'.json')
    if not ref.exists():
        BASE.mkdir(parents=True,exist_ok=True)
        try:
            with ref.open('x',encoding='utf8') as f:json.dump({'installation_id':secrets.token_hex(16)},f)
        except FileExistsError:pass
    value=json.loads(ref.read_text('utf8'))['installation_id']
    check(re.fullmatch('[0-9a-f]{32}',value),'INVALID_CONFIGURATION')
    return value
def folder(home=ROOT):
    result=BASE/installation(home)
    result.mkdir(exist_ok=True,parents=True)
    return result
def policy_for(home,channel):
    path=folder(home)/(channel+'.json')
    if not path.exists():return Policy()
    return Policy.model_validate_json(path.read_bytes())
def set_policy(home,channel,payload):
    check(channel in ('local','tunnel'))
    p=Policy.model_validate(payload)
    atomic(folder(home)/(channel+'.json'),p.model_dump())

