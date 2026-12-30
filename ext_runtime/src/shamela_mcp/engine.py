import os,threading
from pathlib import Path
from typing import Any
from contextlib import contextmanager
from .security import read_db,local,check,Fault
from .readiness import BookReadinessResolver
class ShamelaReadOnlyEngine:
    """Thread-safe, lock-free read-only bridge to Shamela SQLite + Lucene 10.6.1."""

    def __init__(self, shamela_home: Path):
        self.home = shamela_home.resolve()
        self.db_dir = self.home / "database"
        self.master_db = self.db_dir / "master.db"
        self.ext_db = self.db_dir / "user" / "custom_books_ext.db"
        self.store_page_dir = self.db_dir / "store" / "page"
        self.store_title_dir = self.db_dir / "store" / "title"

        self._jvm_lock = threading.RLock()
        self._local = threading.local()
        self._jvm_started = False
        self._page_dir_java = None
        self._title_dir_java = None
        self._page_reader = None
        self._title_reader = None
        self._shamela_analyzer = None
        self._morph_analyzer = None


        self.bridge=self.db_dir/'abl/bridge.db'
        self.resolver=BookReadinessResolver(self)
        self.warming=False
    def book_db(self,bid):
        return read_db(self.home,self._book_db_path(bid),'page','id page part')
    def layers(self):
        return read_db(self.home,self.ext_db,'layer1_sources','book_uid shamela_book_id sync_state')
    def _find_jvm_and_lucene(self) -> tuple[Path, Path]:
        jre_root = self.home / "app" / "win" / "64" / "jre"
        subdirs = sorted([d for d in jre_root.iterdir() if d.is_dir() and d.name.isdigit()], key=lambda p: int(p.name))
        if not subdirs:
            raise RuntimeError(f"لم يتم العثور على بيئة JRE داخل {jre_root}")
        jvm_dll = subdirs[-1] / "bin" / "server" / "jvm.dll"

        luc_root = self.home / "app" / "lucene"
        l_subdirs = sorted([d for d in luc_root.iterdir() if d.is_dir() and d.name.isdigit()], key=lambda p: int(p.name))
        if not l_subdirs:
            raise RuntimeError(f"لم يتم العثور على مكتبات Lucene داخل {luc_root}")
        return jvm_dll, l_subdirs[-1]

    def _ensure_jvm(self) -> None:
        import jpype
        with self._jvm_lock:
            if not self._jvm_started:
                if not jpype.isJVMStarted():
                    jvm_dll, luc_dir = self._find_jvm_and_lucene()
                    jre_bin = str(jvm_dll.parent.parent)
                    os.environ["PATH"] = jre_bin + os.pathsep + os.environ.get("PATH", "")
                    jpype.startJVM(
                        str(jvm_dll),
                        "--add-modules=jdk.incubator.vector",
                        "-Xmx512m",
                        classpath=[str(luc_dir / "*")],
                        convertStrings=True,
                    )

                # Build exact Shamela CustomAnalyzer (letter tokenizer + exact char filters)
                JMap = jpype.JClass("java.util.HashMap")
                JList = jpype.JClass("java.util.LinkedHashSet")
                CustomAnalyzer = jpype.JClass("ws.shamela.CustomAnalyzer")
                MorphologyAnalyzer = jpype.JClass("ws.shamela.MorphologyAnalyzer")

                def jmap(d: dict[str, str]):
                    m = JMap()
                    for k, v in d.items():
                        m.put(k, v)
                    return m

                basic_dict = {
                    k: ""
                    for k in (
                        "ـ", "ﷺ", "ﷻ", "\ufd40", "\ufd4f", "\ufdff", "\ufd4a", "\ufd44", "\ufd43",
                        "\ufd45", "\ufd42", "\ufd41", "\ufdfe", "\ufd4e", "\ufd47", "\ufd4d",
                        "\ufd48", "\ufd49", "\ufd4c", "﷽", "\ufd4b", "\ufdcf", "\ufd46",
                    )
                }
                basic_dict.update({"گ": "ك", "پ": "ب", "چ": "ج"})
                basic_list = JList()
                basic_list.add(jmap(basic_dict))

                # Full Shamela char filters (diacritics=False, hamza=False)
                cf = JList()
                cf.add(jmap(basic_dict))
                cf.add(jmap({k: "" for k in ("َ", "ً", "ُ", "ٌ", "ِ", "ٍ", "ْ", "ّ")}))
                cf.add(jmap({"ٱ": "ا", "آ": "ا", "أ": "ا", "إ": "ا", "ى": "ي", "ؤ": "و", "ة": "ه"}))
                cf.add(jmap({"ءا": "ء", "يء": "ئ"}))
                cf.add(
                    jmap({
                        "ئو": "وو", "ءو": "وو", "رحمان": "رحمن", "سماوات": "سموات",
                        "مائه": "مئه", "مائت": "مئت", "سماعيل": "سمعيل", "براهام": "براهيم",
                        "اسحاق": "اسحق", "هاذا": "هذا", "هاذين": "هذين", "هاؤلاء": "هؤلاء",
                        "اولائك": "اولئك",
                    })
                )
                cf.add(jmap({"ئ": "ي", "داوود": "داود", "طاووس": "طاوس"}))
                cf.add(jmap({"سفراين": "سفرايين"}))

                syn_list = JList()
                syn_list.add(jmap({"بن": "ابن"}))

                self._shamela_analyzer = CustomAnalyzer("letter", cf, syn_list)
                # Read-only MorphologyAnalyzer (stemStore=None -> zero lock on service/roots.lock!)
                self._morph_analyzer = MorphologyAnalyzer(basic_list, None, True)
                self._jvm_started = True


            for kind in ('page','title'):
                try:self.refresh(kind)
                except Exception:
                    self.release(kind)
                    if kind=='page':raise Fault('INDEX_MISSING') from None
    def release(self,kind):
        for name,fn in [('_'+kind+'_reader','decRef'),('_'+kind+'_dir_java','close')]:
            obj=getattr(self,name)
            setattr(self,name,None)
            if obj is not None:getattr(obj,fn)()
    def refresh(self,kind):
        import jpype
        path=local(self.home,getattr(self,'store_'+kind+'_dir'))
        if not path.is_dir():
            self.release(kind)
            check(kind!='page','INDEX_MISSING')
            return
        R=jpype.JClass('org.apache.lucene.index.DirectoryReader')
        reader=getattr(self,'_'+kind+'_reader')
        if reader is None:
            directory=jpype.JClass('org.apache.lucene.store.FSDirectory').open(jpype.JClass('java.nio.file.Paths').get(str(path)))
            try:new=R.open(directory)
            except BaseException:
                directory.close();raise
            setattr(self,'_'+kind+'_dir_java',directory)
        else:
            new=R.openIfChanged(reader)
        if new is not None:
            setattr(self,'_'+kind+'_reader',new)
            if reader is not None:reader.decRef()
    @contextmanager
    def snapshot(self):
        owned=[]
        try:
            with self._jvm_lock:
                self.warming=True
                try:self._ensure_jvm()
                finally:self.warming=False
                pair=self._page_reader,self._title_reader
                for r in pair:
                    if r is not None:r.incRef();owned.append(r)
            yield pair
        finally:
            for r in reversed(owned):r.decRef()
    def close(self):
        """Release owned readers and file handles after the transport has stopped."""
        with self._jvm_lock:
            for reader in (self._page_reader, self._title_reader):
                if reader is not None:
                    reader.decRef()
            for obj in (self._page_dir_java, self._title_dir_java, self._shamela_analyzer, self._morph_analyzer):
                if obj is not None:
                    obj.close()
            self._page_reader = self._title_reader = None
            self._page_dir_java = self._title_dir_java = None
            self._shamela_analyzer = self._morph_analyzer = None
            self._jvm_started = False

    def tokenize(self, text: str, morphological: bool = False) -> list[str]:
        import jpype
        analyzer = self._morph_analyzer if morphological else self._shamela_analyzer
        CharTermAttribute = jpype.JClass("org.apache.lucene.analysis.tokenattributes.CharTermAttribute")
        stream = analyzer.tokenStream("m_body" if morphological else "body", text)
        tokens: list[str] = []
        try:
            attr = stream.addAttribute(CharTermAttribute.class_)
            stream.reset()
            while stream.incrementToken():
                t = str(attr.toString()).strip()
                if t:
                    tokens.append(t)
            stream.end()
        finally:
            stream.close()
        return tokens

    def _book_db_path(self, book_id: int) -> Path:
        folder = str(int(book_id) % 1000).zfill(3)
        return self.db_dir / "book" / folder / f"{int(book_id)}.db"

    def _fetch_lucene_doc_by_id(self, reader, doc_id_str: str) -> dict[str, str]:
        if reader is None:
            return {}
        import jpype
        IndexSearcher = jpype.JClass("org.apache.lucene.search.IndexSearcher")
        TermQuery = jpype.JClass("org.apache.lucene.search.TermQuery")
        Term = jpype.JClass("org.apache.lucene.index.Term")
        searcher = IndexSearcher(reader)
        top = searcher.search(TermQuery(Term("id", doc_id_str)), 1)
        if top.scoreDocs.length == 0:
            return {}
        doc = searcher.storedFields().document(top.scoreDocs[0].doc)
        return {
            "id": str(doc.get("id") or ""),
            "body": str(doc.get("body") or ""),
            "foot": str(doc.get("foot") or ""),
            "parent": str(doc.get("parent") or ""),
        }

