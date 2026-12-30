# -*- coding: utf-8 -*-
"""Ultra-Fast Multi-Threaded Native Shamela v4 Lucene 10.6.1 Indexer,
Batch Committer, Multi-Volume PDF Linker & Safe Disk Eviction Engine (v3.0).

Compatible with Shamela's embedded Python 3.7 + JPype JVM runtime.
"""
from __future__ import print_function

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import struct
import threading
import time
import traceback
import uuid

from shamela_ext import shamela_sync
from shamela_ext.catalog_guard import CUSTOM_ID_FLOOR

_DIGITS_RUN_RE = re.compile(r"\d+")
_FAST_STAGING_MAGIC = b"SHM3"
_DOC_CLEAR_FIELDS = (
    "body", "foot", "comment",
    "m_body", "m_foot", "m_comment",
    "n_body", "n_foot", "n_comment",
    "parent",
)


def get_db_root():
    return Path(shamela_sync.get_shamela_home()) / "database"


def get_bridge_db_path():
    return get_db_root() / "abl" / "bridge.db"


def get_worker_python_and_script():
    home = Path(shamela_sync.get_shamela_home())
    py = home / "ext_runtime" / "python" / "python.exe"
    script = home / "ext_runtime" / "src" / "abl_worker.py"
    return str(py), str(script)


def get_sharded_worker_python_and_script():
    home = Path(shamela_sync.get_shamela_home())
    py = home / "ext_runtime" / "python" / "python.exe"
    script = home / "ext_runtime" / "src" / "abl_sharded_worker.py"
    return str(py), str(script)


def _atomic_write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".{}.tmp-{}".format(path.name, uuid.uuid4().hex))
    data = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    try:
        with open(str(tmp), "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            try:
                os.remove(str(tmp))
            except OSError:
                pass


def _read_json(path):
    with open(str(path), "rb") as f:
        return json.loads(f.read().decode("utf-8-sig"))


def read_fast_staging_bin(bin_path):
    """Read compact binary staging file (.sbin) written by abl_worker.py in <1ms.
    Returns (pages, titles) where:
      pages  = [(pno, body, foot), ...]
      titles = [(tid, parent, title), ...]
    """
    with open(str(bin_path), "rb") as f:
        raw = f.read()
    if len(raw) < 16:
        raise RuntimeError("ملف التجهيز الثنائي غير مكتمل")
    magic, version, num_pages, num_toc = struct.unpack_from("<4sIII", raw, 0)
    if magic != _FAST_STAGING_MAGIC or version != 1:
        raise RuntimeError("صيغة ملف التجهيز الثنائي غير صالحة")

    mv = memoryview(raw)
    pos = 16
    _unpack = struct.unpack_from

    pages = []
    append_p = pages.append
    for _ in range(num_pages):
        pno, blen, flen = _unpack("<III", mv, pos)
        pos += 12
        if blen:
            body = bytes(mv[pos : pos + blen]).decode("utf-8")
            pos += blen
        else:
            body = ""
        if flen:
            foot = bytes(mv[pos : pos + flen]).decode("utf-8")
            pos += flen
        else:
            foot = ""
        append_p((pno, body, foot))

    titles = []
    append_t = titles.append
    for _ in range(num_toc):
        tid, gpar, tlen = _unpack("<III", mv, pos)
        pos += 12
        if tlen:
            t_txt = bytes(mv[pos : pos + tlen]).decode("utf-8")
            pos += tlen
        else:
            t_txt = ""
        append_t((tid, gpar, t_txt))

    return pages, titles


def get_counts_summary():
    """Return (total_works, installed_works, pending_works, total_volumes)."""
    bpath = get_bridge_db_path()
    if not bpath.is_file():
        return (0, 0, 0, 0)
    uri = bpath.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=10.0)
    try:
        row = con.execute(
            "SELECT COUNT(*), COALESCE(SUM(CASE WHEN installed > 0 THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(volumes_count), 0) FROM works"
        ).fetchone()
        total = int(row[0] or 0)
        inst = int(row[1] or 0)
        vols = int(row[2] or 0)
        return (total, inst, max(0, total - inst), vols)
    finally:
        con.close()


def get_installed_abl_book_ids():
    """Return sorted list of all installed downloadable ABL book IDs (< CUSTOM_ID_FLOOR)."""
    bpath = get_bridge_db_path()
    if not bpath.is_file():
        return []
    uri = bpath.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=10.0)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(works)")}
        if "pdf_installed" in cols:
            q = "SELECT bid FROM works WHERE (installed > 0 OR pdf_installed > 0) AND bid < ? ORDER BY bid"
        else:
            q = "SELECT bid FROM works WHERE installed > 0 AND bid < ? ORDER BY bid"
        return [int(r[0]) for r in con.execute(q, (CUSTOM_ID_FLOOR,)).fetchall()]
    finally:
        con.close()


def _format_work_biblio_card(wrow):
    (
        title,
        authors_txt,
        era_txt,
        researchers_txt,
        edition_txt,
        publisher_txt,
        print_year,
        category_txt,
        vols_lbl,
        total_pages,
        installed,
    ) = wrow[:11]
    pdf_inst = int(wrow[11] or 0) if len(wrow) > 11 else 0
    status_str = "منصّب في المكتبة (مع PDF)" if (installed and pdf_inst) else (
        "منصّب في المكتبة" if installed else "متاح للتنزيل"
    )
    fields = [
        ("الكتاب", title),
        ("المؤلف", authors_txt),
        ("الوفاة أو العصر", era_txt),
        ("المحقق", researchers_txt),
        ("الطبعة", edition_txt),
        ("المجلدات / الأجزاء", vols_lbl),
        ("التصنيف", category_txt),
        ("الناشر", publisher_txt),
        ("سنة الطبع", print_year),
        ("عدد الصفحات", total_pages if total_pages else ""),
        ("الحالة", status_str),
    ]
    lines = ["{}: {}".format(k, v) for k, v in fields if v and str(v).strip() and str(v).strip() != "—"]
    hint_parts = [x for x in (edition_txt, vols_lbl) if x and str(x).strip()]
    return "\n".join(lines), " • ".join(hint_parts)


