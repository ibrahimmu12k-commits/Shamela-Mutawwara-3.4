"""Arabic Eshia catalogue and downloader. Use only the official book pages."""
import concurrent.futures as futures
import gzip
import html
import http.client
import json
import os
import queue
import re
import socket
import ssl
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import quote, urlsplit, urljoin
from urllib.request import getproxies, proxy_bypass

HOST = "ar.lib.eshia.ir"
SECTIONS = "الفقه/الفقه الفقه/الرسائل_العملیة أصول_الفقه علوم_الحديث/الحدیث علوم_الحديث/الدرایة علوم_الحديث/نهج_البلاغة علوم_الحديث/الرجال علوم_الحديث/التراجم_والطبقات العقائد/الکلام العقائد/العقائد العلم_العقلاني/االمنطق العلم_العقلاني/الفلسفة".split()
CATEGORIES = [110,111,113,107,107,107,129,129,135,102,135,135]
FA = re.compile(r'پ|چ|ژ|گ|\b(?:نماز|روزه|بانوان|خانواده|جوانان|آشنایی|پژوهشی|بررسی|زندگانی|ترجمه|فارسی|هاى|های|ها|است|هست|نیست|را|براى|براي|برای|به|از|اين|این|آنها|مى|می|شود|در|شده|باشد|درباره|سخن|خداوند|نوشته|كتابهاى)\b')


class ConnectionFactory:
    """Resolve IPv4 once on a direct route. Retain DNS host for SNI and TLS."""
    def __init__(self, host):
        self.host = host
        self.ctx = ssl.create_default_context()
        self.proxy = getproxies().get("https") if not proxy_bypass(host) else None
        if not self.proxy:
            self.ip = socket.getaddrinfo(host,443,socket.AF_INET,socket.SOCK_STREAM)[0][4][0]

    def open(self, timeout):
        if self.proxy:
            proxy = urlsplit(self.proxy)
            if proxy.scheme != "http":
                raise ValueError("Expected HTTP CONNECT proxy")
            conn = http.client.HTTPSConnection(proxy.hostname, proxy.port or 80,
                                               timeout=timeout, context=self.ctx)
            conn.set_tunnel(self.host, 443)
        else:
            conn = http.client.HTTPSConnection(self.host, timeout=timeout, context=self.ctx)
            conn._create_connection = lambda addr, *a, **kw: socket.create_connection(
                (self.ip, addr[1]), *a, **kw)
        return conn


class EshiaKeepAlivePool:
    def __init__(self, channels=28):
        self.factory = ConnectionFactory(HOST)
        self.idle = queue.LifoQueue(channels)
        self.slots = threading.BoundedSemaphore(channels)

    def close(self):
        while not self.idle.empty():
            self.idle.get_nowait().close()

    def get(self, path, stop=None):
        for attempt in range(4):
            if stop is not None and stop.is_set():
                raise InterruptedError("تنزيل متوقف")
            try:
                with self.slots:
                    return self._read(path)
            except InterruptedError:
                raise
            except (OSError,http.client.HTTPException):
                if attempt == 3:
                    raise
                if stop is None:
                    time.sleep(2**attempt)
                elif stop.wait(2**attempt):
                    raise InterruptedError("cancelled")

    def _read(self, path):
        for _ in range(5):
            try:
                conn = self.idle.get_nowait()
            except queue.Empty:
                conn = self.factory.open(45)
            try:
                conn.request("GET", path, headers={"Accept-Encoding":"gzip",
                    "User-Agent":"Shamela-Mutawwara/3.3","Connection":"keep-alive"})
                resp = conn.getresponse()
                data = resp.read()
                if resp.status in (301,302,303,307,308):
                    url = urlsplit(urljoin("https://"+HOST+path, resp.getheader("Location")))
                    if url.hostname != HOST or url.scheme != "https":
                        raise ValueError("Unexpected redirect")
                    path = url.path
                    continue
                if resp.status != 200:
                    if resp.status == 429:
                        time.sleep(int(resp.getheader("Retry-After","10")))
                    raise OSError((path,resp.status))
                if resp.getheader("Content-Encoding") == "gzip":
                    data = gzip.decompress(data)
                return data.decode("utf-8")
            finally:
                if conn.sock is None:
                    conn.close()
                else:
                    self.idle.put_nowait(conn)
        raise ValueError("Too many redirects")


