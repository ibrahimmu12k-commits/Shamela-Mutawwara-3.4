import hashlib,json,re,threading
from .security import read_db,check,Fault,version,local

def index_fingerprint(src,pages,toc):
    h=hashlib.sha256()
    def feed(row,keys):
        h.update((json.dumps([row[k] for k in keys.split()],ensure_ascii=False,separators=(',',':'))+'\n').encode())
    feed(src,'book_title edition_label author_name author_death category_id source_type pdf_sha256 txt_sha256')
    for p in pages:feed(p,'page_no part_label printed_label pdf_page_no rendered_body rendered_foot')
    for t in toc:feed(t,'entry_order page_no parent_order title_text')
    return h.hexdigest()

class BookReadinessResolver:
    def __init__(self,engine):
        self.e=engine
        self.lock=threading.RLock()
        self.cached=None
    def stamp(self,readers):
        e=self.e
        return (tuple(int(r.getVersion()) if r is not None else -1 for r in readers),
                tuple(version(p) for p in (e.master_db,e.ext_db,e.bridge)),
                tuple(sorted((p.stem,version(p)) for p in e.db_dir.glob('book/[0-9][0-9][0-9]/*.db'))))
    def resolve(self,readers,policy):
        with self.lock:
            key=self.stamp(readers),policy.revision
            if self.cached and key==self.cached[0]:return self.cached[1:]
            result=self.load(readers,policy)
            check(key[0]==self.stamp(readers),'INDEX_UPDATING')
            self.cached=(key,*result,hashlib.sha256(repr(key).encode()).hexdigest()[:32])
            return self.cached[1:]
    def load(self,readers,policy):
        e=self.e
        with read_db(e.home,e.master_db,'book','book_id book_name major_ondisk meta_data') as c:
            rows=c.execute("""SELECT b.book_id,b.book_name,b.book_category category_id,c.category_name,
            b.main_author author_id,a.author_name,a.death_text author_death,a.death_number,
            b.major_ondisk,b.minor_ondisk,b.meta_data,b.hidden FROM book b
            LEFT JOIN author a ON a.author_id=b.main_author LEFT JOIN category c ON c.category_id=b.book_category
            ORDER BY b.book_id""").fetchall()
        bridge={}
        if e.bridge.exists():
            with read_db(e.home,e.bridge,'works','bid installed total_pages') as c:
                bridge={r[0]:r[1:] for r in c.execute('select bid,installed,total_pages from works')}
        custom={}
        if e.ext_db.exists():
            with e.layers() as c:
                has_state=bool(c.execute('pragma table_info(native_index_state)').fetchall())
                state=dict(c.execute('select book_uid,fingerprint from native_index_state')) if has_state else {}
                for r in c.execute('select * from layer1_sources where shamela_book_id is not null'):
                    src=dict(r)
                    bid=src['shamela_book_id']
                    check(bid not in custom,'INCONSISTENT')
                    custom[bid]=src
                    src['fingerprint']=state.get(src['book_uid'])
        books={}
        for r in rows:
            b=dict(r);bid=b['book_id']
            try:meta=json.loads(b.pop('meta_data') or '{}')
            except ValueError:continue
            if not isinstance(meta,dict):continue
            personal=bool(meta.get('custom_ext') or meta.get('book_uid') or bid in custom)
            if b['hidden'] or not policy.allows(bid,personal):continue
            src=custom.get(bid)
            b.update(is_custom_added=personal,source='personal' if personal else 'abl' if bid in bridge or 'abl2s' in meta else 'catalog',
                     edition=str(meta.get('edition') or ''),src=src,ids=(),readiness_status='CATALOG_ONLY',toc_headings_count=0,parts=[])
            for k in ('author_name','author_death','category_name','book_name'):b[k]=b[k] or ''
            for k in ('major_ondisk','minor_ondisk'):b[k]=b[k] or 0
            books[bid]=b
            if personal and (not src or src['book_uid']!=meta.get('book_uid')):
                b['readiness_status']='INCONSISTENT';continue
            if src and src['sync_state']!='indexed':
                b['readiness_status']={'failed':'FAILED','error':'FAILED','ready_unindexed':'READABLE_UNINDEXED','indexing':'INDEXING'}.get(src['sync_state'],'CONVERTING')
                continue
            if b['major_ondisk']<=0:continue
            try:b['readiness_status']=self.assess(b,readers[0],bridge)
            except Fault as err:
                if str(err)=='DB_BUSY':raise
                b['readiness_status']='INCONSISTENT'
        return books,tuple(k for k,b in books.items() if b['readiness_status']=='READY')
    def assess(self,b,reader,bridge):
        e=self.e;bid=b['book_id'];src=b['src']
        if not e._book_db_path(bid).is_file():return 'MISSING_MAP'
        with e.book_db(bid) as c:
            pages={r[0]:(r[1],r[2]) for r in c.execute('select id,part,page from page order by id')}
            b['ids']=tuple(pages)
            b['parts']=list(dict.fromkeys(str(v[0]) for v in pages.values() if v[0] is not None))
            if c.execute('pragma table_info(title)').fetchone():
                b['toc_headings_count']=c.execute('select count(*) from title').fetchone()[0]
        if not pages:return 'INCONSISTENT'
        if b['source']=='abl' and bridge.get(bid)!=(1,len(pages)):return 'INCONSISTENT'
        if reader is None:return 'MISSING_INDEX'
        if src:
            uid=(src['book_uid'],)
            with e.layers() as c:
                layer=c.execute('select * from layer4_rendered_pages where book_uid=? order by page_no',uid).fetchall()
                toc=c.execute('select * from book_toc_entries where book_uid=? order by entry_order',uid).fetchall()
            if len(layer)!=src['total_pages'] or tuple(r['page_no'] for r in layer)!=b['ids']:return 'INDEXING'
            if src['fingerprint'] and index_fingerprint(src,layer,toc)!=src['fingerprint']:return 'INDEXING'
            for r in layer:
                part,printed=pages[r['page_no']]
                if str(part)!=str(r['part_label'] or '1'):return 'INCONSISTENT'
                if str(r['printed_label']).isdigit() and int(r['printed_label'])!=printed:return 'INCONSISTENT'
        from jpype import JClass as J
        search=J('org.apache.lucene.search.IndexSearcher')(reader)
        query=J('org.apache.lucene.search.TermQuery')(J('org.apache.lucene.index.Term')('book_key',str(bid)))
        if search.count(query)!=len(pages):return 'MISSING_INDEX'
        stored=search.storedFields();after=None
        ids=set();expected={r['page_no']:r for r in layer} if src else {}
        while len(ids)<len(pages):
            hits=search.searchAfter(after,query,512).scoreDocs
            if not len(hits):return 'MISSING_INDEX'
            for sd in hits:
                doc=stored.document(sd.doc)
                key,_,n=str(doc.get('id')).partition('-')
                if key!=str(bid) or not n.isdigit() or int(n) not in pages or int(n) in ids:return 'INCONSISTENT'
                ids.add(int(n))
                if src:
                    for k in ('body','foot'):
                        native,rendered=doc.get(k) or '',expected[int(n)]['rendered_'+k] or ''
                        if native!=rendered and not (native==' ' and rendered==''):return 'INDEXING'
            after=hits[-1]
        return 'READY'

def require(books,bid,ready=True):
    b=books.get(bid)
    check(b,'POLICY_DENIED')
    status=b['readiness_status']
    if ready and status!='READY':
        raise Fault({'MISSING_MAP':'BOOK_MAP_MISSING','MISSING_INDEX':'PAGE_NOT_INDEXED'}.get(status,status))
    return b

