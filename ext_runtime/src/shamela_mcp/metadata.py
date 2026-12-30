import json,re
from pathlib import Path
from .security import check,local,Fault

def vault(e,b,kind='pdf'):
    src=b['src']
    if not src or not re.fullmatch('[a-f0-9]{32}',src['book_uid']):return
    base=e.db_dir/'user/custom_vault'/src['book_uid']
    try:
        name=Path(src.get('vault_'+kind+'_path') or '').name
        if name and ':' not in name and name.lower().endswith('.'+kind):
            f=local(e.home,base/name)
            if f.is_file() and f.stat().st_nlink==1:return f
    except (Fault,OSError):pass

def pdf_available(e,b):
    if vault(e,b):return True
    try:
        folder=local(e.home,e.home/'pdf')
        return any(local(e.home,p).is_file() for p in folder.rglob(str(b['book_id'])+'.pdf'))
    except (OSError,Fault):return False

class PageMetadataReader:
    def __init__(self,e):self.e=e
    def read(self,b,ids):
        if not ids:return {}
        check(b['readiness_status']=='READY','PAGE_NOT_INDEXED')
        marks=','.join('?' for _ in ids);layer={}
        with self.e.book_db(b['book_id']) as con:
            cols={r[1] for r in con.execute('PRAGMA table_info(page)')}
            use=','.join(k for k in ('id','part','page','number','services','pdf_page') if k in cols)
            rows=con.execute('SELECT '+use+' FROM page WHERE id in ('+marks+')',ids).fetchall()
        check({r['id'] for r in rows}==set(ids),'PAGE_NOT_FOUND')
        if b['src']:
            with self.e.layers() as con:
                layer={r[0]:r[1:] for r in con.execute('SELECT page_no,pdf_page_no,printed_label FROM layer4_rendered_pages WHERE book_uid=? AND page_no in ('+marks+')',(b['src']['book_uid'],*ids))}
        result={}
        for row in rows:
            r=dict(row);pid=r['id'];printed=r.get('page')
            try:service=json.loads(r.get('services') or '{}').get('pdf_page')
            except (TypeError,ValueError,AttributeError):service=None
            extra,label=layer.get(pid,(None,None))
            nums={int(n) for n in (r.get('pdf_page'),service,extra) if str(n).isdigit() and int(n)>0}
            if b['src'] and not str(label).isdigit():printed=None
            result[pid]=dict(page_id=pid,part=str(r.get('part') or ''),printed_page=printed,
                pdf_page=next(iter(nums)) if len(nums)==1 else None,
                pdf_page_status='conflict' if len(nums)>1 else 'mapped' if nums else 'unknown')
        return result