def text(s):
    return " ".join(html.unescape(re.sub("<[^>]+>", " ", s)).split())


def listing(s):
    rows = re.findall(r'<tr class="course".*?</tr>',s,re.S)
    for row in rows:
        cells = re.findall(r'<td[^>]*>(.*?)</td>',row,re.S)
        eid = int(re.search(r'href="/(\d+)/?"', cells[1])[1])
        yield eid, text(cells[1]), text(cells[2]), int(text(cells[3]))


def non_arabic_title(title):
    return bool(FA.search(title) or re.search('[a-zA-Z]',title))

_TRANSLATE = str.maketrans("أإآٱؤئىیةک", "ااااويييهك")


def normalize(value):
    value = unicodedata.normalize("NFKC", value).translate(_TRANSLATE)
    return " ".join(re.sub(r"[^\w]+", " ", "".join(
        ch for ch in value if ch != "ـ" and unicodedata.category(ch) != "Mn")).split())


def core(title):
    return re.sub(r"^(?:(?:كتاب|رساله|الرساله في|متن|موسوعه) )+", "", title)


def author_key(name):
    parts = normalize(name).split()
    return tuple(sorted(w for w in parts if w not in {"السيد","الشيخ","العلامه","الامام","بن","ابن"}))


class Titles:
    def __init__(self, rows):
        self.names, self.cores, self.people = set(), set(), {}
        for title, name in rows:
            self.add(title,name)

    def add(self, title, name):
        key = normalize(title)
        self.names.add(key)
        self.cores.add(core(key))
        self.people.setdefault(author_key(name),set()).add(key)

    def reason(self, title, name):
        from difflib import SequenceMatcher
        key = normalize(title)
        if key in self.names:
            return "title"
        if core(key) in self.cores:
            return "core"
        person = author_key(name)
        if person and any(SequenceMatcher(None, key, old, autojunk=False).ratio() >= .92
                          for old in self.people.get(person, ())):
            return "fuzzy"
        return ""


def content(page):
    cell = re.search(r'<td\b[^>]*\bid=["\x27]book-page-content["\x27][^>]*>', page, re.I)
    if not cell:
        raise ValueError("Missing book-page-content")
    fragment = page[cell.end():]
    depth = 1
    for m in re.finditer(r'<(/?)td\b[^>]*>',fragment,re.I):
        depth += -1 if m[1] else 1
        if depth == 0:
            fragment = fragment[:m.start()]
            break
    if depth:
        raise ValueError("Incomplete page")
    fragment = re.sub(r'<div class="sticky-menue".*?</div>|<(script|style)\b.*?</\1>', '',fragment,flags=re.S|re.I)
    return fragment


def parse_page(page):
    parts = re.split(r'<hr\b[^>]*>',content(page),1,flags=re.I)
    def lines(s):
        return "\n".join(filter(None,map(text,re.split(r'<(?:br\b[^>]*|/p|/div|/tr)>',s,flags=re.I))))
    return lines(parts[0]), lines(parts[1]) if len(parts)>1 else ""


def parse_toc(page, eid, volume):
    table = re.search(r'<table[^>]*class=["\x27][^"\x27]*fehresttable[^>]*>.*?</table>',page,re.S|re.I)
    if not table:
        return []
    stack, entries = [], []
    for row in re.findall(r'<tr\b.*?</tr>',table[0],re.S|re.I):
        links = re.findall(r'<a\b[^>]*href=["\x27]/%d/%s/(\d+)[^"\x27]*["\x27][^>]*>(.*?)</a>' %
                           (eid, int(volume)),row,re.S)
        if not links and 'class="fehrest' not in row:
            continue
        num = int(links[0][0]) if links else 0
        label = next((text(v) for _,v in links if text(v) and not text(v).isdigit()),"")
        if not label:
            cells = re.findall(r'<td\b[^>]*>(.*?)</td>',row,re.S)
            label = next((text(c) for c in cells if text(c) and not text(c).isdigit()),"")
        if not label:
            continue
        level = re.search(r'(?:class="fehrest|padding-right:|margin-right:|level[-_]?|data-level=")\s*(\d+)',row)
        indent = int(level[1]) if level else row.count('&nbsp;')
        while stack and stack[-1][0] >= indent:
            stack.pop()
        tid = len(entries)+1
        entries.append((tid,num,stack[-1][1] if stack else 0,label))
        stack.append((indent,tid))
    # Unlinked parent headings start at the first linked child.
    next_page = 1
    for i in reversed(range(len(entries))):
        tid,num,parent,label = entries[i]
        next_page = num or next_page
        entries[i] = tid,next_page,parent,label
    return entries


