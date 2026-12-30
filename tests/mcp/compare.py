from wire import D
from shamela_mcp.engine import *
from shamela_mcp.readiness import index_fingerprint
e=ShamelaReadOnlyEngine(D)
try:
 with e.snapshot() as r,e.layers() as c:
    for b in c.execute('select * from layer1_sources left join native_index_state using(book_uid) where shamela_book_id is not null'):
        pages=c.execute('select * from layer4_rendered_pages where book_uid=? order by page_no',(b['book_uid'],)).fetchall()
        toc=c.execute('select * from book_toc_entries where book_uid=? order by entry_order',(b['book_uid'],)).fetchall()
        print(b['shamela_book_id'],len(pages),b['total_pages'],not b['fingerprint'] or b['fingerprint']==index_fingerprint(b,pages,toc))
        n=0
        for p in pages:
            doc=e._fetch_lucene_doc_by_id(r[0],str(b['shamela_book_id'])+'-'+str(p['page_no']))
            for k in ('body','foot'):
                x=doc.get(k,'');y=p['rendered_'+k] or ''
                if x!=y:
                    if not n:print(k,len(x),len(y),x.strip()==y.strip(),''.join(x.split())==''.join(y.split()),(next(((ord(i),ord(j)) for i,j in zip(x,y) if i!=j),None)))
                    n+=1
        print('differences',n)
finally:e.close()