def _prefetch_sorters_and_installed(db_root, bids=None):
    """Fetch sorter dicts from master.db and installed flags from bridge.db in two fast read-only queries."""
    sorters = {}
    installed_set = set()
    mpath = db_root / "master.db"
    if mpath.is_file():
        with closing(sqlite3.connect(mpath.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as mcon:
            if bids:
                for i in range(0, len(bids), 400):
                    chunk = [int(b) for b in bids[i : i + 400]]
                    ph = ",".join("?" for _ in chunk)
                    for r in mcon.execute(
                        "SELECT book_id, book_date, main_author, book_up, group_id, group_order "
                        "FROM book WHERE book_id IN ({})".format(ph),
                        chunk,
                    ):
                        sorters[int(r[0])] = {
                            "date": int(r[1] if r[1] is not None else 99999),
                            "author": int(r[2] if r[2] is not None else 0),
                            "book_up": int(r[3] or 0),
                            "group": int(r[4] or 0),
                            "group_order": int(r[5] or 0),
                        }
            else:
                for r in mcon.execute(
                    "SELECT book_id, book_date, main_author, book_up, group_id, group_order FROM book"
                ):
                    sorters[int(r[0])] = {
                        "date": int(r[1] if r[1] is not None else 99999),
                        "author": int(r[2] if r[2] is not None else 0),
                        "book_up": int(r[3] or 0),
                        "group": int(r[4] or 0),
                        "group_order": int(r[5] or 0),
                    }

    bpath = db_root / "abl" / "bridge.db"
    if bpath.is_file():
        with closing(sqlite3.connect(bpath.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as bcon:
            for (bid_val,) in bcon.execute("SELECT bid FROM works WHERE installed > 0"):
                installed_set.add(int(bid_val))

    return sorters, installed_set


def _make_thread_book_doc(engine, bid, sorter):
    """Build a thread-local LuceneDocument 100% identical to engine.Book._getDoc()
    without touching CoreDb SQLite from worker threads.
    """
    Field = engine.Field
    FieldType = engine.FieldType
    doc = engine.LuceneDocument()
    doc.add(Field("id", FieldType.ID, "").field())
    doc.add(Field("book_key", FieldType.KEY, str(bid)).field())
    doc.add(Field("date", FieldType.ORD, int(sorter["date"])).field())
    doc.add(Field("author", FieldType.ORD, int(sorter["author"])).field())
    if sorter.get("book_up"):
        doc.add(Field("book_up", FieldType.ORD, int(sorter["book_up"])).field())
    if sorter.get("group"):
        doc.add(Field("group", FieldType.ORD, int(sorter["group"])).field())
    if sorter.get("group_order"):
        doc.add(Field("group_order", FieldType.ORD, int(sorter["group_order"])).field())
    doc.add(Field("book", FieldType.ORD, int(bid)).field())
    doc.add(Field("page", FieldType.ORD, 0).field())
    return doc


def _download_writer():
    """Load once per download session. Older embedded JPype can use BookLengths as before."""
    try:
        import jpype
        helper = Path(shamela_sync.get_shamela_home()) / "ext_runtime" / "src" / "shamela-fast.jar"
        if helper.is_file():
            jpype.addClassPath(str(helper))
            return jpype.JClass("shamela.download.SinglePass")
    except Exception:
        # Only class loading can fall back. Never retry after adding a document.
        return None


def fast_index_book_into_lucene(bid, pages, titles, delete_existing=False, sorter=None,
                                page_writer=None, title_writer=None, download_writer=None):
    """Thread-safe high-speed indexer directly into Shamela's native Lucene 10.6.1 writers.

    - Uses thread-local engine.Field + per-call LuceneDocument (100% thread-safe across 8+ threads).
    - Uses addDocument() directly instead of updateDocument() (after scopeQuery delete only if delete_existing=True).
    - Produces 100% byte-identical fields & BookLengths to engine.Book.updatePage / updateTitle.
    """
    import engine

    bid = int(bid)
    if page_writer is None:
        page_writer = engine.Index.writer("page")
    if title_writer is None:
        title_writer = engine.Index.writer("title")

    if delete_existing:
        q = engine.ConstantScoreQuery(engine.scopeQuery([bid]))
        page_writer.deleteDocuments(q)
        title_writer.deleteDocuments(q)

    Field = engine.Field
    FieldType = engine.FieldType
    BookLengths = getattr(engine, "BookLengths", None)
    single_pass = download_writer if BookLengths else None
    page_analyzer = page_writer.getAnalyzer() if BookLengths else None
    title_analyzer = title_writer.getAnalyzer() if BookLengths else None

    if sorter is None:
        lbook = engine.Book(bid)
        doc = lbook._getDoc()
    else:
        doc = _make_thread_book_doc(engine, bid, sorter)

    bid_prefix = "{}-".format(bid)
    _findall_digits = _DIGITS_RUN_RE.findall
    _ID = FieldType.ID
    _ORD = FieldType.ORD
    _TEXT = FieldType.TEXT
    _ANALYSE = FieldType.ANALYSE
    _KEY = FieldType.KEY
    _remove = doc.removeField
    _add = doc.add
    _add_page_doc = page_writer.addDocument
    _add_title_doc = title_writer.addDocument

    first_doc = True
    for pno, body, foot in pages:
        if not first_doc:
            for fname in _DOC_CLEAR_FIELDS:
                _remove(fname)
        else:
            first_doc = False

        pno_int = int(pno)
        doc_id = bid_prefix + str(pno_int)
        b_txt = body if body else ("" if foot else " ")
        f_txt = foot if foot else ""

        Field("id", _ID, doc_id).field()
        Field("page", _ORD, pno_int).field()

        if b_txt:
            _add(Field("body", _TEXT, b_txt).field())
            _add(Field("m_body", _ANALYSE, b_txt).field())
            nums = _findall_digits(b_txt)
            if nums:
                _add(Field("n_body", _ANALYSE, " ".join(nums)).field())

        if f_txt:
            _add(Field("foot", _TEXT, f_txt).field())
            _add(Field("m_foot", _ANALYSE, f_txt).field())
            fnums = _findall_digits(f_txt)
            if fnums:
                _add(Field("n_foot", _ANALYSE, " ".join(fnums)).field())

        if single_pass:
            single_pass.write(page_writer, doc, True)
        else:
            if BookLengths:
                BookLengths.add(doc, page_analyzer, True)
            _add_page_doc(doc)

    for tid, tparent, ttitle in titles:
        if not ttitle:
            continue
        if not first_doc:
            for fname in _DOC_CLEAR_FIELDS:
                _remove(fname)
        else:
            first_doc = False

        tid_int = int(tid)
        tdoc_id = bid_prefix + str(tid_int)
        t_str = str(ttitle)

        Field("id", _ID, tdoc_id).field()
        Field("page", _ORD, tid_int).field()
        _add(Field("body", _TEXT, t_str).field())
        _add(Field("m_body", _ANALYSE, t_str).field())
        tnums = _findall_digits(t_str)
        if tnums:
            _add(Field("n_body", _ANALYSE, " ".join(tnums)).field())
        _add(Field("parent", _KEY, str(int(tparent or 0))).field())

        if single_pass:
            single_pass.write(title_writer, doc, False)
        else:
            if BookLengths:
                BookLengths.add(doc, title_analyzer, False)
            _add_title_doc(doc)


def _commit_lucene_indexes(names):
    import engine
    names = list(names)
    if len(names) <= 1:
        for idx_name in names:
            engine.Index.commit(idx_name)
        return
    # Commit independent Lucene stores (e.g. 'page' and 'title') concurrently to halve fsync wall-time!
    with ThreadPoolExecutor(max_workers=len(names), thread_name_prefix="shamela-commit") as cex:
        futs = [cex.submit(engine.Index.commit, idx_name) for idx_name in names]
        for f in futs:
            f.result()


def _sanitize_pdf_part_attr(part_label, fallback_idx):
    """Ensure part attribute in `filename.pdf|part` never triggers `#version` or `fAlias` parsing in CoreDb.pdfFiles."""
    s = str(part_label or fallback_idx).strip().replace("|", "-")
    if not s or s[0] in ("#", "f"):
        s = "جزء " + s if s else str(fallback_idx)
    return s


def _build_pdf_links_and_targets(bid, volumes_count, pdf_items):
    """Build Shamela-native `pdf_links` JSON and map each staged PDF to its exact filename."""
    if not pdf_items:
        return None, {}

    total_size = sum(int(item.get("size") or 0) for item in pdf_items)
    files_spec = []
    basename_map = {}

    if int(volumes_count or 1) <= 1 and len(pdf_items) == 1:
        fname = "{}.pdf".format(int(bid))
        files_spec.append(fname)
        basename_map[fname.lower()] = pdf_items[0]["staging_path"]
    else:
        for item in pdf_items:
            v_idx = int(item["vol_index"])
            p_lbl = _sanitize_pdf_part_attr(item.get("part_label"), v_idx)
            fname = "{}.pdf".format(v_idx)
            files_spec.append("{}|{}".format(fname, p_lbl))
            basename_map[fname.lower()] = item["staging_path"]

    links_json = json.dumps({"files": files_spec, "size": total_size}, ensure_ascii=False)
    return links_json, basename_map


def _place_linked_pdfs_on_disk(core, bid, basename_map):
    """Move/copy staged PDF files atomically to the exact paths returned by CoreDb.pdfFiles(bid)."""
    if not basename_map:
        return False
    entries = core.pdfFiles(int(bid)) or []
    if not entries:
        return False

    placed_all = True
    for entry in entries:
        dst_file = entry.get("file") if isinstance(entry, dict) else None
        if not dst_file:
            placed_all = False
            continue
        bname = os.path.basename(dst_file).lower()
        src_staged = basename_map.get(bname)
        if not src_staged or not os.path.isfile(src_staged):
            if os.path.isfile(dst_file):
                continue
            placed_all = False
            continue
        os.makedirs(os.path.dirname(dst_file), exist_ok=True)
        tmp_dst = "{}.tmp-{}".format(dst_file, uuid.uuid4().hex)
        try:
            try:
                os.replace(src_staged, tmp_dst)
            except OSError:
                shutil.copyfile(src_staged, tmp_dst)
            os.replace(tmp_dst, dst_file)
        finally:
            if os.path.isfile(tmp_dst):
                try:
                    os.remove(tmp_dst)
                except OSError:
                    pass
    return placed_all


def build_initial_lucene_catalog(progress_cb=None, stop_fn=None):
    """Index all authors, unified book metadata, pre-installed Ahlulbayt books, and personal OCR books."""
    import engine

    db_root = get_db_root()
    idx_cfg = db_root / "abl" / "index.json"
    if not idx_cfg.is_file():
        return True
    state = _read_json(idx_cfg)
    if state.get("complete"):
        return True

    if stop_fn is None:
        stop_fn = lambda: False

    with shamela_sync._SYNC_LOCK:
        m_uri = (db_root / "master.db").resolve().as_uri() + "?mode=ro"
        b_uri = (db_root / "abl" / "bridge.db").resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(m_uri, uri=True, timeout=30)) as mcon, \
                closing(sqlite3.connect(b_uri, uri=True, timeout=30)) as bcon:
            authors = mcon.execute(
                "SELECT author_id, author_name, death_number, death_text FROM author ORDER BY author_id"
            ).fetchall()
            books = mcon.execute(
                "SELECT book_id, book_name, book_date, main_author, major_ondisk, group_order, meta_data "
                "FROM book ORDER BY book_id"
            ).fetchall()
            author_names = {int(r[0]): (r[1] or "") for r in authors}
            w_cols = {r[1] for r in bcon.execute("PRAGMA table_info(works)")}
            pdf_col_expr = "pdf_installed" if "pdf_installed" in w_cols else "0"
            works_map = {
                int(r[0]): r[1:]
                for r in bcon.execute(
                    "SELECT bid, title, authors_text, era_text, researchers_text, edition_text, "
                    "publisher_text, print_year, category_text, volumes_label, total_pages, installed, "
                    "{} FROM works".format(pdf_col_expr)
                )
            }

        importer = engine.Importer
        total_steps = len(authors) + len(books)
        done_authors = int(state.get("authors") or 0)
        done_books = int(state.get("books") or 0)

        for start in range(done_authors, len(authors), 1000):
            if stop_fn():
                return False
            batch = authors[start : start + 1000]
            for aid, aname, dnum, dtxt in batch:
                importer.addAuthor({
                    "id": int(aid),
                    "name": aname or "مؤلف غير محدد",
                    "date": int(dnum or 99999),
                    "biography": dtxt or aname or "",
                })
            importer.commitAuthors()
            state["authors"] = start + len(batch)
            _atomic_write_json(idx_cfg, state)
            if progress_cb:
                progress_cb(state["authors"], total_steps)

        staging_dir = db_root / "abl" / "staging"
        ext_db = db_root / "user" / "custom_books_ext.db"

        for start in range(done_books, len(books), 1000):
            if stop_fn():
                return False
            batch = books[start : start + 1000]
            ondisk_items = []
            for bid, bname, bdate, main_aid, on_disk, gorder, meta_raw in batch:
                bid = int(bid)
                aname = author_names.get(int(main_aid or 0), "")
                biblio = "{}\n{}".format(bname, aname).strip()
                hint = ""
                if bid in works_map:
                    wrow = works_map[bid]
                    aname = wrow[1] or aname
                    biblio, hint = _format_work_biblio_card(wrow)
                importer.addBook(
                    {
                        "id": bid,
                        "name": bname,
                        "author_names": aname,
                        "bibliography": biblio,
                        "hint": hint,
                        "date": int(bdate or 99999),
                        "author": int(main_aid or 0),
                        "book_up": 0,
                        "group": bid,
                        "group_order": int(gorder or 1),
                    },
                    False,
                )
                if int(on_disk or 0) > 0:
                    ondisk_items.append((bid, meta_raw or ""))
            importer.commitBookMeta()

            completed_stages = []
            indexed_any_pages = False
            for bid, meta_raw in ondisk_items:
                st_bin = staging_dir / "{}.sbin".format(bid)
                st_db = staging_dir / "{}.db".format(bid)
                pages = []
                titles = []
                if st_bin.is_file():
                    pages, titles = read_fast_staging_bin(st_bin)
                    completed_stages.append(st_bin)
                elif st_db.is_file():
                    scon = sqlite3.connect(st_db.resolve().as_uri() + "?mode=ro", uri=True)
                    try:
                        pages = scon.execute("SELECT n, body, foot FROM pages ORDER BY n").fetchall()
                        titles = scon.execute("SELECT id, parent, title FROM toc ORDER BY id").fetchall()
                    finally:
                        scon.close()
                    completed_stages.append(st_db)
                elif ext_db.is_file():
                    try:
                        uid = json.loads(meta_raw).get("book_uid")
                    except Exception:
                        uid = None
                    if uid:
                        lcon = sqlite3.connect(ext_db.resolve().as_uri() + "?mode=ro", uri=True)
                        try:
                            pages = lcon.execute(
                                "SELECT page_no, rendered_body, rendered_foot FROM layer4_rendered_pages "
                                "WHERE book_uid = ? ORDER BY page_no",
                                (uid,),
                            ).fetchall()
                            titles = lcon.execute(
                                "SELECT entry_order, parent_order, title_text FROM book_toc_entries "
                                "WHERE book_uid = ? ORDER BY entry_order",
                                (uid,),
                            ).fetchall()
                        finally:
                            lcon.close()

                if pages:
                    fast_index_book_into_lucene(bid, pages, titles, delete_existing=False)
                    indexed_any_pages = True

            if indexed_any_pages:
                _commit_lucene_indexes(("page", "title"))

            state["books"] = start + len(batch)
            _atomic_write_json(idx_cfg, state)
            for stage in completed_stages:
                try:
                    stage.unlink()
                except OSError:
                    traceback.print_exc()
            if progress_cb:
                progress_cb(len(authors) + state["books"], total_steps)

        state["complete"] = True
        _atomic_write_json(idx_cfg, state)
        return True


def _load_staging_pages_and_toc(bid, st_path, book_sqlite):
    """Read (pages, titles, total_pages) from either ultra-fast .sbin or legacy .db staging file."""
    st_path = Path(st_path)
    if not st_path.is_file():
        raise RuntimeError("ملف التجهيز المرحلي للكتاب غير موجود: {}".format(st_path))
    if not Path(book_sqlite).is_file():
        raise RuntimeError("قاعدة صفحات الكتاب غير موجودة: {}".format(book_sqlite))

    if st_path.suffix.lower() == ".sbin":
        pages, titles = read_fast_staging_bin(st_path)
        if not pages:
            raise RuntimeError("ملف التجهيز المرحلي فارغ")
        return pages, titles, len(pages)

    with closing(sqlite3.connect(st_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as scon:
        if scon.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
            raise RuntimeError("تلف في قاعدة التجهيز المرحلي")
        total, first, last = scon.execute("SELECT count(*), min(n), max(n) FROM pages").fetchone()
        with closing(sqlite3.connect(Path(book_sqlite).resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as pcon:
            expected = pcon.execute("SELECT count(*), min(id), max(id) FROM page").fetchone()
        if not total or first != 1 or last != total or expected != (total, first, last):
            raise RuntimeError("عدم تطابق صفحات الكتاب مع ملف التجهيز")
        pages = scon.execute("SELECT n, body, foot FROM pages ORDER BY n").fetchall()
        titles = scon.execute("SELECT id, parent, title FROM toc ORDER BY id").fetchall()
        return pages, titles, int(total)


class BatchInstallSession(object):
    """Ultra-High-Speed Multi-Threaded Atomic Batch Committer (v3.0).

    - Runs up to 8 concurrent Lucene indexing worker threads inside Shamela's JVM
      (JPype releases GIL during Java addDocument + AlKhalil analysis + BookLengths).
    - Boosts IndexWriter RAMBufferSizeMB (128 MB per writer) during multi-book batches
      and cleanly restores original RAM buffer settings on close().
    - Commits micro-batches atomically (Lucene + master.db + bridge.db + book_versions.jsonl)
      with zero orphan pages and 100% crash/pause safety.
    """

    def __init__(
        self,
        batch_size=80,
        max_interval_sec=18.0,
        index_workers=None,
        on_book_committed=None,
        on_book_indexed=None,
        on_book_failed=None,
        target_bids=None,
    ):
        self.batch_size = max(1, int(batch_size))
        self.max_interval_sec = float(max_interval_sec)
        self.on_book_committed = on_book_committed
        self.on_book_indexed = on_book_indexed
        self.on_book_failed = on_book_failed

        cpu_cnt = os.cpu_count() or 4
        if index_workers is None:
            self.index_workers = min(10, max(4, cpu_cnt - 2))
        else:
            self.index_workers = max(1, int(index_workers))

        self._lock = threading.Lock()
        self._pending = []
        self._in_flight = []
        self._last_flush_ts = time.monotonic()
        self._pool = None
        self._orig_ram_mb = {}
        self._bulk_mode = False
        self._page_writer = None
        self._title_writer = None

        # Pre-fetch sorter metadata & installed status ONCE for the whole batch
        self._sorters, self._installed_set = _prefetch_sorters_and_installed(
            get_db_root(), bids=target_bids
        )

    def _ensure_writers_and_pool(self):
        import engine
        if self._page_writer is None:
            self._download_writer = _download_writer()
            self._page_writer = engine.Index.writer("page")
        if self._title_writer is None:
            self._title_writer = engine.Index.writer("title")
        if self.batch_size > 1 and not self._bulk_mode:
            self._enter_bulk_ram_mode()
        if self._pool is None and self.index_workers > 1 and self.batch_size > 1:
            self._pool = ThreadPoolExecutor(
                max_workers=self.index_workers, thread_name_prefix="shamela-idx"
            )

    def _enter_bulk_ram_mode(self):
        try:
            for name, writer, target_mb in (
                ("page", self._page_writer, 128.0),
                ("title", self._title_writer, 128.0),
            ):
                if writer is not None:
                    cfg = writer.getConfig()
                    orig = float(cfg.getRAMBufferSizeMB())
                    self._orig_ram_mb[name] = (writer, orig)
                    if orig < target_mb:
                        cfg.setRAMBufferSizeMB(target_mb)
            self._bulk_mode = True
        except Exception:
            traceback.print_exc()

    def _restore_ram_mode(self):
        if not self._orig_ram_mb:
            return
        for _name, (writer, orig) in list(self._orig_ram_mb.items()):
            try:
                writer.getConfig().setRAMBufferSizeMB(orig)
            except Exception:
                pass
        self._orig_ram_mb.clear()
        self._bulk_mode = False

    def _index_one_worker(self, ev):
        import dirs

        bid = int(ev["bid"])
        title = ev.get("title") or ""
        st_path = Path(ev["staging_db"])
        book_sqlite = Path(dirs.bookPath(bid))

        pages, titles, total_pages = _load_staging_pages_and_toc(bid, st_path, book_sqlite)
        was_installed = bid in self._installed_set
        sorter = self._sorters.get(bid)

        fast_index_book_into_lucene(
            bid,
            pages,
            titles,
            delete_existing=was_installed,
            sorter=sorter,
            page_writer=self._page_writer,
            title_writer=self._title_writer,
            download_writer=self._download_writer,
        )
        self._installed_set.add(bid)

        item = {
            "kind": "full",
            "bid": bid,
            "title": title,
            "total_pages": int(total_pages),
            "staging_db": st_path,
            "sids": [int(x) for x in (ev.get("sids") or [])],
            "volumes_count": int(ev.get("volumes_count") or 1),
            "pdfs": list(ev.get("pdfs") or []),
        }
        if self.on_book_indexed is not None:
            try:
                self.on_book_indexed(bid, title, int(total_pages))
            except Exception:
                pass
        return item

    def _drain_completed_futures(self, wait_all=False):
        """Collect completed indexing futures into self._pending without holding locks during wait."""
        if not self._in_flight:
            return
        still_running = []
        for fut, bid, title in self._in_flight:
            if wait_all or fut.done():
                try:
                    item = fut.result()
                    if item is not None:
                        self._pending.append(item)
                except Exception as exc:
                    err_s = str(exc)
                    if self.on_book_failed is not None:
                        self.on_book_failed(bid, title, err_s)
                    else:
                        traceback.print_exc()
            else:
                still_running.append((fut, bid, title))
        self._in_flight = still_running

    def stage_book_ready(self, ev, flush_immediately=False):
        """Submit a downloaded book for parallel Lucene indexing; flush atomically at batch boundaries."""
        self._ensure_writers_and_pool()
        bid = int(ev["bid"])
        title = ev.get("title") or ""

        if flush_immediately or self._pool is None:
            item = self._index_one_worker(ev)
            self._pending.append(item)
            if flush_immediately:
                self.flush()
            return

        # Backpressure: keep at most batch_size * 2 books in flight to bound RAM cleanly
        while len(self._in_flight) >= max(self.index_workers * 3, self.batch_size):
            self._drain_completed_futures(wait_all=False)
            if len(self._in_flight) >= max(self.index_workers * 3, self.batch_size):
                time.sleep(0.01)

        fut = self._pool.submit(self._index_one_worker, ev)
        self._in_flight.append((fut, bid, title))
        self._drain_completed_futures(wait_all=False)

        now = time.monotonic()
        if len(self._pending) >= self.batch_size or (
            len(self._pending) >= 12 and (now - self._last_flush_ts) >= self.max_interval_sec
        ):
            self.flush()

    def stage_pdf_only_ready(self, ev, flush_immediately=False):
        """Queue PDF-only attachment for an already-installed text book."""
        bid = int(ev["bid"])
        self._pending.append({
            "kind": "pdf_only",
            "bid": bid,
            "title": ev.get("title") or "",
            "total_pages": 0,
            "staging_db": None,
            "sids": [],
            "volumes_count": int(ev.get("volumes_count") or 1),
            "pdfs": list(ev.get("pdfs") or []),
        })
        now = time.monotonic()
        if flush_immediately or len(self._pending) >= self.batch_size or (now - self._last_flush_ts) >= self.max_interval_sec:
            self.flush()

    def flush(self):
        # Wait for all currently in-flight indexing tasks so Lucene commit & DB commit stay 100% atomic!
        self._drain_completed_futures(wait_all=True)
        if not self._pending:
            return []

        import across
        import cache
        import dbmanager
        import engine
        import masterdb
        import pagetextcache

        batch = list(self._pending)
        self._pending = []
        self._last_flush_ts = time.monotonic()

        has_full_books = any(item["kind"] == "full" for item in batch)
        bpath = get_bridge_db_path()
        if not bpath.is_file():
            raise FileNotFoundError(str(bpath))

        committed_items = []
        with shamela_sync._SYNC_LOCK:
            # 1. Durable Lucene commit for all buffered page & title documents in this batch
            if has_full_books:
                _commit_lucene_indexes(("page", "title"))

            # 2. Single atomic SQLite transaction updating master.db & bridge.db + placing PDFs
            core = dbmanager.CoreDb()
            pdf_placements = []
            meta_updates = []

            with masterdb.safeJournal(core.db):
                core.cur.execute("PRAGMA busy_timeout = 15000")
                core.cur.execute("ATTACH DATABASE ? AS abl_install", (str(bpath),))
                try:
                    w_cols = {r[1] for r in core.cur.execute("PRAGMA abl_install.table_info(works)")}
                    has_pdf_inst_col = "pdf_installed" in w_cols
                    core.cur.execute("PRAGMA abl_install.journal_mode = WAL").fetchone()
                    core.cur.execute("PRAGMA abl_install.synchronous = NORMAL")
                    core.cur.execute("BEGIN IMMEDIATE")

                    for item in batch:
                        bid = item["bid"]
                        pdfs = item["pdfs"]
                        vols_cnt = item["volumes_count"]
                        links_json, bmap = _build_pdf_links_and_targets(bid, vols_cnt, pdfs)

                        if item["kind"] == "full":
                            t_pages = item["total_pages"]
                            if has_pdf_inst_col:
                                if links_json:
                                    core.cur.execute(
                                        "UPDATE abl_install.works SET installed = 1, pdf_installed = 1, total_pages = ? WHERE bid = ?",
                                        (t_pages, bid),
                                    )
                                else:
                                    core.cur.execute(
                                        "UPDATE abl_install.works SET installed = 1, total_pages = ? WHERE bid = ?",
                                        (t_pages, bid),
                                    )
                            else:
                                core.cur.execute(
                                    "UPDATE abl_install.works SET installed = 1, total_pages = ? WHERE bid = ?",
                                    (t_pages, bid),
                                )

                            if links_json:
                                core.cur.execute(
                                    "UPDATE main.book SET major_ondisk = 1, minor_ondisk = 0, "
                                    "pdf_links = ?, pdf_online = 1, pdf_ondisk = 1 WHERE book_id = ?",
                                    (links_json, bid),
                                )
                            else:
                                core.cur.execute(
                                    "UPDATE main.book SET major_ondisk = 1, minor_ondisk = 0 WHERE book_id = ?",
                                    (bid,),
                                )
                        else:
                            if links_json:
                                if has_pdf_inst_col:
                                    core.cur.execute(
                                        "UPDATE abl_install.works SET pdf_installed = 1 WHERE bid = ?",
                                        (bid,),
                                    )
                                core.cur.execute(
                                    "UPDATE main.book SET pdf_links = ?, pdf_online = 1, pdf_ondisk = 1 WHERE book_id = ?",
                                    (links_json, bid),
                                )

                        pdf_col_sel = "pdf_installed" if has_pdf_inst_col else "0"
                        wrow = core.cur.execute(
                            "SELECT title, authors_text, era_text, researchers_text, edition_text, publisher_text, "
                            "print_year, category_text, volumes_label, total_pages, installed, {} "
                            "FROM abl_install.works WHERE bid = ?".format(pdf_col_sel),
                            (bid,),
                        ).fetchone()
                        mrow = core.cur.execute(
                            "SELECT book_name, book_date, main_author, group_order FROM main.book WHERE book_id = ?",
                            (bid,),
                        ).fetchone()
                        if not mrow or not wrow:
                            raise ValueError("لم يتم العثور على الكتاب {} في الفهرسين".format(bid))

                        if bmap:
                            pdf_placements.append((bid, bmap))
                        meta_updates.append((bid, mrow, wrow))
                        item["resolved_pages"] = int(wrow[9] or item["total_pages"] or 0)
                        item["pdf_attached"] = bool(bmap)

                    core.db.commit()
                except BaseException:
                    if core.db.in_transaction:
                        core.db.rollback()
                    raise
                finally:
                    core.cur.execute("DETACH DATABASE abl_install")

            # 3. Place PDF files into Shamela's exact CoreDb.pdfFiles(bid) paths
            if pdf_placements:
                for bid, bmap in pdf_placements:
                    _place_linked_pdfs_on_disk(core, bid, bmap)
                try:
                    across.Across.pdf_files_epoch = getattr(across.Across, "pdf_files_epoch", 0) + 1
                except Exception:
                    pass

            # 4. Write book_versions.jsonl ONCE for the whole batch
            if has_full_books:
                dbmanager._book_versions_dirty = True
                core.writeBookVersions(False)

            # 5. Update book metadata card in Lucene (book & s_book) and commit once for the batch
            for bid, mrow, wrow in meta_updates:
                biblio, hint = _format_work_biblio_card(wrow)
                engine.Importer.addBook(
                    {
                        "id": bid,
                        "name": mrow[0],
                        "author_names": wrow[1] or "",
                        "bibliography": biblio,
                        "hint": hint,
                        "date": int(mrow[1] or 99999),
                        "author": int(mrow[2] or 0),
                        "book_up": 0,
                        "group": bid,
                        "group_order": int(mrow[3] or 1),
                    },
                    False,
                )
            engine.Importer.commitBookMeta()

            # 6. Evict stale cache entries for committed books
            for item in batch:
                bid = item["bid"]
                for _c in (
                    pagetextcache.page_text_cache,
                    cache.BookCache,
                    getattr(cache, "Hints", None),
                    getattr(cache, "PdfSize", None),
                ):
                    if _c is not None:
                        if hasattr(_c, "pop"):
                            try:
                                _c.pop(bid, None)
                            except Exception:
                                pass
                        elif hasattr(_c, "clear"):
                            try:
                                _c.clear()
                            except Exception:
                                pass

        # 7. Clean temporary staging files (.sbin/.db), zstd caches, and staging PDF folders
        db_root = get_db_root()
        cache_book_dir = db_root / "abl" / "cache" / "book"
        staging_pdf_root = db_root / "abl" / "staging" / "pdf"

        for item in batch:
            bid = item["bid"]
            st_p = item.get("staging_db")
            if st_p is not None and Path(st_p).is_file():
                try:
                    os.remove(str(st_p))
                except OSError:
                    pass
            for sid in item.get("sids") or []:
                cp = cache_book_dir / "{}.zstd".format(int(sid))
                if cp.is_file():
                    try:
                        os.remove(str(cp))
                    except OSError:
                        pass
            spdf_dir = staging_pdf_root / str(bid)
            if spdf_dir.is_dir():
                shutil.rmtree(str(spdf_dir), ignore_errors=True)

            committed_items.append(item)
            if self.on_book_committed is not None:
                self.on_book_committed(
                    bid,
                    item["title"],
                    int(item.get("resolved_pages") or 0),
                    bool(item.get("pdf_attached")),
                )

        return committed_items

    def close(self):
        try:
            self.flush()
        finally:
            if self._pool is not None:
                try:
                    self._pool.shutdown(wait=True)
                except Exception:
                    pass
                self._pool = None
            self._restore_ram_mode()

    def merge_wave_shards(self, wave_ev):
        """Merge pre-indexed Lucene shard directories from abl_sharded_worker.py into Shamela's
        native `page` & `title` IndexWriters in parallel via `IndexWriter.addIndexes()`, then
        commit Lucene + master.db + bridge.db + book_versions.jsonl atomically in one shot.
        """
        import across
        import cache
        import dbmanager
        import engine
        import jpype
        import masterdb
        import pagetextcache

        items = list(wave_ev.get("items") or [])
        page_dirs = [d for d in (wave_ev.get("page_dirs") or []) if d and os.path.isdir(d)]
        title_dirs = [d for d in (wave_ev.get("title_dirs") or []) if d and os.path.isdir(d)]
        wave_dir = wave_ev.get("wave_dir") or ""
        if not items:
            if wave_dir and os.path.isdir(wave_dir):
                shutil.rmtree(wave_dir, ignore_errors=True)
            return []

        bpath = get_bridge_db_path()
        if not bpath.is_file():
            raise FileNotFoundError(str(bpath))

        FSDirectory = jpype.JClass("org.apache.lucene.store.FSDirectory")
        Directory = jpype.JClass("org.apache.lucene.store.Directory")
        Paths = jpype.JClass("java.nio.file.Paths")

        has_full_books = any(it.get("kind") == "full" for it in items)
        reinstall_bids = [int(it["bid"]) for it in items if it.get("kind") == "full" and it.get("was_installed")]

        committed_items = []
        with shamela_sync._SYNC_LOCK:
            if has_full_books:
                if not page_dirs or not title_dirs or len(page_dirs) != len(wave_ev.get("page_dirs", [])) or len(title_dirs) != len(wave_ev.get("title_dirs", [])):
                    raise IOError("تعذر العثور على جميع شرائح الصفحات والعناوين")
                page_writer = engine.Index.writer("page")
                title_writer = engine.Index.writer("title")

                # Remove old docs only if any book in this wave was previously installed
                if reinstall_bids:
                    q = engine.ConstantScoreQuery(engine.scopeQuery(reinstall_bids))
                    page_writer.deleteDocuments(q)
                    title_writer.deleteDocuments(q)

                def _merge_and_commit(idx_name, writer, dir_list):
                    if not dir_list:
                        return
                    opened = [FSDirectory.open(Paths.get(str(p))) for p in dir_list]
                    try:
                        writer.addIndexes(jpype.JArray(Directory)(opened))
                    finally:
                        for d_obj in opened:
                            try:
                                d_obj.close()
                            except Exception:
                                pass
                    engine.Index.commit(idx_name)

                # Merge & commit `page` and `title` concurrently on 2 threads!
                with ThreadPoolExecutor(max_workers=2, thread_name_prefix="shamela-merge") as mex:
                    fp = mex.submit(_merge_and_commit, "page", page_writer, page_dirs)
                    ft = mex.submit(_merge_and_commit, "title", title_writer, title_dirs)
                    fp.result()
                    ft.result()

            # Single atomic SQLite transaction updating master.db & bridge.db
            core = dbmanager.CoreDb()
            pdf_placements = []
            meta_updates = []

            with masterdb.safeJournal(core.db):
                core.cur.execute("PRAGMA busy_timeout = 15000")
                core.cur.execute("ATTACH DATABASE ? AS abl_install", (str(bpath),))
                try:
                    w_cols = {r[1] for r in core.cur.execute("PRAGMA abl_install.table_info(works)")}
                    has_pdf_inst_col = "pdf_installed" in w_cols
                    core.cur.execute("PRAGMA abl_install.journal_mode = WAL").fetchone()
                    core.cur.execute("PRAGMA abl_install.synchronous = NORMAL")
                    core.cur.execute("BEGIN IMMEDIATE")

                    for item in items:
                        bid = int(item["bid"])
                        pdfs = list(item.get("pdfs") or [])
                        vols_cnt = int(item.get("volumes_count") or 1)
                        links_json, bmap = _build_pdf_links_and_targets(bid, vols_cnt, pdfs)

                        if item.get("kind") == "full":
                            t_pages = int(item.get("total_pages") or 0)
                            if has_pdf_inst_col:
                                if links_json:
                                    core.cur.execute(
                                        "UPDATE abl_install.works SET installed = 1, pdf_installed = 1, total_pages = ? WHERE bid = ?",
                                        (t_pages, bid),
                                    )
                                else:
                                    core.cur.execute(
                                        "UPDATE abl_install.works SET installed = 1, total_pages = ? WHERE bid = ?",
                                        (t_pages, bid),
                                    )
                            else:
                                core.cur.execute(
                                    "UPDATE abl_install.works SET installed = 1, total_pages = ? WHERE bid = ?",
                                    (t_pages, bid),
                                )
                            if links_json:
                                core.cur.execute(
                                    "UPDATE main.book SET major_ondisk = 1, minor_ondisk = 0, "
                                    "pdf_links = ?, pdf_online = 1, pdf_ondisk = 1 WHERE book_id = ?",
                                    (links_json, bid),
                                )
                            else:
                                core.cur.execute(
                                    "UPDATE main.book SET major_ondisk = 1, minor_ondisk = 0 WHERE book_id = ?",
                                    (bid,),
                                )
                        else:
                            if links_json:
                                if has_pdf_inst_col:
                                    core.cur.execute(
                                        "UPDATE abl_install.works SET pdf_installed = 1 WHERE bid = ?",
                                        (bid,),
                                    )
                                core.cur.execute(
                                    "UPDATE main.book SET pdf_links = ?, pdf_online = 1, pdf_ondisk = 1 WHERE book_id = ?",
                                    (links_json, bid),
                                )

                        pdf_col_sel = "pdf_installed" if has_pdf_inst_col else "0"
                        wrow = core.cur.execute(
                            "SELECT title, authors_text, era_text, researchers_text, edition_text, publisher_text, "
                            "print_year, category_text, volumes_label, total_pages, installed, {} "
                            "FROM abl_install.works WHERE bid = ?".format(pdf_col_sel),
                            (bid,),
                        ).fetchone()
                        mrow = core.cur.execute(
                            "SELECT book_name, book_date, main_author, group_order FROM main.book WHERE book_id = ?",
                            (bid,),
                        ).fetchone()
                        if mrow and wrow:
                            if bmap:
                                pdf_placements.append((bid, bmap))
                            meta_updates.append((bid, mrow, wrow))
                            item["resolved_pages"] = int(wrow[9] or item.get("total_pages") or 0)
                            item["pdf_attached"] = bool(bmap)

                    core.db.commit()
                except BaseException:
                    if core.db.in_transaction:
                        core.db.rollback()
                    raise
                finally:
                    core.cur.execute("DETACH DATABASE abl_install")

            if pdf_placements:
                for bid, bmap in pdf_placements:
                    _place_linked_pdfs_on_disk(core, bid, bmap)
                try:
                    across.Across.pdf_files_epoch = getattr(across.Across, "pdf_files_epoch", 0) + 1
                except Exception:
                    pass

            if has_full_books:
                dbmanager._book_versions_dirty = True
                core.writeBookVersions(False)

            for bid, mrow, wrow in meta_updates:
                biblio, hint = _format_work_biblio_card(wrow)
                engine.Importer.addBook(
                    {
                        "id": bid,
                        "name": mrow[0],
                        "author_names": wrow[1] or "",
                        "bibliography": biblio,
                        "hint": hint,
                        "date": int(mrow[1] or 99999),
                        "author": int(mrow[2] or 0),
                        "book_up": 0,
                        "group": bid,
                        "group_order": int(mrow[3] or 1),
                    },
                    False,
                )
            engine.Importer.commitBookMeta()

            for item in items:
                bid = int(item["bid"])
                for _c in (
                    pagetextcache.page_text_cache,
                    cache.BookCache,
                    getattr(cache, "Hints", None),
                    getattr(cache, "PdfSize", None),
                ):
                    if _c is not None and hasattr(_c, "pop"):
                        try:
                            _c.pop(bid, None)
                        except Exception:
                            pass

        # Clean temporary wave shard dir & staging PDF dirs
        if wave_dir and os.path.isdir(wave_dir):
            shutil.rmtree(wave_dir, ignore_errors=True)
        staging_pdf_root = get_db_root() / "abl" / "staging" / "pdf"
        for item in items:
            bid = int(item["bid"])
            spdf = staging_pdf_root / str(bid)
            if spdf.is_dir():
                shutil.rmtree(str(spdf), ignore_errors=True)
            committed_items.append(item)
            if self.on_book_committed is not None:
                self.on_book_committed(
                    bid,
                    item.get("title") or "",
                    int(item.get("resolved_pages") or item.get("total_pages") or 0),
                    bool(item.get("pdf_attached")),
                )

        return committed_items


def finalize_downloaded_work(bid, staging_db_path, sids=None, pdfs=None, volumes_count=1, refresh_ui=False):
    """Single-book convenience wrapper around BatchInstallSession."""
    sess = BatchInstallSession(batch_size=1, target_bids=[int(bid)])
    try:
        sess.stage_book_ready(
            {
                "bid": int(bid),
                "title": "",
                "staging_db": str(staging_db_path),
                "sids": list(sids or []),
                "volumes_count": int(volumes_count or 1),
                "pdfs": list(pdfs or []),
            },
            flush_immediately=True,
        )
        committed = sess.flush()
    finally:
        sess.close()
    if refresh_ui:
        shamela_sync.refresh_shamela_ui_caches()
    if committed:
        return int(committed[0].get("resolved_pages") or 0)
    bpath = get_bridge_db_path()
    with closing(sqlite3.connect(bpath.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as con:
        r = con.execute("SELECT total_pages FROM works WHERE bid = ?", (int(bid),)).fetchone()
        return int(r[0] or 0) if r else 0


# ==============================================================================
# Safe Disk Eviction (Delete from disk while keeping catalog entry re-downloadable)
# ==============================================================================

def _dir_size_bytes(path):
    total = 0
    if not os.path.isdir(str(path)):
        return 0
    for root, _dirs, files in os.walk(str(path)):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(root, fn))
            except OSError:
                pass
    return total


def _close_cached_book_handles(bids):
    """Close any open SQLite BookDb handles cached in dbmanager for the given book IDs."""
    bid_set = set(int(b) for b in bids)
    try:
        import dbmanager
        book_dbs = getattr(dbmanager, "_book_dbs", None)
        if book_dbs is not None and hasattr(book_dbs, "_instances"):
            with book_dbs._lock:
                for key, inst in list(book_dbs._instances.items()):
                    b_id = key[1] if isinstance(key, tuple) and len(key) >= 2 else key
                    if b_id in bid_set:
                        try:
                            db_obj = getattr(inst, "db", None)
                            if db_obj is not None:
                                db_obj.close()
                        except Exception:
                            pass
                        book_dbs._instances.pop(key, None)
        # Also release thread-local cached connections if present
        tconns = getattr(dbmanager, "_thread_connections", None)
        if tconns is not None:
            for attr in list(vars(tconns).keys()):
                val = getattr(tconns, attr, None)
                if isinstance(val, dict):
                    for bid in list(bid_set):
                        obj = val.pop(bid, None)
                        if obj is not None:
                            try:
                                if hasattr(obj, "db"):
                                    obj.db.close()
                                elif hasattr(obj, "close"):
                                    obj.close()
                            except Exception:
                                pass
    except Exception:
        traceback.print_exc()


def _prune_empty_dirs_up_to(start_dir, stop_root):
    cur = Path(start_dir)
    stop = Path(stop_root).resolve()
    while True:
        try:
            if cur.resolve() == stop or not cur.is_dir():
                break
            if any(cur.iterdir()):
                break
            cur.rmdir()
            cur = cur.parent
        except OSError:
            break


def evict_downloaded_books_from_disk(bids, compact_index=True, progress_cb=None):
    """Delete downloaded book files, PDFs, and Lucene page/title docs from disk to reclaim space
    while preserving 100% of catalog metadata in master.db & bridge.db so every book can be
    re-downloaded later.

    NEVER touches custom personal user books (book_id >= CUSTOM_ID_FLOOR).
    Returns dict: {'evicted_count': int, 'evicted_bids': list[int], 'freed_bytes': int}.
    """
    import across
    import cache
    import dbmanager
    import dirs
    import engine
    import masterdb
    import pagetextcache

    raw_bids = sorted({int(b) for b in (bids or []) if int(b) < CUSTOM_ID_FLOOR})
    if not raw_bids:
        return {"evicted_count": 0, "evicted_bids": [], "freed_bytes": 0}

    bpath = get_bridge_db_path()
    if not bpath.is_file():
        return {"evicted_count": 0, "evicted_bids": [], "freed_bytes": 0}

    # Filter strictly to books that exist in bridge.db
    with closing(sqlite3.connect(bpath.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as bcon:
        valid_bids = []
        for i in range(0, len(raw_bids), 400):
            chunk = raw_bids[i : i + 400]
            ph = ",".join("?" for _ in chunk)
            rows = bcon.execute("SELECT bid FROM works WHERE bid IN ({})".format(ph), chunk).fetchall()
            valid_bids.extend(int(r[0]) for r in rows)
    valid_bids = sorted(set(valid_bids))
    if not valid_bids:
        return {"evicted_count": 0, "evicted_bids": [], "freed_bytes": 0}

    db_root = get_db_root()
    store_page_dir = db_root / "store" / "page"
    store_title_dir = db_root / "store" / "title"
    pdf_root = Path(shamela_sync.get_shamela_home()) / "pdf"

    if progress_cb:
        progress_cb(5, "تجهيز إخلاء مساحة {} كتاباً من القرص...".format(len(valid_bids)))

    freed_bytes = 0
    store_before = _dir_size_bytes(store_page_dir) + _dir_size_bytes(store_title_dir)

    with shamela_sync._SYNC_LOCK:
        # 1. Close cached SQLite BookDb handles
        _close_cached_book_handles(valid_bids)

        core = dbmanager.CoreDb()

        # 2. Collect local PDF paths BEFORE resetting pdf_links in master.db
        pdf_files_to_remove = set()
        for bid in valid_bids:
            try:
                for entry in (core.pdfFiles(bid) or []):
                    fpath = entry.get("file") if isinstance(entry, dict) else None
                    if fpath and os.path.isfile(fpath):
                        pdf_files_to_remove.add(fpath)
            except Exception:
                pass

        # 3. Delete page & title documents from Lucene in chunks + compact deleted segments
        if progress_cb:
            progress_cb(25, "حذف نصوص الصفحات والعناوين من فهرس البحث...")

        page_writer = engine.Index.writer("page")
        title_writer = engine.Index.writer("title")
        for i in range(0, len(valid_bids), 400):
            chunk = valid_bids[i : i + 400]
            q = engine.ConstantScoreQuery(engine.scopeQuery(chunk))
            page_writer.deleteDocuments(q)
            title_writer.deleteDocuments(q)

        _commit_lucene_indexes(("page", "title"))

        if compact_index:
            if progress_cb:
                progress_cb(50, "ضغط فهرس البحث واسترداد المساحة الفعلية على القرص...")
            try:
                page_writer.forceMergeDeletes(True)
                title_writer.forceMergeDeletes(True)
                _commit_lucene_indexes(("page", "title"))
                page_writer.deleteUnusedFiles()
                title_writer.deleteUnusedFiles()
            except Exception:
                traceback.print_exc()

        store_after = _dir_size_bytes(store_page_dir) + _dir_size_bytes(store_title_dir)
        if store_before > store_after:
            freed_bytes += (store_before - store_after)

        # 4. Atomically reset on-disk flags in master.db & bridge.db (keeping catalog 100% intact!)
        if progress_cb:
            progress_cb(70, "تحديث حالة الكتب في الفهرس لإتاحة إعادة تنزيلها...")

        meta_updates = []
        with masterdb.safeJournal(core.db):
            core.cur.execute("PRAGMA busy_timeout = 15000")
            core.cur.execute("ATTACH DATABASE ? AS abl_evict", (str(bpath),))
            try:
                w_cols = {r[1] for r in core.cur.execute("PRAGMA abl_evict.table_info(works)")}
                has_pdf_inst = "pdf_installed" in w_cols
                core.cur.execute("PRAGMA abl_evict.journal_mode = WAL").fetchone()
                core.cur.execute("PRAGMA abl_evict.synchronous = NORMAL")
                core.cur.execute("BEGIN IMMEDIATE")

                for i in range(0, len(valid_bids), 400):
                    chunk = valid_bids[i : i + 400]
                    ph = ",".join("?" for _ in chunk)
                    if has_pdf_inst:
                        core.cur.execute(
                            "UPDATE abl_evict.works SET installed = 0, pdf_installed = 0 WHERE bid IN ({})".format(ph),
                            chunk,
                        )
                    else:
                        core.cur.execute(
                            "UPDATE abl_evict.works SET installed = 0 WHERE bid IN ({})".format(ph),
                            chunk,
                        )
                    core.cur.execute(
                        "UPDATE main.book SET major_ondisk = 0, minor_ondisk = 0, "
                        "pdf_ondisk = NULL, pdf_links = NULL WHERE book_id IN ({})".format(ph),
                        chunk,
                    )

                pdf_col_sel = "pdf_installed" if has_pdf_inst else "0"
                for i in range(0, len(valid_bids), 400):
                    chunk = valid_bids[i : i + 400]
                    ph = ",".join("?" for _ in chunk)
                    wmap = {
                        int(r[0]): r[1:]
                        for r in core.cur.execute(
                            "SELECT bid, title, authors_text, era_text, researchers_text, edition_text, "
                            "publisher_text, print_year, category_text, volumes_label, total_pages, installed, {} "
                            "FROM abl_evict.works WHERE bid IN ({})".format(pdf_col_sel, ph),
                            chunk,
                        )
                    }
                    for mrow in core.cur.execute(
                        "SELECT book_id, book_name, book_date, main_author, group_order "
                        "FROM main.book WHERE book_id IN ({})".format(ph),
                        chunk,
                    ):
                        bid_k = int(mrow[0])
                        if bid_k in wmap:
                            meta_updates.append((bid_k, mrow[1:], wmap[bid_k]))

                core.db.commit()
            except BaseException:
                if core.db.in_transaction:
                    core.db.rollback()
                raise
            finally:
                core.cur.execute("DETACH DATABASE abl_evict")

        # 5. Update book_versions.jsonl and Lucene book/s_book metadata cards
        dbmanager._book_versions_dirty = True
        core.writeBookVersions(False)

        if progress_cb:
            progress_cb(85, "تحديث بطاقات الكتب وحذف ملفات القرص...")

        for bid_k, mrow, wrow in meta_updates:
            biblio, hint = _format_work_biblio_card(wrow)
            engine.Importer.addBook(
                {
                    "id": bid_k,
                    "name": mrow[0],
                    "author_names": wrow[1] or "",
                    "bibliography": biblio,
                    "hint": hint,
                    "date": int(mrow[1] or 99999),
                    "author": int(mrow[2] or 0),
                    "book_up": 0,
                    "group": bid_k,
                    "group_order": int(mrow[3] or 1),
                },
                False,
            )
        engine.Importer.commitBookMeta()

        # 6. Delete <bid>.db files (+ sidecars) and downloaded PDFs from disk
        staging_dir = db_root / "abl" / "staging"
        for bid in valid_bids:
            book_p = Path(dirs.bookPath(bid))
            for cand in (
                book_p,
                Path(str(book_p) + "-wal"),
                Path(str(book_p) + "-shm"),
                staging_dir / "{}.sbin".format(bid),
                staging_dir / "{}.db".format(bid),
            ):
                if cand.is_file():
                    try:
                        freed_bytes += cand.stat().st_size
                    except OSError:
                        pass
                    for _retry in range(4):
                        try:
                            os.remove(str(cand))
                            break
                        except OSError:
                            _close_cached_book_handles([bid])
                            time.sleep(0.1)

        for pdf_f in pdf_files_to_remove:
            if os.path.isfile(pdf_f):
                try:
                    freed_bytes += os.path.getsize(pdf_f)
                except OSError:
                    pass
                try:
                    os.remove(pdf_f)
                    _prune_empty_dirs_up_to(os.path.dirname(pdf_f), pdf_root)
                except OSError:
                    pass

        # 7. Clear Shamela caches
        for _c in (
            pagetextcache.page_text_cache,
            cache.BookCache,
            getattr(cache, "Hints", None),
            getattr(cache, "PdfSize", None),
        ):
            if _c is not None and hasattr(_c, "clear"):
                try:
                    _c.clear()
                except Exception:
                    pass
        try:
            across.Across.pdf_files_epoch = getattr(across.Across, "pdf_files_epoch", 0) + 1
        except Exception:
            pass

    if progress_cb:
        progress_cb(100, "اكتمل إخلاء المساحة بنجاح.")

    return {
        "evicted_count": len(valid_bids),
        "evicted_bids": valid_bids,
        "freed_bytes": int(freed_bytes),
    }