def volumes(page):
    selector = re.search(r'<select[^>]+name="VolumeRaw".*?</select>',page,re.S)
    return list(dict.fromkeys(map(int,re.findall(r'value="([0-9]+)"',selector[0])))) if selector else [1]


def last_page(page, eid, volume):
    links = re.findall(r'href="/%d/%d/(\d+)"[^>]*title="عرض الصفحة الأخيرة"'%(eid,volume),page)
    if not links:
        raise ValueError("No last page for {}/{}".format(eid,volume))
    return int(links[0])


def metadata(page):
    card = parse_page(page)[0].replace("\u200c"," ")
    # Extract fields on one line or in consecutive paragraphs.
    labels = {"language":"زبان","author":"المؤلف|نویسنده|نويسنده|پديدآور|پدیدآور|مؤلف",
              "editor":"المحقق|محقق|تحقيق","publisher":"الناشر|ناشر",
              "edition":"الطبعة|نوبت چاپ|چاپ","year":"سنة الطبع|سال نشر|سال چاپ|تاريخ نشر|تاریخ نشر"}
    data = {}
    for field, names in labels.items():
        m = re.search(r'^[ \t]*(?:'+names+r')[ \t]*[:：][ \t]*([^\n]+)',card,re.M)
        data[field] = m[1].strip() if m else ""
    languages = re.findall(r'زبان\s*[:：]\s*([^\n]+)',card)
    if len(languages)!=1 or normalize(data["language"])!="عربي":
        data["language"] = ""
    return data


def verify(row, fetch):
    eid,title,name,count = row
    if non_arabic_title(title):
        return "filter",None
    card = fetch(f"{eid}/1/")
    info = metadata(card)
    if not info["language"]:
        return "language",None
    if any(t in normalize(name+" "+info["author"]) for t in ("الغزالي","ابو حامد غزالي","الجويني","عبد الملك جويني","ابن تيميه","ابن القيم","الرازي الفخر","الفخر الرازي","الاشعري ابو الحسن")):
        return "other",None
    parts = [v for v in volumes(card) if v > 0]
    if len(parts)!=count or len(parts)>=1000 or not 0<eid<300000:
        return "metadata",None
    detail = []
    for i,volume in enumerate(parts,1):
        raw = card if volume==1 else fetch(f"{eid}/{volume}/")
        end = last_page(raw,eid,volume)
        action = re.search(r'action="/%d/%d/(\d+)"'%(eid,volume),raw)
        if not action:
            return "metadata",None
        start = int(action[1])+1
        if start >= end:
            return "metadata",None
        detail.append(dict(source="eshia",eshia_id=eid,vol_index=i,volume=volume,
                           first=start,index_page=end,pages=end-start,sid=-(eid*1000+i)))
    for num in range(detail[0]["first"],detail[0]["index_page"]):
        sample = parse_page(fetch(f"{eid}/{parts[0]}/{num}"))[0]
        if len(re.findall('[ء-ي]',sample))<30:
            continue
        if FA.search(sample) or re.search(r'[a-zA-Z]',sample):
            return "sample",None
        info.update(sample_page=num,source="eshia",eshia_id=eid,title=title,
                    author=name or info["author"],volumes=detail)
        if not info["author"]:
            return "metadata",None
        return "accepted",info
    return "sample",None


