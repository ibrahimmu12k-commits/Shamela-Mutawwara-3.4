from wire import D
import sqlite3,json
db=D/'database'
for p in [db/'master.db',db/'user/custom_books_ext.db',db/'abl/bridge.db',db/'book/249/103249.db',db/'book/007/500007.db']:
 assert not p.with_name(p.name+'-wal').exists()
 x=sqlite3.connect(p.as_uri()+'?mode=ro&immutable=1',uri=True)
 x.execute('pragma query_only=on')
 x.execute('pragma trusted_schema=off')
 print(p.name,x.execute('pragma quick_check').fetchone())
 for t, in x.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'"):
    if p.name=='master.db' and t not in ('book','author','category','book_author','book_category'):continue
    print(t,x.execute('select count(*) from "'+t+'"').fetchone()[0],','.join(r[1] for r in x.execute('pragma table_info("'+t+'")')))
 x.close()

