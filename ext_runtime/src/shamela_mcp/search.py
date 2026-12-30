import time,unicodedata
from .pagination import Cursor,encode
from .security import check,Fault

def scan(e,readers,books,ready,policy,gen,refs,tool,a,cancel):
    from jpype import JClass as J
    text=a.get('phrase') or a.get('query')
    morph=tool=='search_expanded'
    strict=a.get('strict_characters') or a.get('mode')=='strict_characters'
    ids=a.get('book_ids');cats=a.get('category_ids')
    check(not ids or all(k in books for k in ids),'POLICY_DENIED')
    scope=[k for k in ready if (not ids or k in ids) and (not cats or books[k]['category_id'] in cats)]
    missing=len(set(ids or ())-set(ready))
    cur=Cursor(tool,a,scope,policy,gen)
    end=time.monotonic()+15
    selected=[];seen=cur.hits;status='complete';total=0;nxt=None;looked=0
    fields=('m_body','m_foot') if morph else ('body','foot')
    S='org.apache.lucene.search.'
    Bool=J(S+'BooleanQuery$Builder');Occ=J(S+'BooleanClause$Occur')
    root=Bool();choices=Bool();sub=[]
    if not strict:
        builder=J('org.apache.lucene.util.QueryBuilder')(e._morph_analyzer if morph else e._shamela_analyzer)
        mode=a.get('match_mode','phrase')
        query=unicodedata.normalize('NFC',text)
        try:
            for field in fields:
                q=builder.createPhraseQuery(field,query) if mode=='phrase' else builder.createBooleanQuery(field,query,Occ.MUST if mode=='all_terms' else Occ.SHOULD)
                if q is not None:
                    check(len(str(q))<=24000,'QUERY_TOO_COMPLEX')
                    sub.append((field,q));choices.add(q,Occ.SHOULD)
        except Exception:raise Fault('QUERY_TOO_COMPLEX') from None
        check(sub,'NO_SEARCHABLE_TERMS')
        root.add(choices.build(),Occ.MUST)
    bookset=J('java.util.ArrayList')()
    for bid in scope:bookset.add(J('org.apache.lucene.util.BytesRef')(str(bid)))
    root.add(J(S+'TermInSetQuery')('book_key',bookset),Occ.FILTER)
    q=root.build();searcher=J(S+'IndexSearcher')(readers[0]);stored=searcher.storedFields()
    last=J(S+'ScoreDoc')(cur.doc,cur.score) if cur.doc>=0 else None
    limit=a.get('limit',20);window=a.get('snippet_chars',260);cost=0
    if not strict:total=int(searcher.count(q))
    while scope:
        batch=searcher.searchAfter(last,q,256 if strict else limit+1).scoreDocs
        if not len(batch):break
        for sd in batch:
            if cancel.is_set():raise Fault('CANCELLED')
            if last and (looked>=25000 or time.monotonic()>end):
                status='partial_candidate_limit' if looked>=25000 else 'partial_timeout'
                break
            doc=stored.document(sd.doc);bid,pid=map(int,str(doc.get('id')).split('-'))
            check(bid in scope and pid in books[bid]['ids'],'INDEX_UPDATING')
            pair=[str(doc.get(k) or '') for k in ('body','foot')]
            if strict:matches=[i for i,s in enumerate(pair) if text in s]
            else:matches=[int(f.endswith('foot')) for f,subquery in sub if searcher.explain(subquery,sd.doc).isMatch()]
            if strict and not matches:
                last=sd;looked+=1;continue
            if len(selected)>=limit or (selected and cost>90000):
                status='partial_has_more';break
            value=pair[matches[0] if matches else 0]
            pos=value.find(text)
            if pos<0 and matches:
                # Analyze source tokens only to locate a snippet. Field membership
                # comes from Lucene's query explanation, never substring heuristics.
                terms=set(e.tokenize(text,morph))
                import re
                for word in list(re.finditer(r'\S+',value[:12000]))[:180]:
                    if terms.intersection(e.tokenize(word.group(),morph)):
                        pos=word.start();break
            start=max(0,pos-window//3)
            selected.append(dict(book_id=bid,page_id=pid,matched_fields=[('body','footnotes')[i] for i in matches] or ['unknown'],
                 match_type='morphological' if morph else 'strict_characters' if strict else 'normalized_phrase',
                 match_verified=bool(matches),excerpt=value[start:start+window]))
            cost+=len(encode(selected[-1]))+650
            last=sd;looked+=1;seen+=1
        if status!='complete' or not strict:break
    if status!='complete' and last:nxt=cur.token(int(last.doc),float(last.score),seen)
    finished=status=='complete'
    if finished and missing:status='partial_index_unavailable'
    for k in {x['book_id'] for x in selected}:
        items=[x for x in selected if x['book_id']==k]
        data=refs.meta.read(books[k],[x['page_id'] for x in items])
        for x in items:x['citation']=refs.cite(books[k],data[x['page_id']])
    return dict(query=text,results=selected,coverage=dict(status=status,scope_books=len(scope)+missing,searched_books=len(scope),
        excluded_books=missing,returned_hits=len(selected),total_hits=seen if strict else total,
        total_hits_relation='lower_bound' if strict and not finished else 'exact',is_complete=status=='complete',next_cursor=nxt,truncated=not finished))