class VolumeLoader:
    def __init__(self, cache, channels=28):
        self.cache = Path(cache)
        self.pool = EshiaKeepAlivePool(channels)
        self.executor = futures.ThreadPoolExecutor(channels)

    def close(self):
        self.executor.shutdown(wait=True)
        self.pool.close()

    def load(self, sid, label, stop):
        if stop.is_set():
            raise InterruptedError("cancelled")
        import sqlite3
        import zstandard
        from abl_worker import atomic_write
        from contextlib import closing
        db = (self.cache.parent / "bridge.db").resolve().as_uri()+"?mode=ro"
        with closing(sqlite3.connect(db,uri=True)) as con:
            row = con.execute("SELECT raw_json,page_count FROM work_volumes WHERE sid=?", (sid,)).fetchone()
        if not row:
            raise ValueError("Unknown volume")
        v, size = json.loads(row[0]),row[1]
        eid, vol = v["eshia_id"], v["volume"]
        if v["source"]!="eshia" or -(eid*1000+v["vol_index"]) != sid:
            raise ValueError("Invalid volume identity")
        path = self.cache / "book" / (str(sid)+".sbin.zst")
        if path.exists():
            try:
                data = json.loads(zstandard.ZstdDecompressor().decompress(path.read_bytes()))
                if data["volume"] == v and len(data["pages"]) == size:
                    return label,data["pages"],data["toc"]
            except (ValueError,KeyError,zstandard.ZstdError):
                pass
        def read(n):
            raw = self.pool.get(f"/{eid}/{vol}/{n}",stop)
            if not re.search(r'action="/%d/%d/%d"'%(eid,vol,n),raw):
                raise ValueError("Unexpected page number %d" % n)
            if n == v["index_page"]:
                return parse_toc(raw,eid,vol)
            body,foot = parse_page(raw)
            return n,n,str(n),body,foot
        # The last link on the site is the index, separate from the numbered text.
        toc = read(v["index_page"])
        final = v["index_page"]-1
        if not toc:
            raise ValueError("Missing fehresttable for {}/{}".format(eid,vol))
        pages=[]
        for start in range(v["first"],final+1,112):
            if stop.is_set():
                raise InterruptedError()
            pages.extend(self.executor.map(read,range(start,min(final+1,start+112))))
        if not pages or not any(p[3] or p[4] for p in pages):
            raise ValueError("Empty book")
        payload = json.dumps(dict(volume=v,pages=pages,toc=toc),ensure_ascii=False).encode()
        atomic_write(path,zstandard.ZstdCompressor(level=3,write_checksum=True).compress(payload))
        return label,pages,toc


def _index_metadata(home, records, authors):
    from abl_sharded_worker import _start_worker_jvm, _build_exact_shamela_wrapper
    import jpype
    if not jpype.isJVMStarted():
        _start_worker_jvm(home)
    j = jpype.JClass
    analyzer = _build_exact_shamela_wrapper(jpype)
    doc = lambda cls: j("org.apache.lucene.document."+cls)
    field_type = doc("FieldType")
    field = doc("Field")
    def ft(stored, tokenized):
        t = field_type()
        options = j("org.apache.lucene.index.IndexOptions")
        t.setIndexOptions(options.DOCS_AND_FREQS_AND_POSITIONS if tokenized else options.DOCS)
        t.setStored(stored)
        t.setTokenized(tokenized)
        t.setOmitNorms(True)
        t.freeze()
        return t
    idtype, bodytype, hinttype = ft(True,False),ft(False,True),ft(True,True)
    for name in ("author","s_author","book","s_book"):
        path = home / "database" / "store" / name
        directory = j("org.apache.lucene.store.FSDirectory").open(j("java.nio.file.Paths").get(str(path)))
        config = j("org.apache.lucene.index.IndexWriterConfig")(analyzer)
        writer = j("org.apache.lucene.index.IndexWriter")(directory, config)
        try:
            for key, value in (authors if name.endswith("author") else records).items():
                d = doc("Document")()
                d.add(field("id",str(key),idtype))
                def numeric(k,v):
                    d.add(doc("NumericDocValuesField")(k,v))
                def analyzed(k,v):
                    d.add(field(k,v,hinttype if k=="hint" else bodytype))
                    d.add(field("m_"+k,v,bodytype))
                    digits = " ".join(re.findall(r"\d+",v))
                    if digits:
                        d.add(field("n_"+k,digits,bodytype))
                if name=="s_author":
                    d.add(field("author",value,bodytype))
                elif name=="s_book":
                    title,author,aid,card,hint=value
                    d.add(field("single",title,bodytype))
                    d.add(field("double",title+" "+author,bodytype))
                else:
                    numeric("date",99999)
                    if name=="author":
                        numeric("author_id",key)
                        card=value
                    else:
                        title,author,aid,card,hint=value
                        for k,v in [("author",aid),("book",key),("group",key),("group_order",1)]:
                            numeric(k,v)
                        analyzed("hint",hint)
                    analyzed("body",card)
                    d.add(doc("StoredField")("body_store",card))
                writer.updateDocument(j("org.apache.lucene.index.Term")("id",str(key)),d)
            writer.commit()
        except BaseException:
            writer.rollback()
            raise
        finally:
            writer.close()
            directory.close()
    analyzer.close()


