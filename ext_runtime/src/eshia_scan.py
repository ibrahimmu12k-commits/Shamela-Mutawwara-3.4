"""Collect only the planned sections, retain evidence locally, fail closed."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor,as_completed
from urllib.parse import quote
import json,sqlite3,sys,threading,re,os
from collections import Counter
from contextlib import closing
import eshia_catalog as e

# Ambiguous attribution or title in this edition. Hold until independently reviewed.
REVIEW_IDS = {71411,71625,71406,71636,71426,71451,73044,73048,73017,73021,73037,73018,10420}

def scan(db,cache,channels=6):
    cache.mkdir(exist_ok=True,parents=True)
    pool=e.EshiaKeepAlivePool(channels)
    def fetch(path):
        file=cache/(path.replace('/','_')+'.html')
        if file.exists():return file.read_text('utf8')
        s=pool.get('/'+quote(path))
        tmp=file.with_suffix('.new')
        tmp.write_text(s,'utf8')
        tmp.replace(file)
        return s
    def rows(path):return list(e.listing(fetch(path)))
    def dump(name,obj):
        file=cache/(name+'.json')
        tmp=file.with_suffix('.tmp')
        tmp.write_text(json.dumps(obj,ensure_ascii=False,indent=1),'utf8')
        tmp.replace(file)
    with closing(sqlite3.connect((db/'master.db').resolve().as_uri()+'?mode=ro',uri=True)) as con:
        bridge=db/'abl/bridge.db'
        if not bridge.exists(): bridge=db/'bridge.db'
        con.execute('ATTACH ? as bridge',(bridge.resolve().as_uri()+'?mode=ro',))
        titles=e.Titles(con.execute('select title,authors_text from bridge.works union select book_name,coalesce(author_name,"") from book left join author on author_id=main_author'))
        bids={r[0] for r in con.execute('select book_id from book union select bid from bridge.works')}
    stats=[Counter() for _ in e.SECTIONS]
    seen=set()
    pending=[]
    def audit(row):
        try:
            reason,data=e.verify(row,fetch)
            if data:
                sample=e.parse_page(fetch(f"{row[0]}/{data['volumes'][0]['volume']}/{data['sample_page']}"))[0]
                if re.search(r'[گپچژA-Za-z]|(?:(?:كه|که|اين|این|هم|بر|شود|با|یک|بود|چون|آن|خود|نيست|وي|آمد|اينها|مى).*){3}',sample):
                    return 'ambiguous',None
            return reason,data
        except Exception as err:return 'failed',type(err).__name__
    try:
        for i,sect in enumerate(e.SECTIONS):
            c=stats[i]
            try:
                listing=rows(sect)
                if i==3 and not listing:
                    others={r[0] for s in e.SECTIONS[4:8]+['علوم_الحديث/الانساب'] for r in rows(s)}
                    listing=[r for r in rows('علوم_الحديث') if r[0] not in others]
                if not listing: raise ValueError('missing section')
            except Exception:
                c['section_failed']+=1
                continue
            for row in listing:
                eid,title,author,count=row
                c['total']+=1
                if eid in seen:c['repeat']+=1;continue
                seen.add(eid)
                reason=('conflict' if 200000+eid in bids else 'filter' if e.non_arabic_title(title) else titles.reason(title,author))
                if reason:c[reason]+=1;continue
                pending.append((i,row))
        print(len(seen),len(pending),flush=True)
        answers={}
        with ThreadPoolExecutor(channels) as ex:
            jobs={ex.submit(audit,row):row[0] for i,row in pending}
            for f in as_completed(jobs):
                answers[jobs[f]]=f.result()
                if len(answers)%100==0:print('verified',len(answers),flush=True)
        good=[];quarantine=[]
        for i,row in pending:
            reason,data=answers[row[0]]
            if reason=='accepted' and row[0] in REVIEW_IDS:
                reason='review'
            if reason=='accepted':
                reason=titles.reason(data['title'],data['author']) or reason
                if reason=='accepted':
                    titles.add(data['title'],data['author'])
                    data.update(section=i,category=e.CATEGORIES[i])
                    good.append(data)
            if reason in ('review','failed','metadata','ambiguous','sample','other','language'):
                quarantine.append((i,row[0],reason,data if isinstance(data,str) else ''))
            stats[i][reason]+=1
        dump('stats',stats);dump('good',good);dump('quarantine',quarantine)
        print('approved candidates',len(good),sum(stats,Counter()))
    finally:pool.close()
if __name__=='__main__':scan(Path(sys.argv[1]),Path(sys.argv[2]),int(sys.argv[3]))
