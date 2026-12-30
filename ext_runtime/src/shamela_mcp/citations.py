import hashlib
from .metadata import vault,pdf_available,PageMetadataReader
from .security import check

class CitationResolver:
    def __init__(self,engine,readers,policy):
        self.e=engine;self.readers=readers;self.policy=policy
        self.meta=PageMetadataReader(engine);self.pdf={}
    def doc(self,b,pid):
        check(pid in b['ids'],'PAGE_NOT_FOUND')
        doc=self.e._fetch_lucene_doc_by_id(self.readers[0],str(b['book_id'])+'-'+str(pid))
        check(doc,'PAGE_NOT_INDEXED')
        return doc
    def cite(self,b,row,heading=''):
        bid=b['book_id']
        if bid not in self.pdf:self.pdf[bid]=pdf_available(self.e,b)
        info={k:b[k] for k in ('book_id','book_name','author_name','author_death','category_name','edition')}
        ref='، '.join(str(i) for i in (b['book_name'],b['author_name'],b['edition'],
                 'ج '+row['part'] if row['part'] else '', 'ص '+str(row['printed_page']) if row['printed_page'] is not None else 'معرّف داخلي '+str(row['page_id'])) if i)
        return dict(**info,**row,has_local_pdf=self.pdf[bid],chapter_heading=heading,
                    formatted_arabic_citation=ref,citation_status='metadata_conflict' if row['pdf_page_status']=='conflict' else 'local_verified')
    def page(self,b,pid):
        doc=self.doc(b,pid)
        bid=b['book_id'];heading=''
        if self.readers[1] and b['toc_headings_count']:
            with self.e.book_db(bid) as c:
                t=c.execute('select id from title where page<=? order by page desc,id desc limit 1',(pid,)).fetchone()
            if t:heading=self.e._fetch_lucene_doc_by_id(self.readers[1],f'{bid}-{t[0]}').get('body','')
        return dict(citation=self.cite(b,self.meta.read(b,[pid])[pid],heading),body=doc['body'],footnotes=doc['foot'])
    def verify(self,b,pid,recompute):
        page=self.page(b,pid)
        body=page['body'];foot=page['footnotes']
        check(body or foot,'PAGE_TEXT_UNAVAILABLE')
        data=dict(citation=page['citation'],indexed_text_sha256=hashlib.sha256((body+'\n'+foot).encode()).hexdigest(),
                  verification='verification_not_performed',is_custom_added=b['is_custom_added'])
        src=b['src']
        if not src:return data
        kind='pdf' if src['pdf_sha256'] else 'txt'
        recorded=src[kind+'_sha256']
        if recorded:data.update(recorded_hash=recorded,verification='recorded_hash')
        if recompute:
            file=vault(self.e,b,kind)
            if not file:data['verification']='source_unavailable'
            elif recorded:
                check(file.stat().st_size<=512*1024**2,'SOURCE_TOO_LARGE')
                with file.open('rb') as f:
                    import msvcrt,win32file,os
                    final=win32file.GetFinalPathNameByHandle(msvcrt.get_osfhandle(f.fileno()),0)
                    check(os.path.normcase(final.removeprefix('\\\\?\\'))==os.path.normcase(str(file)),'POLICY_DENIED')
                    digest=hashlib.file_digest(f,'sha256').hexdigest()
                data['verification']='recomputed_match' if digest==recorded else 'recomputed_mismatch'
        with self.e.layers() as c:
            args=(src['book_uid'],pid)
            raw=c.execute('SELECT raw_body,raw_foot FROM layer2_raw_pages WHERE book_uid=? AND page_no=?',args).fetchone()
            if raw:
                data['raw_matches_index']=(raw[0] or '',raw[1] or '')==(body,foot)
                if self.policy.raw:data['raw']=dict(body=raw[0] or '',footnotes=raw[1] or '')
            if self.policy.history:
                data['corrections']=[dict(r) for r in c.execute('SELECT field_target,before_text,after_text,status FROM layer3_patches WHERE book_uid=? AND page_no=? ORDER BY char_start',args)]
        return data