def _integrate_staged(home, books):
    """Run on a staging copy with Shamela closed. Install only verified works."""
    from abl_worker import atomic_write
    import sqlite3
    from contextlib import closing
    home=Path(home).resolve()
    db=home/"database"
    def dump(value):
        return json.dumps(value,ensure_ascii=False,separators=(",",":"))
    with closing(sqlite3.connect(db/"master.db")) as con, con:
        con.execute("ATTACH DATABASE ? AS bridge",(str(db/"abl"/"bridge.db"),))
        con.execute("BEGIN IMMEDIATE")
        con.execute("INSERT OR IGNORE INTO category VALUES(135,'علم الكلام والمنطق',30)")
        categories=dict(con.execute("SELECT category_id,category_name FROM category"))
        if categories[135]!="علم الكلام والمنطق":
            raise ValueError("Category 135 is occupied")
        titles=Titles(con.execute("SELECT title,authors_text FROM bridge.works UNION SELECT book_name,coalesce(author_name,'') FROM book LEFT JOIN author ON author_id=main_author"))
        existing=dict(con.execute("SELECT author_name,author_id FROM author WHERE author_id<500000"))
        aid_next=max([199999]+list(existing.values()))+1
        order=con.execute("SELECT MAX(source_order) FROM bridge.works").fetchone()[0]
        records,authors={},{}
        for data in books:
            eid=data["eshia_id"]
            bid=200000+eid
            title,author,category=data["title"],data["author"],data["category"]
            if not (0<eid<300000 and normalize(data["language"])=="عربي" and data["sample_page"]
                    and data["source"]=="eshia" and not non_arabic_title(title)):
                raise ValueError(title)
            if category != CATEGORIES[data["section"]] or not 0 <= data["section"] < len(SECTIONS):
                raise ValueError("Unapproved section")
            if titles.reason(title,author):
                raise ValueError("Duplicate "+title)
            titles.add(title,author)
            if author not in existing:
                if aid_next>=500000:
                    raise ValueError("Author ID overflow")
                existing[author]=aid_next
                authors[aid_next]=author
                con.execute("INSERT INTO author VALUES(?,?,99999,'',1)",(aid_next,author))
                aid_next+=1
            aid=existing[author]
            parts=data["volumes"]
            count=len(parts)
            label="مجلد واحد" if count==1 else str(count)+" مجلدات"
            pages=sum(v["pages"] for v in parts)
            order+=1
            meta=dump(dict(data,volumes_count=count,source_order=order))
            con.execute("INSERT INTO book VALUES(?,?,?,1,99999,?,?,1,?,0,1,0,0,0,NULL,NULL,0,NULL,NULL,?,NULL,1,1,0)",
                        (bid,title,category,str(aid),aid,bid,meta))
            con.execute("INSERT INTO author_book(author_id,book_id) VALUES(?,?)",(aid,bid))
            con.execute("INSERT INTO bridge.works VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,0,0,0,?,?)",
                        (bid,parts[0]["sid"],title,author,"",data["editor"],data["edition"],
                         data["publisher"],data["year"],categories[category],count,label,pages,order,meta))
            for i,v in enumerate(parts,1):
                if (v["sid"]!=-(eid*1000+i) or v["pages"]<1 or v["vol_index"]!=i
                        or v["eshia_id"]!=eid or v["source"]!="eshia"
                        or v["index_page"]-v["first"]!=v["pages"]):
                    raise ValueError(v)
                con.execute("INSERT INTO bridge.work_volumes VALUES(?,?,?,?,?,0,'',0,0,'',?)",
                            (bid,i,v["sid"],str(v["volume"]),v["pages"],dump(v)))
            info=[("الكتاب",title),("المؤلف",author),("المحقق",data["editor"]),("الناشر",data["publisher"]),
                  ("الطبعة",data["edition"]),("سنة الطبع",data["year"]),("التصنيف",categories[category]),
                  ("المجلدات",label),("عدد الصفحات",pages),("المصدر","مدرسة الفقاهة"),("الحالة","متاح للتنزيل")]
            card="\n".join(k+": "+str(v) for k,v in info if v)
            records[bid]=(title,author,aid,card," • ".join(filter(None,(data["edition"],label))))
        if records:
            _index_metadata(home,records,authors)
        con.commit()
        if con.execute("PRAGMA bridge.foreign_key_check").fetchall():
            raise ValueError("Unlinked volumes")
        con.execute("PRAGMA bridge.wal_checkpoint(TRUNCATE)")
        catalogue=json.loads((db/"catalogue.json").read_text(encoding="utf-8-sig"))
        for name,table in [("books","book"),("authors","author")]:
            rows=list(con.execute(f"SELECT {table}_id,{table}_name FROM {table} WHERE {table}_id<500000 ORDER BY 1"))
            catalogue[name]=rows
            catalogue[name+"_count"]=len(rows)
            catalogue[name+"_sum"]=sum(r[0] for r in rows)
        atomic_write(db/"catalogue.json",(dump(catalogue)+"\n").encode())
        counts={t+"s":con.execute("SELECT COUNT(*) FROM "+t).fetchone()[0] for t in ["author","book"]}
        atomic_write(db/"abl"/"index.json",dump(dict(counts,complete=True)).encode())
        versions=con.execute("SELECT book_id,major_ondisk,minor_ondisk FROM book WHERE major_ondisk>0 ORDER BY book_id")
        atomic_write(db/"book_versions.jsonl","".join(dump(r)+"\n" for r in versions).encode())
    return len(records),len(authors)


