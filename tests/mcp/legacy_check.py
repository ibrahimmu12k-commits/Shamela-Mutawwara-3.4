from wire import *
T=Path(__file__).parent/'baseline-fixture'
with Client(T) as c:
 c.hello()
 report={}
 for name,args in [('get_page',PAGE),('get_citation',PAGE),('search_expanded',dict(query='الصلاة',match_mode='bad')),('get_book_info',dict(book_id=108085)),('get_book_info',dict(book_id=500008))]:
    r=c.call(name,args)['result']
    y=r.get('structuredContent',{})
    y=y.get('data',y)
    z=y.get('citation',y)
    report[name+str(args.get('book_id',''))]=dict(isError=r['isError'],fields=list(z),values={k:z[k] for k in ('printed_page','pdf_page','page_id','part','is_ready','total_pages_on_disk') if k in z})
 print(report)
 (D/'mcp-baseline/inherited.json').write_text(json.dumps(report,indent=2),'utf8')