def integrate(home, books, before_swap=None):
    """Offline only. Recover interrupted directory swaps before any application opens."""
    from contextlib import closing
    import sqlite3
    import shutil
    from abl_sharded_worker import _start_worker_jvm
    import jpype
    root = Path(home).resolve()
    live, stage, previous = root/"database", root/".eshia-stage", root/".eshia-previous"
    if previous.exists() and not live.exists():
        previous.rename(live)
    if not live.is_dir():
        raise FileNotFoundError(live)
    if any(p.is_symlink() or p.is_junction() for p in (live, stage, previous)):
        raise ValueError("Unexpected database link")
    if any(f.stat().st_size for f in live.rglob("*-wal")):
        raise ValueError("Checkpoint the offline copy before import")
    with closing(sqlite3.connect((live/"abl/bridge.db").as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        batch = []
        for item in books:
            eid = item["eshia_id"]
            row = db.execute("SELECT meta_json FROM works WHERE bid=?", (200000+eid,)).fetchone()
            if row:
                meta = json.loads(row[0])
                if any(meta.get(k)!=item.get(k) for k in ("source","eshia_id","title","author","volumes")):
                    raise ValueError("Book ID collision")
                continue
            batch.append(item)
    if not batch:
        return 0,0
    if previous.exists():
        raise FileExistsError("Archive the previous backup before a new import")
    if stage.exists():
        raise FileExistsError("Inspect incomplete staging directory first")
    if not jpype.isJVMStarted():
        _start_worker_jvm(root)
    stage.mkdir()
    try:
        shutil.copytree(live,stage/"database")
        counts = _integrate_staged(stage,batch)
        for p in ("master.db","abl/bridge.db"):
            with closing(sqlite3.connect((stage/"database"/p).as_uri()+"?mode=ro",uri=True)) as db:
                if db.execute("PRAGMA integrity_check").fetchall()!=[("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
                    raise ValueError("Staging integrity error")
        live.rename(previous)
        try:
            if before_swap:
                before_swap()
            (stage/"database").rename(live)
        except BaseException:
            if not live.exists():
                previous.rename(live)
            raise
        return counts
    finally:
        if stage.is_dir():
            shutil.rmtree(stage)
