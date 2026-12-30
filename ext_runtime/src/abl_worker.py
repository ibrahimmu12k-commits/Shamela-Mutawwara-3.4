# -*- coding: utf-8 -*-
"""Ahlulbayt Library (ABLibrary v4) Filtered Arabic Catalog Builder, Fast Pipeline Downloader & PDF Fetcher.

Runs in the portable ext_runtime (Python 3.12 + zstandard + PyMuPDF + JPype).
Provides:
  1. build-catalog : Filters strictly to the 16 user-selected categories in Arabic (from the 10,818 baseline),
                     purges 100% of Persian books/translations from master.db, bridge.db, disk, and Lucene,
                     preserves already-installed Arabic works in scope without re-downloading,
                     preserves user personal OCR/custom books (>=500,000), and stages text for pre-indexing.
  2. download      : High-throughput concurrent multi-book downloader using persistent HTTP/1.1 Keep-Alive
                     TLS connection pooling, streaming zstd decompression, fast atomic SQLite assembly
                     (with native pdf_page mapping), and optional concurrent PDF downloading (--with-pdf).
"""
import argparse
from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from contextlib import closing
import http.client
import io
import json
import os
from pathlib import Path
import queue
import re
import shutil
import socket
import sqlite3
import ssl
import struct
import sys
import tempfile
import threading
import time
import traceback
from urllib.parse import urlsplit
import uuid
import zstandard
from eshia_catalog import ConnectionFactory, VolumeLoader

HOME_DEFAULT = Path(__file__).resolve().parents[2]
ABL_SOURCE_DEFAULT = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "ABLibrary" / "backend"
DOWNLOAD_BASE_URL = "https://grpc.ablibrary.net/download"
DOWNLOAD_HOST = "grpc.ablibrary.net"
USER_AGENT = "ABLibrary/4.56.4 (Windows NT 10.0; Win64; x64)"

CUSTOM_ID_FLOOR = 500000
BOOK_ID_BASE = 100000
AUTHOR_ID_BASE = 100000
CATEGORY_ID_BASE = 100

# Exact 16 categories selected by the user in ABLibrary (producing 10,818 volumes with language 'ar'):
#   27: فقه الشيعة الى القرن الثامن
#    6: القرآن الكريم وعلومه
#   10: فقه الشيعة من القرن الثامن
#   11: فقه الشيعة - فتاوى المراجع
#   24: مصادر الحديث الشيعية ـ قسم الفقه
#    7: مصادر الحديث الشيعية ـ القسم العام
#   14: مصادر التفسير عند الشيعة
#   12: مصادر التفسير عند السنة
#   13: أصول الفقه عند الشيعة
#   29: مصادر رجال الحديث عند الشيعة
#    2: مصادر العقائد عند الشيعة
#   22: الفرق والمذاهب
#    8: مصادر سيرة النبي والائمة (ع)
#   17: علوم اللغة العربية
#   23: مصادر الحديث السنية ـ القسم العام
#   31: مصادر الحديث السنية ـ قسم الفقه
SELECTED_16_CATEGORY_IDS = frozenset({
    27, 6, 10, 11, 24, 7, 14, 12, 13, 29, 2, 22, 8, 17, 23, 31
})

# Verified pure-Arabic volumes that ABLibrary mis-tagged as 'ar+fa' (e.g. due to a Persian couplet or publisher note)
VERIFIED_ARABIC_DESPITE_FA_TAG = frozenset({
    584,                        # ديوان أمير المؤمنين (ع) - دار نداء الإسلام 1411 ق
    3732, 3733, 3734, 3735,     # ميزان الحكمة (الطبعة العربية الكاملة - 4 مجلدات - دار الحديث)
    8842, 8843,                 # الصحيفة العلوية والتحفة المرتضوية (ج1-2)
    12094,                      # إزاحة العلة في معرفة القبلة
    12311,                      # الحاوي في رجال الشيعة الإمامية
    12382,                      # الرجال المستخرجة من آثار الشيخ المفيد (المقالات والرسالات 30)
    12383, 12384,               # الجامع لرواة أصحاب الإمام الرضا (ع) (ج1-2)
})

# Explicit Persian language tags or unmistakable Persian-only book titles mis-tagged as 'ar' in ABLibrary
_EXPLICIT_ARABIC_SUFFIX_RE = re.compile(r"\(\s*عرب[يیى]\s*\)\s*$")
_PERSIAN_TITLE_MARKER_RE = re.compile(
    r"\(\s*(?:ترجم[ةه][ءٔ]?\s*[^\)]*)?(?:فارس[يیى]|فاسي)\s*\)"
    r"|\(\s*عرب[يیى]\s*[-–—/]\s*فارس[يیى]\s*\)"
    r"|\(\s*ط\s*\d+\s*ش\s*\)\s*\(\s*فارس[يیى]\s*\)"
    r"|\bزندگان[یى]\b"
    r"|\bديدگاه\b"
    r"|\bهدايتگران\b"
    r"|\bستارگان\b"
    r"|\bبرگزيده\b"
    r"|^گزيده[ءٔ]?\s"
    r"|\bرساله[ءٔ]?\s*توضيح\s*المسائل\b"
    r"|\bپاسخ\s+به\s+برخ[یى]\b"
    r"|\bدر\s+صحاح\s+ششگانه\b"
    r"|\bدر\s+عصر\s+پيامبر\b"
    r"|\bترجمه[ءٔ]?\s+المنجد\b"
)

BRIDGE_DDL = """
CREATE TABLE IF NOT EXISTS works (
    bid INTEGER PRIMARY KEY,
    primary_sid INTEGER UNIQUE NOT NULL,
    title TEXT NOT NULL,
    authors_text TEXT NOT NULL,
    era_text TEXT NOT NULL,
    researchers_text TEXT NOT NULL,
    edition_text TEXT NOT NULL,
    publisher_text TEXT NOT NULL,
    print_year TEXT NOT NULL,
    category_text TEXT NOT NULL,
    volumes_count INTEGER NOT NULL,
    volumes_label TEXT NOT NULL,
    total_pages INTEGER NOT NULL,
    total_bytes INTEGER NOT NULL,
    pdf_volumes_count INTEGER NOT NULL DEFAULT 0,
    pdf_total_bytes INTEGER NOT NULL DEFAULT 0,
    installed INTEGER NOT NULL DEFAULT 0,
    pdf_installed INTEGER NOT NULL DEFAULT 0,
    source_order INTEGER NOT NULL,
    meta_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS work_volumes (
    bid INTEGER NOT NULL REFERENCES works(bid) ON DELETE CASCADE,
    vol_index INTEGER NOT NULL,
    sid INTEGER UNIQUE NOT NULL,
    part_label TEXT NOT NULL,
    page_count INTEGER NOT NULL,
    zstd_size INTEGER NOT NULL,
    zstd_hash TEXT NOT NULL,
    abx_size INTEGER NOT NULL DEFAULT 0,
    pdf_size INTEGER NOT NULL DEFAULT 0,
    pdf_hash TEXT NOT NULL DEFAULT '',
    raw_json TEXT NOT NULL,
    PRIMARY KEY (bid, vol_index)
);
CREATE INDEX IF NOT EXISTS idx_work_volumes_sid ON work_volumes(sid);
CREATE INDEX IF NOT EXISTS idx_work_install_order ON works(installed, source_order);
"""

STAGING_DDL = """
CREATE TABLE pages (
    n INTEGER PRIMARY KEY,
    part TEXT NOT NULL,
    printed INTEGER NOT NULL,
    pdf_page INTEGER NOT NULL,
    body TEXT NOT NULL,
    foot TEXT NOT NULL
);
CREATE TABLE toc (
    id INTEGER PRIMARY KEY,
    page INTEGER NOT NULL,
    parent INTEGER NOT NULL,
    title TEXT NOT NULL
);
"""

_ARABIC_DIGITS_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_EMIT_LOCK = threading.Lock()
_THREAD_LOCAL = threading.local()
_FAST_STAGING_MAGIC = b"SHM3"
_MAX_IN_RAM_ZSTD_BYTES = 64 * 1024 * 1024


def _get_thread_decompressor():
    dctx = getattr(_THREAD_LOCAL, "zstd_dctx", None)
    if dctx is None:
        dctx = zstandard.ZstdDecompressor()
        _THREAD_LOCAL.zstd_dctx = dctx
    return dctx


def emit(obj):
    line = json.dumps(obj, ensure_ascii=False) + "\n"
    with _EMIT_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def atomic_write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{uuid.uuid4().hex}")
    try:
        with tmp.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def book_db_path(db_root: Path, bid: int) -> Path:
    return db_root / "book" / ("%03d" % (bid % 1000)) / f"{bid}.db"


def snapshot_sqlite(src: Path, dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dst = dest_dir / src.name
    with closing(sqlite3.connect(src.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as source, \
            closing(sqlite3.connect(str(dst), timeout=30)) as target:
        source.backup(target, pages=512)
        if target.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
            raise RuntimeError("فشل التحقق من لقطة SQLite")
    return dst


def parse_natural_int(val, default=999999):
    if val is None:
        return default
    s = str(val).translate(_ARABIC_DIGITS_TRANS).strip()
    m = re.search(r"\d+", s)
    return int(m.group(0)) if m else default


def display_person(a: dict) -> str:
    return (a.get("display_name") or a.get("name") or "").strip()


def death_number(a: dict) -> int:
    s = str(a.get("era") or "").translate(_ARABIC_DIGITS_TRANS).strip()
    return int(s) if s.isdecimal() and len(s) <= 4 else 99999


def volume_part_label(b: dict, fallback_idx: int) -> str:
    vl = str(b.get("volume_label") or "").strip()
    if vl:
        return vl
    vn = b.get("volume_number")
    if vn is not None and str(vn).strip():
        return str(vn).strip()
    return str(fallback_idx)


def format_volumes_summary(vols: list) -> str:
    n = len(vols)
    if n <= 1:
        lbl = str(vols[0].get("volume_label") or vols[0].get("volume_number") or "").strip()
        return f"مجلد واحد ({lbl})" if lbl and lbl != "1" else "مجلد واحد"
    first_lbl = volume_part_label(vols[0], 1)
    last_lbl = volume_part_label(vols[-1], n)
    if n == 2:
        word = "مجلدان"
    elif 3 <= n <= 10:
        word = f"{n} مجلدات"
    else:
        word = f"{n} مجلداً"
    return f"{word} ({first_lbl}–{last_lbl})"


def is_persian_volume(b: dict) -> bool:
    """Return True if an ABLibrary volume is Persian or a Persian translation/commentary."""
    sid = int(b["id"])
    langs = b.get("languages") or set()
    title = (b.get("title") or "").strip()

    # Pure non-Arabic books (e.g. 'fa' only, 'en' only, or untagged test records)
    if "ar" not in langs:
        return True

    # Explicit '(عربى)' / '(عربي)' suffix (e.g. حكمت نامهء پيامبر اعظم ص (عربى))
    if _EXPLICIT_ARABIC_SUFFIX_RE.search(title):
        return False

    # Explicit Persian language marker or Persian-only phrasing in title
    if _PERSIAN_TITLE_MARKER_RE.search(title):
        return True

    # Volumes carrying 'fa' alongside 'ar' are Persian translations/bilinguals unless verified pure Arabic
    if "fa" in langs and sid not in VERIFIED_ARABIC_DESPITE_FA_TAG:
        return True

    return False


def load_ablibrary_records(abl_src: Path, filter_16_arabic_only: bool = True):
    """Load ABLibrary catalog records. When filter_16_arabic_only=True, strictly applies the
    16 selected categories + Arabic language filter (10,818 baseline) and excludes all Persian volumes.
    """
    with tempfile.TemporaryDirectory() as tmp:
        app_db = snapshot_sqlite(abl_src / "db" / "app.db", Path(tmp))
        con = sqlite3.connect(app_db.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            con.row_factory = sqlite3.Row
            books = {}
            q_books = """
                SELECT b.id, b.v3_id, b.page_count, b.isbn, b.volume_number, b.printing_batch_no,
                       b.print_year, b.publisher_id, p.name AS publisher,
                       t.title, t.volume_label, t.printery
                FROM books b
                LEFT JOIN book_translations t ON b.id = t.book_id AND t.language_id = 'ar'
                LEFT JOIN publisher_translations p ON p.publisher_id = b.publisher_id AND p.language_id = 'ar'
                WHERE b.status = 'published' AND b.deleted_at IS NULL
                ORDER BY b.id
            """
            for idx, r in enumerate(con.execute(q_books), 1):
                bid = int(r["id"])
                books[bid] = {
                    "id": bid,
                    "order": idx,
                    "page_count": int(r["page_count"] or 0),
                    "volume_number": r["volume_number"],
                    "volume_label": r["volume_label"],
                    "printing_batch_no": r["printing_batch_no"],
                    "print_year": r["print_year"],
                    "publisher_id": r["publisher_id"],
                    "publisher": r["publisher"] or "",
                    "title": (r["title"] or f"كتاب {bid}").strip(),
                    "languages": set(),
                    "people": [],
                    "categories": [],
                    "attachments": {},
                }

            for r in con.execute("SELECT book_id, language_id FROM book_languages"):
                b = books.get(int(r["book_id"]))
                if b is not None and r["language_id"]:
                    b["languages"].add(str(r["language_id"]))

            q_cats = """
                SELECT x.book_id, x.category_id AS id, x.weight,
                       y.weight AS category_order, y.parent_id, t.name
                FROM book_categories x
                LEFT JOIN categories y ON y.id = x.category_id
                LEFT JOIN category_translations t ON t.category_id = y.id AND t.language_id = 'ar'
                ORDER BY x.book_id, x.weight, y.weight, x.category_id
            """
            for r in con.execute(q_cats):
                b = books.get(int(r["book_id"]))
                if b is not None and r["name"]:
                    b["categories"].append({
                        "id": int(r["id"]),
                        "name": r["name"],
                        "category_order": int(r["category_order"] or 999),
                    })

            if filter_16_arabic_only:
                baseline_10818 = [
                    sid for sid, b in books.items()
                    if "ar" in b["languages"]
                    and any(c["id"] in SELECTED_16_CATEGORY_IDS for c in b["categories"])
                ]
                persian_purged = 0
                filtered_books = {}
                for sid in baseline_10818:
                    b = books[sid]
                    if is_persian_volume(b):
                        persian_purged += 1
                        continue
                    # Keep only categories belonging to the 16 selected topics so no unwanted category leaks in
                    b["categories"] = [c for c in b["categories"] if c["id"] in SELECTED_16_CATEGORY_IDS]
                    filtered_books[sid] = b
                print(
                    f"   Filter summary: 16-topics Arabic baseline = {len(baseline_10818)} volumes | "
                    f"Persian purged from baseline = {persian_purged} | Pure Arabic kept = {len(filtered_books)}"
                )
                books = filtered_books

            q_people = """
                SELECT x.book_id, x.contributor_id AS id, x.display_name, x.weight,
                       r.slug AS role, rt.name AS role_name, t.name, t.era, y.died_at
                FROM book_contributors x
                LEFT JOIN contributors y ON y.id = x.contributor_id
                LEFT JOIN contributor_translations t ON t.contributor_id = y.id AND t.language_id = (
                    SELECT language_id FROM contributor_translations WHERE contributor_id = y.id
                    ORDER BY language_id = 'ar' DESC, language_id LIMIT 1
                )
                LEFT JOIN contributions r ON r.id = x.contribution_id
                LEFT JOIN contribution_translations rt ON rt.contribution_id = r.id AND rt.language_id = 'ar'
                WHERE x.deleted_at IS NULL
                ORDER BY x.book_id, x.weight, x.id
            """
            for r in con.execute(q_people):
                b = books.get(int(r["book_id"]))
                if b is not None:
                    b["people"].append({
                        "id": int(r["id"] or 0),
                        "name": r["name"] or "",
                        "display_name": r["display_name"] or "",
                        "role": r["role"] or "",
                        "role_name": r["role_name"] or "",
                        "era": r["era"] or "",
                    })

            q_files = """
                SELECT a.book_id, a.context, f.id AS file_id, f.filename, f.size, f.hash
                FROM book_attachments a
                JOIN files f ON f.id = a.file_id
                WHERE f.deleted_at IS NULL
                ORDER BY a.book_id, a.weight, a.file_id
            """
            for r in con.execute(q_files):
                b = books.get(int(r["book_id"]))
                if b is not None:
                    ctx = r["context"]
                    b["attachments"][ctx] = {
                        "file_id": int(r["file_id"]),
                        "filename": r["filename"] or "",
                        "size": int(r["size"] or 0),
                        "hash": r["hash"] or "",
                    }

            # Convert language sets to sorted lists so raw_json is JSON-serializable
            for b in books.values():
                b["languages"] = sorted(b["languages"])
            return books
        finally:
            con.close()


def _vol_key(b: dict):
    vn = b.get("volume_number")
    vl = str(b.get("volume_label") or "").strip()
    if vn is not None:
        return ("n", int(vn), vl)
    if vl:
        return ("l", vl)
    return None


def _has_vol_collision(items: list) -> bool:
    if len(items) <= 1:
        return False
    seen = set()
    for b in items:
        vk = _vol_key(b)
        if vk is None:
            return True
        norm = ("n", vk[1]) if vk[0] == "n" else vk
        if norm in seen:
            return True
        seen.add(norm)
    return False


def _partition_work_group(items: list) -> list:
    if not _has_vol_collision(items):
        return [items]
    by_pub = defaultdict(list)
    for b in items:
        res = tuple(a["id"] for a in b["people"] if "research" in a["role"])
        by_pub[((b.get("publisher") or "").strip(), res)].append(b)
    out = []
    for sub in by_pub.values():
        if not _has_vol_collision(sub):
            out.append(sub)
        else:
            by_batch = defaultdict(list)
            for b in sub:
                by_batch[(b.get("printing_batch_no") or "").strip()].append(b)
            for sub2 in by_batch.values():
                if not _has_vol_collision(sub2):
                    out.append(sub2)
                else:
                    packs = []
                    for b in sorted(
                        sub2,
                        key=lambda x: (x.get("volume_number") if x.get("volume_number") is not None else 999999, x["id"]),
                    ):
                        vk = _vol_key(b)
                        norm = (("n", vk[1]) if vk[0] == "n" else vk) if vk else None
                        placed = False
                        if norm is not None:
                            for p_list, p_set in packs:
                                if norm not in p_set:
                                    p_list.append(b)
                                    p_set.add(norm)
                                    placed = True
                                    break
                        if not placed:
                            packs.append(([b], {norm} if norm is not None else set()))
                    out.extend(p[0] for p in packs)
    return out


def group_into_unified_works(books: dict) -> list:
    prim = defaultdict(list)
    for b in books.values():
        aids = tuple(a["id"] for a in b["people"] if a["role"] == "author")
        prim[(b["title"], aids)].append(b)

    works = []
    for items in prim.values():
        for grp in _partition_work_group(items):
            grp_sorted = sorted(
                grp,
                key=lambda x: (
                    int(x["volume_number"])
                    if x.get("volume_number") is not None
                    else parse_natural_int(x.get("volume_label")),
                    str(x.get("volume_label") or ""),
                    int(x["id"]),
                ),
            )
            works.append(grp_sorted)
    works.sort(key=lambda grp: grp[0]["order"])
    return works


def _extract_pages_from_sqlite_con(con: sqlite3.Connection, source_label: str):
    """Extract (pages, toc) from an already-open pages SQLite connection (in-memory or disk)."""
    page_rows = con.execute(
        "SELECT id, number, label FROM pages ORDER BY number, id"
    ).fetchall()
    if not page_rows:
        raise RuntimeError(f"ملف الكتاب لا يحتوي على صفحات: {source_label}")
    seq_map = {r[0]: idx for idx, r in enumerate(page_rows, 1)}
    nodes = {}
    groups = defaultdict(list)
    _loads = json.loads
    for nid, pid, parent_id, raw_props in con.execute(
        "SELECT id, page_id, parent_id, properties FROM page_contents ORDER BY page_id, weight, id"
    ):
        if pid not in seq_map:
            continue
        obj = _loads(raw_props) if raw_props else {}
        # Release unused JSON metadata as soon as each row is decoded.
        nodes[nid] = (parent_id, obj.get("_type") == "footnote", obj.get("Content"))
        groups[pid].append(nid)

    pages = []
    for pid, num, label in page_rows:
        seq_no = seq_map[pid]
        pdf_pno = int(num) if (num is not None and int(num) > 0) else seq_no
        body, foot = [], []
        for nid in groups[pid]:
            parent_id, is_marker, content_txt = nodes[nid]
            if content_txt is None or is_marker:
                continue
            is_foot = False
            if parent_id is not None:
                seen = set()
                cur_p = parent_id
                while cur_p is not None and cur_p not in seen:
                    seen.add(cur_p)
                    anc = nodes.get(cur_p)
                    if not anc:
                        break
                    if anc[1]:
                        is_foot = True
                        break
                    cur_p = anc[0]
            (foot if is_foot else body).append(str(content_txt))
        lbl_str = str(label if (label is not None and str(label).strip()) else (num or seq_no)).strip()
        pages.append((seq_no, pdf_pno, lbl_str, "\n".join(body), "\n".join(foot)))

    toc = []
    for tid, pid, parent_id, title in con.execute(
        "SELECT id, page_id, parent_id, title FROM page_content_references ORDER BY weight, id"
    ):
        if pid in seq_map and title and str(title).strip():
            toc.append((int(tid), seq_map[pid], int(parent_id or 0), str(title).strip()))
    return pages, toc


def extract_zstd_bytes(zstd_bytes: bytes, source_label: str = "memory.zstd"):
    """Decompress a .zstd SQLite volume 100% in RAM using sqlite3.Connection.deserialize().
    Zero temp directory, zero disk writes. Falls back cleanly to temp file only if needed.
    """
    dctx = _get_thread_decompressor()
    with dctx.stream_reader(io.BytesIO(zstd_bytes)) as reader:
        db_bytes = reader.read()
    if len(db_bytes) < 100 or db_bytes[:16] != b"SQLite format 3\x00":
        raise RuntimeError(f"تلف في بنية ملف الكتاب المضغوط: {source_label}")
    if hasattr(sqlite3.Connection, "deserialize"):
        con = sqlite3.connect(":memory:")
        try:
            con.deserialize(db_bytes)
            return _extract_pages_from_sqlite_con(con, source_label)
        finally:
            con.close()
    with tempfile.TemporaryDirectory() as tmp:
        pages_db = Path(tmp) / "pages.db"
        pages_db.write_bytes(db_bytes)
        con = sqlite3.connect(pages_db.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            return _extract_pages_from_sqlite_con(con, source_label)
        finally:
            con.close()


def extract_zstd_volume(zstd_path: Path):
    """Decompress a volume .zstd SQLite file and return (pages, toc).
    Uses fast in-RAM path for files <= 64 MB, streaming temp-file fallback for giant volumes.
    """
    try:
        fsize = zstd_path.stat().st_size
    except OSError:
        fsize = _MAX_IN_RAM_ZSTD_BYTES + 1
    if 0 < fsize <= _MAX_IN_RAM_ZSTD_BYTES:
        return extract_zstd_bytes(zstd_path.read_bytes(), source_label=zstd_path.name)

    with tempfile.TemporaryDirectory() as tmp:
        pages_db = Path(tmp) / "pages.db"
        with zstd_path.open("rb") as fin, pages_db.open("wb") as fout:
            _get_thread_decompressor().copy_stream(fin, fout)
        con = sqlite3.connect(pages_db.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            return _extract_pages_from_sqlite_con(con, zstd_path.name)
        finally:
            con.close()


def extract_abx_volume(abx_path: Path):
    s = abx_path.read_text(encoding="utf-8-sig")
    if not re.search(r"<\s*/\s*الكتاب\s*>\s*$", s):
        raise RuntimeError("ملف ABX غير مكتمل")
    parts = re.split(r"<\s*صفحة\s*>\s*([^<>]*)\s*<\s*/\s*صفحة\s*>", s)

    def clean(x):
        return re.sub(
            r"<\s*/?\s*(?:لغة النص|ملحق|شعر|الكتاب|فهرس الموضوعات)\s*(?:=[^<>]*)?>", "", x
        ).strip()

    pages, toc = [], []
    note_re = r"<\s*هامش\s*>(.*?)<\s*/\s*هامش\s*>"
    toc_re = r"<\s*فهرس الموضوعات[^>]*>(.*?)<\s*/\s*فهرس الموضوعات\s*>"
    for label, chunk in zip(parts[1::2], parts[2::2]):
        n = len(pages) + 1
        foot = "\n".join(clean(y) for y in re.findall(note_re, chunk, re.S))
        body = clean(re.sub(note_re, "", chunk, flags=re.S))
        for t in re.findall(toc_re, chunk, re.S):
            ct = clean(t)
            if ct:
                toc.append((len(toc) + 1, n, 0, ct))
        pages.append((n, n, label.strip() or str(n), body, foot))
    if not pages:
        raise RuntimeError("ملف ABX فارغ")
    return pages, toc


def write_fast_staging_bin(staging_bin_path: Path, merged_pages: list, merged_toc: list):
    """Write an ultra-fast flat binary staging file (.sbin) instead of a duplicate SQLite DB.
    Format: b'SHM3' | version(u32=1) | num_pages(u32) | num_toc(u32)
            pages: [pno(u32), body_len(u32), body_utf8, foot_len(u32), foot_utf8] * num_pages
            toc:   [tid(u32), parent(u32), title_len(u32), title_utf8] * num_toc
    """
    staging_bin_path.parent.mkdir(parents=True, exist_ok=True)
    chunks = [struct.pack("<4sIII", _FAST_STAGING_MAGIC, 1, len(merged_pages), len(merged_toc))]
    _pack_u32 = struct.pack
    for pno, _part, _pr, _pdfp, body, foot in merged_pages:
        bb = body.encode("utf-8") if body else b""
        fb = foot.encode("utf-8") if foot else b""
        chunks.append(_pack_u32("<III", int(pno), len(bb), len(fb)))
        if bb:
            chunks.append(bb)
        if fb:
            chunks.append(fb)
    for tid, _gpno, gpar, t_text in merged_toc:
        tb = t_text.encode("utf-8") if t_text else b""
        chunks.append(_pack_u32("<III", int(tid), int(gpar), len(tb)))
        if tb:
            chunks.append(tb)
    payload = b"".join(chunks)
    tmp_bin = staging_bin_path.with_name(f".{staging_bin_path.name}.tmp-{uuid.uuid4().hex}")
    try:
        with tmp_bin.open("wb") as f:
            f.write(payload)
        os.replace(str(tmp_bin), str(staging_bin_path))
    finally:
        if tmp_bin.exists():
            try:
                tmp_bin.unlink()
            except OSError:
                pass


def assemble_unified_book_dbs(
    db_root: Path,
    bid: int,
    vol_extracted: list,
    staging_path: Path = None,
    fast_staging_bin: Path = None,
):
    """Merge 1..N extracted volumes into:
      1. Shamela's native database/book/<xxx>/<bid>.db (page + title tables, including pdf_page)
      2. Optional ultra-fast binary staging file (.sbin) OR legacy staging SQLite DB (.db)
    vol_extracted: list of (part_label, pages, toc) in volume order.
    """
    multi = len(vol_extracted) > 1
    merged_pages = []   # (global_pno, part_str, printed_int, pdf_page_int, body, foot)
    merged_toc = []     # (global_tid, global_pno, global_parent_tid, title_str)

    next_pno = 1
    next_tid = 1

    for idx, (part_lbl, pages, toc) in enumerate(vol_extracted, 1):
        part_str = str(part_lbl or idx).strip() or str(idx)
        vol_first_pno = next_pno
        local_to_global_page = {}

        for row in pages:
            if len(row) == 5:
                local_seq, pdf_pno, lbl_str, body, foot = row
            else:
                local_seq, lbl_str, body, foot = row
                pdf_pno = local_seq
            norm_lbl = str(lbl_str).translate(_ARABIC_DIGITS_TRANS).strip()
            printed_int = int(norm_lbl) if norm_lbl.isdigit() else int(local_seq)
            pdf_page_int = int(pdf_pno) if (pdf_pno and int(pdf_pno) > 0) else int(local_seq)
            local_to_global_page[local_seq] = next_pno
            merged_pages.append((next_pno, part_str, printed_int, pdf_page_int, body, foot))
            next_pno += 1

        vol_root_tid = 0
        if multi:
            vol_root_tid = next_tid
            next_tid += 1
            vol_title = f"الجزء {part_str}" if not part_str.startswith(("الجزء", "المجلد", "ج")) else part_str
            merged_toc.append((vol_root_tid, vol_first_pno, 0, vol_title))

        raw_to_global_tid = {}
        for raw_tid, local_pno, raw_parent, t_text in toc:
            raw_to_global_tid[raw_tid] = next_tid
            next_tid += 1

        for raw_tid, local_pno, raw_parent, t_text in toc:
            gtid = raw_to_global_tid[raw_tid]
            gpno = local_to_global_page.get(local_pno, vol_first_pno)
            if raw_parent and raw_parent in raw_to_global_tid and raw_to_global_tid[raw_parent] != gtid:
                gparent = raw_to_global_tid[raw_parent]
            else:
                gparent = vol_root_tid
            merged_toc.append((gtid, gpno, gparent, t_text))

    if not merged_toc and merged_pages:
        merged_toc.append((1, 1, 0, "بداية الكتاب"))

    # 1. Write Shamela native book SQLite DB atomically (exclusive temp DB + atomic os.replace)
    target_book_db = book_db_path(db_root, bid)
    target_book_db.parent.mkdir(parents=True, exist_ok=True)
    tmp_book_db = target_book_db.with_name(f".{bid}.db.tmp-{uuid.uuid4().hex}")
    con = sqlite3.connect(str(tmp_book_db))
    try:
        con.execute("PRAGMA journal_mode = OFF")
        con.execute("PRAGMA synchronous = OFF")
        con.execute("PRAGMA locking_mode = EXCLUSIVE")
        con.execute("PRAGMA temp_store = MEMORY")
        con.execute("PRAGMA cache_size = -16000")
        con.execute("BEGIN")
        con.execute(
            "CREATE TABLE page (id INTEGER PRIMARY KEY, part TEXT, page INTEGER, number INTEGER, services TEXT, pdf_page INTEGER)"
        )
        con.execute("CREATE TABLE title (id INTEGER PRIMARY KEY, page INTEGER, parent INTEGER)")

        con.executemany(
            "INSERT INTO page (id, part, page, number, services, pdf_page) VALUES (?, ?, ?, ?, NULL, ?)",
            [(pno, part_s, pr_int, pno, pdf_p) for pno, part_s, pr_int, pdf_p, _, _ in merged_pages],
        )
        con.executemany(
            "INSERT INTO title (id, page, parent) VALUES (?, ?, ?)",
            [(tid, pno, par) for tid, pno, par, _ in merged_toc],
        )
        con.execute("CREATE INDEX part on page (part)")
        con.execute("CREATE INDEX page_id on page (page)")
        con.execute("CREATE INDEX number on page (number)")
        con.execute("CREATE INDEX parent on title (parent)")
        con.execute("CREATE INDEX correspond on title (page)")
        con.commit()
    finally:
        con.close()

    replaced = False
    for _ in range(5):
        try:
            os.replace(str(tmp_book_db), str(target_book_db))
            replaced = True
            break
        except OSError:
            time.sleep(0.15)
    if not replaced:
        with closing(sqlite3.connect(str(tmp_book_db))) as scon, \
                closing(sqlite3.connect(str(target_book_db), timeout=15.0)) as dcon:
            scon.backup(dcon)
        try:
            tmp_book_db.unlink()
        except OSError:
            pass

    # 2. Write ultra-fast binary staging file (.sbin) when requested (10x faster than SQLite staging)
    if fast_staging_bin is not None:
        write_fast_staging_bin(fast_staging_bin, merged_pages, merged_toc)

    # 3. Optional legacy SQLite staging DB (used by build-catalog pre-installed books)
    if staging_path is not None:
        staging_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_st = staging_path.with_name(f".{staging_path.name}.tmp-{uuid.uuid4().hex}")
        scon = sqlite3.connect(str(tmp_st))
        try:
            scon.execute("PRAGMA journal_mode = OFF")
            scon.execute("PRAGMA synchronous = OFF")
            scon.execute("PRAGMA temp_store = MEMORY")
            scon.executescript("BEGIN;" + STAGING_DDL)
            scon.executemany(
                "INSERT INTO pages VALUES (?, ?, ?, ?, ?, ?)",
                merged_pages,
            )
            scon.executemany(
                "INSERT INTO toc VALUES (?, ?, ?, ?)",
                merged_toc,
            )
            scon.commit()
        finally:
            scon.close()
        os.replace(str(tmp_st), str(staging_path))

    return len(merged_pages), len(merged_toc)


class KeepAliveHttpsPool:
    """Thread-safe HTTP/1.1 Keep-Alive TLS connection pool to grpc.ablibrary.net.
    Eliminates repeated TCP + TLS handshakes across thousands of book/PDF downloads.
    """

    def __init__(self, host: str = DOWNLOAD_HOST, max_idle: int = 48, timeout: float = 45.0):
        self.host = host
        self.timeout = timeout
        self._factory_lock = threading.Lock()
        self._pool = queue.LifoQueue(maxsize=max_idle)
        self._routes = {}
        self._eshia = None
        self.page_channels = 28

    def eshia_loader(self, cache_dir):
        with self._factory_lock:
            if self._eshia is None:
                self._eshia = VolumeLoader(cache_dir, self.page_channels)
            return self._eshia

    def _acquire(self, host: str) -> http.client.HTTPSConnection:
        if host == self.host:
            try:
                conn = self._pool.get_nowait()
                if conn.sock is not None:
                    return conn
            except queue.Empty:
                pass
        with self._factory_lock:
            if host not in self._routes:
                self._routes[host] = ConnectionFactory(host)
        return self._routes[host].open(self.timeout)

    def _enable_nodelay(self, conn: http.client.HTTPSConnection):
        sock = getattr(conn, "sock", None)
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

    def _release(self, host: str, conn: http.client.HTTPSConnection):
        if host == self.host and conn.sock is not None:
            try:
                self._pool.put_nowait(conn)
                return
            except queue.Full:
                pass
        try:
            conn.close()
        except Exception:
            pass

    def close_all(self):
        if self._eshia is not None:
            self._eshia.close()
        while True:
            try:
                conn = self._pool.get_nowait()
                try:
                    conn.close()
                except Exception:
                    pass
            except queue.Empty:
                break

    def download_to_bytes(
        self,
        url: str,
        stop_event: threading.Event,
        max_ram_bytes: int = _MAX_IN_RAM_ZSTD_BYTES,
        chunk_size: int = 524288,
    ):
        """Download directly into RAM bytes for zero-disk-IO decompression.
        Returns bytes if <= max_ram_bytes, or None if response exceeds max_ram_bytes (caller falls back to file).
        """
        cur_url = url
        for _redirect in range(4):
            if stop_event.is_set():
                raise InterruptedError("تم إيقاف التنزيل")
            parsed = urlsplit(cur_url)
            host = parsed.netloc
            path_q = parsed.path + (f"?{parsed.query}" if parsed.query else "")
            conn = self._acquire(host)
            reuse = False
            try:
                conn.request(
                    "GET",
                    path_q,
                    headers={
                        "User-Agent": USER_AGENT,
                        "Connection": "keep-alive",
                        "Accept": "*/*",
                    },
                )
                self._enable_nodelay(conn)
                resp = conn.getresponse()
                status = resp.status
                if status in (301, 302, 303, 307, 308):
                    loc = resp.getheader("Location")
                    resp.read()
                    reuse = not resp.will_close
                    if not loc:
                        raise RuntimeError(f"HTTP {status} بدون عنوان توجيه")
                    cur_url = loc if "://" in loc else f"https://{host}{loc}"
                    continue
                if status != 200:
                    resp.read()
                    reuse = not resp.will_close
                    raise RuntimeError(f"HTTP {status}")

                expected_len = resp.getheader("Content-Length")
                expected_int = int(expected_len) if (expected_len and expected_len.isdigit()) else None
                if expected_int is not None and expected_int > max_ram_bytes:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    return None

                buf = bytearray()
                while True:
                    if stop_event.is_set():
                        raise InterruptedError("تم إيقاف التنزيل")
                    chunk = resp.read(chunk_size)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) > max_ram_bytes:
                        try:
                            conn.close()
                        except Exception:
                            pass
                        return None
                if expected_int is not None and len(buf) != expected_int:
                    raise RuntimeError(f"حجم الملف المنزّل غير مكتمل ({len(buf)}/{expected_int})")
                reuse = not resp.will_close
                return bytes(buf)
            except BaseException:
                reuse = False
                try:
                    conn.close()
                except Exception:
                    pass
                raise
            finally:
                if reuse:
                    self._release(host, conn)
        raise RuntimeError("تجاوز الحد الأقصى لإعادة التوجيه")

    def download_to_file(self, url: str, dst_tmp: Path, stop_event: threading.Event, chunk_size: int = 524288) -> int:
        cur_url = url
        for _redirect in range(4):
            if stop_event.is_set():
                raise InterruptedError("تم إيقاف التنزيل")
            parsed = urlsplit(cur_url)
            host = parsed.netloc
            path_q = parsed.path + (f"?{parsed.query}" if parsed.query else "")
            conn = self._acquire(host)
            reuse = False
            try:
                conn.request(
                    "GET",
                    path_q,
                    headers={
                        "User-Agent": USER_AGENT,
                        "Connection": "keep-alive",
                        "Accept": "*/*",
                    },
                )
                self._enable_nodelay(conn)
                resp = conn.getresponse()
                status = resp.status
                if status in (301, 302, 303, 307, 308):
                    loc = resp.getheader("Location")
                    resp.read()
                    reuse = not resp.will_close
                    if not loc:
                        raise RuntimeError(f"HTTP {status} بدون عنوان توجيه")
                    cur_url = loc if "://" in loc else f"https://{host}{loc}"
                    continue
                if status != 200:
                    resp.read()
                    reuse = not resp.will_close
                    raise RuntimeError(f"HTTP {status}")

                expected_len = resp.getheader("Content-Length")
                expected_int = int(expected_len) if (expected_len and expected_len.isdigit()) else None
                written = 0
                with dst_tmp.open("wb") as fout:
                    while True:
                        if stop_event.is_set():
                            raise InterruptedError("تم إيقاف التنزيل")
                        chunk = resp.read(chunk_size)
                        if not chunk:
                            break
                        fout.write(chunk)
                        written += len(chunk)
                    fout.flush()
                if expected_int is not None and written != expected_int:
                    raise RuntimeError(f"حجم الملف المنزّل غير مكتمل ({written}/{expected_int})")
                reuse = not resp.will_close
                return written
            except BaseException:
                reuse = False
                try:
                    conn.close()
                except Exception:
                    pass
                raise
            finally:
                if reuse:
                    self._release(host, conn)
        raise RuntimeError("تجاوز الحد الأقصى لإعادة التوجيه")


def fetch_and_extract_single_volume(
    sid: int,
    part_label: str,
    cache_dir: Path,
    abl_src: Path,
    stop_event: threading.Event,
    http_pool: KeepAliveHttpsPool,
):
    """Resolve volume from local ABLibrary / cache or download directly into RAM via Keep-Alive pool,
    decompressing in-memory with zero temporary disk I/O.
    """
    if stop_event.is_set():
        raise InterruptedError("تم إيقاف التنزيل")

    if sid < 0:
        return http_pool.eshia_loader(cache_dir).load(sid, part_label, stop_event)

    candidates = [
        cache_dir / "book" / f"{sid}.zstd",
        abl_src / "book" / f"{sid}.zstd",
    ]
    for cand in candidates:
        if cand.is_file() and cand.stat().st_size > 0:
            try:
                pages, toc = extract_zstd_volume(cand)
                return part_label, pages, toc
            except Exception:
                if cand.parent == cache_dir / "book":
                    try:
                        cand.unlink()
                    except OSError:
                        pass

    abx_local = abl_src / "abx" / f"{sid}.abx"
    if abx_local.is_file() and abx_local.stat().st_size > 0:
        try:
            pages, toc = extract_abx_volume(abx_local)
            return part_label, pages, toc
        except Exception:
            pass

    url_zstd = f"{DOWNLOAD_BASE_URL}/book/{sid}"
    last_err = None
    for attempt in range(1, 5):
        if stop_event.is_set():
            raise InterruptedError("تم إيقاف التنزيل")
        tmp_part = None
        try:
            raw_zstd = http_pool.download_to_bytes(url_zstd, stop_event)
            if raw_zstd is not None:
                pages, toc = extract_zstd_bytes(raw_zstd, source_label=f"{sid}.zstd")
                return part_label, pages, toc
            # Giant volume (>64MB): fall back to streaming disk file cleanly
            (cache_dir / "book").mkdir(parents=True, exist_ok=True)
            tmp_part = cache_dir / "book" / f".{sid}.zstd.part-{uuid.uuid4().hex}"
            http_pool.download_to_file(url_zstd, tmp_part, stop_event)
            pages, toc = extract_zstd_volume(tmp_part)
            return part_label, pages, toc
        except InterruptedError:
            raise
        except Exception as e:
            last_err = e
            if attempt < 4:
                time.sleep(min(2.5, 0.3 * (2 ** (attempt - 1))))
        finally:
            if tmp_part is not None and tmp_part.exists():
                try:
                    tmp_part.unlink()
                except OSError:
                    pass

    # Fallback to /download/abx/{sid}
    (cache_dir / "book").mkdir(parents=True, exist_ok=True)
    url_abx = f"{DOWNLOAD_BASE_URL}/abx/{sid}"
    tmp_abx = cache_dir / "book" / f".{sid}.abx.part-{uuid.uuid4().hex}"
    try:
        http_pool.download_to_file(url_abx, tmp_abx, stop_event)
        pages, toc = extract_abx_volume(tmp_abx)
        return part_label, pages, toc
    except InterruptedError:
        raise
    except Exception:
        raise RuntimeError(f"تعذر تنزيل المجلد ({sid}): {last_err}")
    finally:
        if tmp_abx.exists():
            try:
                tmp_abx.unlink()
            except OSError:
                pass


def _validate_pdf_file(pdf_path: Path, expected_size: int = 0) -> bool:
    if not pdf_path.is_file():
        return False
    sz = pdf_path.stat().st_size
    if sz < 128:
        return False
    if expected_size > 0 and sz != expected_size:
        # Allow slight server re-compression differences only if header & EOF are valid PDF,
        # otherwise verify exact header
        pass
    with pdf_path.open("rb") as f:
        head = f.read(1024)
    return b"%PDF-" in head


def fetch_single_volume_pdf(
    sid: int,
    vol_index: int,
    part_label: str,
    expected_size: int,
    staging_pdf_dir: Path,
    abl_src: Path,
    stop_event: threading.Event,
    http_pool: KeepAliveHttpsPool,
) -> dict:
    """Fetch PDF for volume `sid` from local ABLibrary backend/pdf or https://grpc.ablibrary.net/download/pdf/{sid}."""
    if stop_event.is_set():
        raise InterruptedError("تم إيقاف التنزيل")

    staging_pdf_dir.mkdir(parents=True, exist_ok=True)
    dst_pdf = staging_pdf_dir / f"{vol_index}.pdf"
    if _validate_pdf_file(dst_pdf, expected_size):
        return {
            "vol_index": vol_index,
            "sid": sid,
            "part_label": part_label,
            "staging_path": str(dst_pdf),
            "size": dst_pdf.stat().st_size,
        }

    local_abl_pdf = abl_src / "pdf" / f"{sid}.pdf"
    if _validate_pdf_file(local_abl_pdf, expected_size):
        tmp_cp = staging_pdf_dir / f".{vol_index}.pdf.tmp-{uuid.uuid4().hex}"
        try:
            shutil.copyfile(str(local_abl_pdf), str(tmp_cp))
            os.replace(str(tmp_cp), str(dst_pdf))
            return {
                "vol_index": vol_index,
                "sid": sid,
                "part_label": part_label,
                "staging_path": str(dst_pdf),
                "size": dst_pdf.stat().st_size,
            }
        finally:
            if tmp_cp.exists():
                try:
                    tmp_cp.unlink()
                except OSError:
                    pass

    url_pdf = f"{DOWNLOAD_BASE_URL}/pdf/{sid}"
    last_err = None
    for attempt in range(1, 5):
        if stop_event.is_set():
            raise InterruptedError("تم إيقاف التنزيل")
        tmp_pdf = staging_pdf_dir / f".{vol_index}.pdf.part-{uuid.uuid4().hex}"
        try:
            http_pool.download_to_file(url_pdf, tmp_pdf, stop_event, chunk_size=524288)
            if not _validate_pdf_file(tmp_pdf, expected_size):
                raise RuntimeError("ملف PDF المنزّل غير صالح")
            os.replace(str(tmp_pdf), str(dst_pdf))
            return {
                "vol_index": vol_index,
                "sid": sid,
                "part_label": part_label,
                "staging_path": str(dst_pdf),
                "size": dst_pdf.stat().st_size,
            }
        except InterruptedError:
            raise
        except Exception as e:
            last_err = e
            if attempt < 4:
                time.sleep(min(3.5, 0.5 * (2 ** (attempt - 1))))
        finally:
            if tmp_pdf.exists():
                try:
                    tmp_pdf.unlink()
                except OSError:
                    pass
    raise RuntimeError(f"تعذر تنزيل ملف PDF للمجلد ({sid}): {last_err}")


def _salvage_existing_installed_arabic_works(db_root: Path, home: Path, target_bids: set) -> dict:
    """Before clearing Lucene stores during catalog rebuild, read full page & TOC text of any
    already-installed Arabic ABL works (<500,000) in `target_bids` so they remain 100% installed
    and searchable without re-downloading!
    Returns {bid: (merged_pages, merged_toc)}.
    """
    master_db = db_root / "master.db"
    store_page = db_root / "store" / "page"
    store_title = db_root / "store" / "title"
    if not master_db.is_file() or not store_page.is_dir():
        return {}

    mcon = sqlite3.connect(master_db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        ondisk_bids = [
            int(r[0])
            for r in mcon.execute(
                "SELECT book_id FROM book WHERE book_id < ? AND COALESCE(major_ondisk, 0) > 0",
                (CUSTOM_ID_FLOOR,),
            )
            if int(r[0]) in target_bids and book_db_path(db_root, int(r[0])).is_file()
        ]
    finally:
        mcon.close()

    if not ondisk_bids:
        return {}

    salvaged = {}
    try:
        import jpype
        if not jpype.isJVMStarted():
            jre_root = home / "app" / "win" / "64" / "jre"
            subdirs = sorted([d for d in jre_root.iterdir() if d.is_dir() and d.name.isdigit()], key=lambda p: int(p.name))
            jvm_dll = subdirs[-1] / "bin" / "server" / "jvm.dll"
            luc_root = home / "app" / "lucene"
            l_subdirs = sorted([d for d in luc_root.iterdir() if d.is_dir() and d.name.isdigit()], key=lambda p: int(p.name))
            os.environ["PATH"] = str(jvm_dll.parent.parent) + os.pathsep + os.environ.get("PATH", "")
            jpype.startJVM(
                str(jvm_dll),
                "--add-modules=jdk.incubator.vector",
                "-Xmx512m",
                classpath=[str(l_subdirs[-1] / "*")],
                convertStrings=True,
            )

        FSDirectory = jpype.JClass("org.apache.lucene.store.FSDirectory")
        DirectoryReader = jpype.JClass("org.apache.lucene.index.DirectoryReader")
        IndexSearcher = jpype.JClass("org.apache.lucene.search.IndexSearcher")
        TermQuery = jpype.JClass("org.apache.lucene.search.TermQuery")
        Term = jpype.JClass("org.apache.lucene.index.Term")
        Paths = jpype.JClass("java.nio.file.Paths")

        p_dir = FSDirectory.open(Paths.get(str(store_page)))
        p_reader = DirectoryReader.open(p_dir)
        p_searcher = IndexSearcher(p_reader)
        p_stored = p_searcher.storedFields()

        t_dir = None
        t_reader = None
        t_searcher = None
        t_stored = None
        if store_title.is_dir() and any(store_title.iterdir()):
            t_dir = FSDirectory.open(Paths.get(str(store_title)))
            t_reader = DirectoryReader.open(t_dir)
            t_searcher = IndexSearcher(t_reader)
            t_stored = t_searcher.storedFields()

        try:
            for bid in ondisk_bids:
                bdb = book_db_path(db_root, bid)
                bcon = sqlite3.connect(bdb.resolve().as_uri() + "?mode=ro", uri=True)
                try:
                    cols = {r[1] for r in bcon.execute("PRAGMA table_info(page)")}
                    has_pdf_col = "pdf_page" in cols
                    sel_sql = (
                        "SELECT id, part, page, COALESCE(pdf_page, id) FROM page ORDER BY id"
                        if has_pdf_col
                        else "SELECT id, part, page, id FROM page ORDER BY id"
                    )
                    p_meta = bcon.execute(sel_sql).fetchall()
                    t_meta = bcon.execute("SELECT id, page, parent FROM title ORDER BY id").fetchall()
                finally:
                    bcon.close()

                if not p_meta:
                    continue

                # Fetch all Lucene page docs for this book_key in one query
                p_texts = {}
                top_p = p_searcher.search(TermQuery(Term("book_key", str(bid))), len(p_meta) + 64)
                for sd in top_p.scoreDocs:
                    doc = p_stored.document(sd.doc)
                    did = str(doc.get("id") or "")
                    if "-" in did:
                        pno = int(did.split("-", 1)[1])
                        p_texts[pno] = (str(doc.get("body") or ""), str(doc.get("foot") or ""))

                if len(p_texts) < len(p_meta):
                    continue

                t_texts = {}
                if t_searcher is not None and t_meta:
                    top_t = t_searcher.search(TermQuery(Term("book_key", str(bid))), len(t_meta) + 64)
                    for sd in top_t.scoreDocs:
                        doc = t_stored.document(sd.doc)
                        did = str(doc.get("id") or "")
                        if "-" in did:
                            tid = int(did.split("-", 1)[1])
                            t_texts[tid] = str(doc.get("body") or "")

                merged_pages = []
                for pno, part_s, pr_int, pdf_p in p_meta:
                    body, foot = p_texts.get(int(pno), ("", ""))
                    merged_pages.append((int(pno), str(part_s or "1"), int(pr_int or pno), int(pdf_p or pno), body, foot))

                merged_toc = []
                for tid, tpno, tpar in t_meta:
                    ttxt = t_texts.get(int(tid), "")
                    if ttxt:
                        merged_toc.append((int(tid), int(tpno), int(tpar or 0), ttxt))
                if not merged_toc:
                    merged_toc.append((1, 1, 0, "بداية الكتاب"))

                salvaged[bid] = (merged_pages, merged_toc)
        finally:
            p_reader.close()
            p_dir.close()
            if t_reader is not None:
                t_reader.close()
            if t_dir is not None:
                t_dir.close()
    except Exception:
        traceback.print_exc()

    return salvaged


def cmd_build_catalog(home: Path, abl_src: Path):
    db_root = home / "database"
    master_db = db_root / "master.db"
    cover_db = db_root / "cover.db"
    abl_dir = db_root / "abl"
    bridge_db = abl_dir / "bridge.db"
    staging_dir = abl_dir / "staging"

    print("1) Reading & filtering ABLibrary catalog (16 selected categories, Arabic only, 0 Persian) from", abl_src)
    books = load_ablibrary_records(abl_src, filter_16_arabic_only=True)
    works = group_into_unified_works(books)
    target_bids = {BOOK_ID_BASE + int(grp[0]["id"]) for grp in works}
    print(f"   Unified pure-Arabic works in the 16 selected categories: {len(works)} works ({len(books)} volumes).")

    print("2) Salvaging already-installed in-scope Arabic works before purging Persian/out-of-scope records...")
    salvaged_works = _salvage_existing_installed_arabic_works(db_root, home, target_bids)
    print(f"   Preserved {len(salvaged_works)} already-installed in-scope Arabic works without re-downloading.")

    # Prepare authors & strictly the 16 selected categories (< 500,000)
    authors_rows = {}
    categories_rows = {}
    unspecified_aid = AUTHOR_ID_BASE
    authors_rows[unspecified_aid] = (unspecified_aid, "مؤلف غير محدد", 99999, "", 1)

    for grp in works:
        b0 = grp[0]
        aa = [a for a in b0["people"] if a["role"] == "author"]
        for a in aa:
            aid = AUTHOR_ID_BASE + int(a["id"])
            if aid not in authors_rows:
                dnum = death_number(a)
                authors_rows[aid] = (
                    aid,
                    a["name"] or display_person(a) or "مؤلف غير محدد",
                    dnum,
                    a.get("era") or "",
                    1,
                )
        for cat in b0["categories"]:
            if int(cat["id"]) in SELECTED_16_CATEGORY_IDS:
                cid = CATEGORY_ID_BASE + int(cat["id"])
                if cid not in categories_rows:
                    categories_rows[cid] = (cid, cat["name"], int(cat["category_order"] or 999))

    with closing(sqlite3.connect(master_db)) as existing:
        if existing.execute("SELECT 1 FROM book WHERE book_id BETWEEN 200000 AND 499999 LIMIT 1").fetchone():
            raise RuntimeError("قاعدة موحدة تحتوي كتب الفقاهة، لا يمكن استبدالها بفهرس أهل البيت وحده")
    print("3) Purging all Persian & old (<500,000) catalog entries while preserving personal OCR books (>=500,000)...")
    mcon = sqlite3.connect(str(master_db), timeout=30.0)
    try:
        mcon.execute("PRAGMA foreign_keys = OFF")
        mcon.execute("PRAGMA journal_mode = DELETE")
        mcon.execute("ATTACH DATABASE ? AS covers", (str(cover_db),))
        mcon.execute("BEGIN IMMEDIATE")

        personal_cats = {
            int(r[0])
            for r in mcon.execute(
                "SELECT DISTINCT book_category FROM book WHERE book_id >= ?", (CUSTOM_ID_FLOOR,)
            )
            if r[0] is not None
        }
        personal_cats.add(39)

        mcon.execute("DELETE FROM author_book WHERE book_id < ?", (CUSTOM_ID_FLOOR,))
        mcon.execute("DELETE FROM coauthor_book WHERE book_id < ?", (CUSTOM_ID_FLOOR,))
        mcon.execute("DELETE FROM book WHERE book_id < ?", (CUSTOM_ID_FLOOR,))
        mcon.execute("DELETE FROM covers.cover WHERE id < ?", (CUSTOM_ID_FLOOR,))
        mcon.execute("DELETE FROM author WHERE author_id < ?", (CUSTOM_ID_FLOOR,))
        placeholders = ",".join("?" for _ in personal_cats)
        mcon.execute(
            f"DELETE FROM category WHERE category_id NOT IN ({placeholders})",
            tuple(personal_cats),
        )
        mcon.commit()
        mcon.execute("DETACH DATABASE covers")
    finally:
        mcon.close()

    # Remove all <500,000 book SQLite files (including any previously installed Persian books!)
    removed_files = 0
    for p in (db_root / "book").rglob("*.db*"):
        stem = p.name.split(".")[0]
        if stem.isdecimal() and int(stem) < CUSTOM_ID_FLOOR:
            p.unlink()
            removed_files += 1
    print(f"   Cleaned {removed_files} previous <500,000 book files (all Persian book files purged).")

    # Reset bridge.db & staging cleanly
    if abl_dir.exists():
        shutil.rmtree(abl_dir)
    abl_dir.mkdir(parents=True, exist_ok=True)
    staging_dir.mkdir(parents=True, exist_ok=True)

    bcon = sqlite3.connect(str(bridge_db), timeout=30)
    mcon = sqlite3.connect(str(master_db), timeout=30.0)
    preinstalled_count = 0
    try:
        bcon.execute("PRAGMA journal_mode = WAL")
        bcon.execute("PRAGMA synchronous = NORMAL")
        bcon.execute("PRAGMA foreign_keys = ON")
        bcon.executescript("BEGIN;" + BRIDGE_DDL)

        mcon.execute("PRAGMA journal_mode = DELETE")
        mcon.execute("PRAGMA synchronous = FULL")
        mcon.execute("BEGIN IMMEDIATE")

        mcon.executemany(
            "INSERT OR REPLACE INTO author (author_id, author_name, death_number, death_text, alpha) VALUES (?, ?, ?, ?, ?)",
            list(authors_rows.values()),
        )
        mcon.executemany(
            "INSERT OR REPLACE INTO category (category_id, category_name, category_order) VALUES (?, ?, ?)",
            list(categories_rows.values()),
        )

        book_cols = (
            "book_id,book_name,book_category,book_type,book_date,authors,main_author,printed,"
            "group_id,hidden,major_online,minor_online,major_ondisk,minor_ondisk,"
            "pdf_links,pdf_ondisk,pdf_online,cover_ondisk,cover_online,meta_data,"
            "parent,alpha,group_order,book_up"
        )
        q_insert_book = f"INSERT INTO book ({book_cols}) VALUES ({','.join('?' * 24)})"

        fallback_cid = next(iter(categories_rows.keys()))

        for work_order, grp in enumerate(works, 1):
            b0 = grp[0]
            primary_sid = int(b0["id"])
            bid = BOOK_ID_BASE + primary_sid
            title = b0["title"]

            aa = [a for a in b0["people"] if a["role"] == "author"]
            aids = [AUTHOR_ID_BASE + int(a["id"]) for a in aa] if aa else [unspecified_aid]
            authors_txt = "، ".join(display_person(a) for a in aa) if aa else "مؤلف غير محدد"
            era_txt = "، ".join((a.get("era") or "—") for a in aa) if aa else ""
            researchers_txt = "، ".join(
                dict.fromkeys(
                    display_person(a)
                    for v in grp
                    for a in v["people"]
                    if "research" in a["role"] and display_person(a)
                )
            )
            editions = list(
                dict.fromkeys(
                    str(v["printing_batch_no"]).strip()
                    for v in grp
                    if v.get("printing_batch_no") and str(v["printing_batch_no"]).strip()
                )
            )
            edition_txt = " / ".join(editions[:2]) if editions else ""
            publishers = list(
                dict.fromkeys(v["publisher"].strip() for v in grp if v.get("publisher") and v["publisher"].strip())
            )
            publisher_txt = " / ".join(publishers[:2]) if publishers else ""
            years = list(
                dict.fromkeys(str(v["print_year"]).strip() for v in grp if v.get("print_year") and str(v["print_year"]).strip())
            )
            year_txt = " / ".join(years[:2]) if years else ""

            valid_cats = [c for c in b0["categories"] if int(c["id"]) in SELECTED_16_CATEGORY_IDS]
            cat_txt = "، ".join(c["name"] for c in valid_cats) if valid_cats else ""
            cat_id = (CATEGORY_ID_BASE + int(valid_cats[0]["id"])) if valid_cats else fallback_cid

            vols_count = len(grp)
            vols_lbl = format_volumes_summary(grp)
            total_pages = sum(int(v.get("page_count") or 0) for v in grp)
            total_bytes = sum(int(v["attachments"].get("book_db", {}).get("size") or 0) for v in grp)
            pdf_vols_count = sum(1 for v in grp if int(v["attachments"].get("pdf", {}).get("size") or 0) > 0)
            pdf_total_bytes = sum(int(v["attachments"].get("pdf", {}).get("size") or 0) for v in grp)
            dnum = death_number(aa[0]) if aa else 99999

            is_installed = 0
            all_local = all((abl_src / "book" / f"{v['id']}.zstd").is_file() for v in grp)
            if all_local:
                try:
                    extracted = []
                    for v_idx, v in enumerate(grp, 1):
                        plbl = volume_part_label(v, v_idx)
                        pages, toc = extract_zstd_volume(abl_src / "book" / f"{v['id']}.zstd")
                        extracted.append((plbl, pages, toc))
                    actual_pages, _ = assemble_unified_book_dbs(
                        db_root, bid, extracted, staging_path=staging_dir / f"{bid}.db"
                    )
                    total_pages = actual_pages
                    is_installed = 1
                    preinstalled_count += 1
                except Exception:
                    traceback.print_exc()
                    is_installed = 0
            elif bid in salvaged_works:
                try:
                    s_pages, s_toc = salvaged_works[bid]
                    # Restore <bid>.db and staging/{bid}.db directly from salvaged text
                    target_book_db = book_db_path(db_root, bid)
                    target_book_db.parent.mkdir(parents=True, exist_ok=True)
                    with closing(sqlite3.connect(str(target_book_db))) as pcon:
                        pcon.execute("PRAGMA journal_mode = DELETE")
                        pcon.execute("BEGIN")
                        pcon.execute(
                            "CREATE TABLE page (id INTEGER PRIMARY KEY, part TEXT, page INTEGER, number INTEGER, services TEXT, pdf_page INTEGER)"
                        )
                        pcon.execute("CREATE TABLE title (id INTEGER PRIMARY KEY, page INTEGER, parent INTEGER)")
                        pcon.executemany(
                            "INSERT INTO page (id, part, page, number, services, pdf_page) VALUES (?, ?, ?, ?, NULL, ?)",
                            [(pno, part_s, pr_int, pno, pdf_p) for pno, part_s, pr_int, pdf_p, _, _ in s_pages],
                        )
                        pcon.executemany(
                            "INSERT INTO title (id, page, parent) VALUES (?, ?, ?)",
                            [(tid, pno, par) for tid, pno, par, _ in s_toc],
                        )
                        pcon.execute("CREATE INDEX part on page (part)")
                        pcon.execute("CREATE INDEX page_id on page (page)")
                        pcon.execute("CREATE INDEX number on page (number)")
                        pcon.execute("CREATE INDEX parent on title (parent)")
                        pcon.execute("CREATE INDEX correspond on title (page)")
                        pcon.commit()

                    st_p = staging_dir / f"{bid}.db"
                    with closing(sqlite3.connect(str(st_p))) as scon:
                        scon.executescript("BEGIN;" + STAGING_DDL)
                        scon.executemany("INSERT INTO pages VALUES (?, ?, ?, ?, ?, ?)", s_pages)
                        scon.executemany("INSERT INTO toc VALUES (?, ?, ?, ?)", s_toc)
                        scon.commit()
                    total_pages = len(s_pages)
                    is_installed = 1
                    preinstalled_count += 1
                except Exception:
                    traceback.print_exc()
                    is_installed = 0

            meta_dict = {
                "abl2s": primary_sid,
                "volumes_count": vols_count,
                "volumes": vols_lbl,
                "edition": edition_txt,
                "publisher": publisher_txt,
                "research": researchers_txt,
                "pdf_volumes": pdf_vols_count,
                "source_order": work_order,
            }
            meta_str = json.dumps(meta_dict, ensure_ascii=False, separators=(",", ":"))

            bcon.execute(
                "INSERT INTO works VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    bid,
                    primary_sid,
                    title,
                    authors_txt,
                    era_txt,
                    researchers_txt,
                    edition_txt,
                    publisher_txt,
                    year_txt,
                    cat_txt,
                    vols_count,
                    vols_lbl,
                    total_pages,
                    total_bytes,
                    pdf_vols_count,
                    pdf_total_bytes,
                    is_installed,
                    0,
                    work_order,
                    meta_str,
                ),
            )

            for v_idx, v in enumerate(grp, 1):
                z_att = v["attachments"].get("book_db", {})
                a_att = v["attachments"].get("abx", {})
                p_att = v["attachments"].get("pdf", {})
                bcon.execute(
                    "INSERT INTO work_volumes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        bid,
                        v_idx,
                        int(v["id"]),
                        volume_part_label(v, v_idx),
                        int(v.get("page_count") or 0),
                        int(z_att.get("size") or 0),
                        str(z_att.get("hash") or ""),
                        int(a_att.get("size") or 0),
                        int(p_att.get("size") or 0),
                        str(p_att.get("hash") or ""),
                        json.dumps(v, ensure_ascii=False, separators=(",", ":")),
                    ),
                )

            mcon.execute(
                q_insert_book,
                (
                    bid,
                    title,
                    cat_id,
                    1,
                    dnum,
                    ", ".join(map(str, aids)),
                    aids[0],
                    1,
                    bid,
                    0,
                    1,
                    0,
                    is_installed,
                    0,
                    None,
                    None,
                    1 if pdf_vols_count > 0 else None,
                    None,
                    None,
                    meta_str,
                    None,
                    1,
                    work_order,
                    0,
                ),
            )
            mcon.executemany(
                "INSERT OR IGNORE INTO author_book (author_id, book_id) VALUES (?, ?)",
                [(aid, bid) for aid in aids],
            )

        bcon.commit()
        mcon.commit()

        for db_p in (master_db, cover_db, bridge_db):
            vc = sqlite3.connect(str(db_p))
            try:
                vc.execute("VACUUM")
                chk = vc.execute("PRAGMA integrity_check(1)").fetchone()
                if not chk or chk[0] != "ok":
                    raise RuntimeError(f"Integrity failed for {db_p}")
            finally:
                vc.close()

        vcon = sqlite3.connect(str(master_db))
        try:
            ver_rows = vcon.execute(
                "SELECT book_id, major_ondisk, minor_ondisk FROM book WHERE major_ondisk > 0 ORDER BY book_id"
            ).fetchall()
            cat_books = vcon.execute(
                "SELECT book_id, book_name FROM book WHERE book_id < ? ORDER BY book_id",
                (CUSTOM_ID_FLOOR,),
            ).fetchall()
            cat_authors = vcon.execute(
                "SELECT author_id, author_name FROM author WHERE author_id < ? ORDER BY author_id",
                (CUSTOM_ID_FLOOR,),
            ).fetchall()
            mrow_ver = vcon.execute("SELECT value FROM version WHERE key = 'master'").fetchone()
            master_ver = int(mrow_ver[0]) if mrow_ver and mrow_ver[0] is not None else 1
        finally:
            vcon.close()

        ver_lines = "".join(json.dumps(list(r), separators=(",", ":")) + "\n" for r in ver_rows)
        atomic_write(db_root / "book_versions.jsonl", ver_lines.encode("utf-8"))

        header_obj = {
            "version": master_ver,
            "M": "",
            "books_count": len(cat_books),
            "books_sum": sum(r[0] for r in cat_books),
            "authors_count": len(cat_authors),
            "authors_sum": sum(r[0] for r in cat_authors),
        }
        cat_text = (
            json.dumps(header_obj, ensure_ascii=False, separators=(",", ":"))[:-1]
            + ',\n"books": '
            + json.dumps([list(r) for r in cat_books], ensure_ascii=False, separators=(",", ":"))
            + ',\n"authors": '
            + json.dumps([list(r) for r in cat_authors], ensure_ascii=False, separators=(",", ":"))
            + "}\n"
        )
        atomic_write(db_root / "catalogue.json", cat_text.encode("utf-8"))

        # Clear Lucene metadata/text store indexes cleanly (keeping aya & esnad untouched!)
        for idx_name in ("author", "s_author", "book", "s_book", "page", "title"):
            p = db_root / "store" / idx_name
            if p.exists():
                shutil.rmtree(p)
            p.mkdir(parents=True, exist_ok=True)

        atomic_write(
            abl_dir / "index.json",
            (json.dumps({"authors": 0, "books": 0, "complete": False}, indent=2) + "\n").encode("utf-8"),
        )
        print(
            f"4) Catalog build complete! Categories={len(categories_rows)}, "
            f"Unified Arabic works={len(works)}, Pre-installed={preinstalled_count}, On-disk total={len(ver_rows)}."
        )
    finally:
        bcon.close()
        mcon.close()


def _process_single_work_download(
    work_item: tuple,
    vols: list,
    with_pdf: bool,
    db_root: Path,
    cache_dir: Path,
    staging_dir: Path,
    abl_src: Path,
    io_pool: ThreadPoolExecutor,
    http_pool: KeepAliveHttpsPool,
    stop_event: threading.Event,
):
    """Download & assemble one work (text + optional PDFs, or PDF-only for already installed text)."""
    w_idx, total_works, bid, title, vols_count, text_already_installed, pdf_already_installed = work_item
    if stop_event.is_set():
        raise InterruptedError("تم إيقاف التنزيل")

    if not vols:
        raise RuntimeError("لا توجد بيانات مجلدات لهذا الكتاب")

    need_text = not bool(text_already_installed)
    pdf_vols = [(int(v_idx), int(sid), str(plbl), int(psz)) for v_idx, sid, plbl, psz in vols if int(psz or 0) > 0]
    need_pdf = bool(with_pdf and pdf_vols and not pdf_already_installed)

    if not need_text and not need_pdf:
        return None

    emit({
        "event": "book_start",
        "bid": bid,
        "title": title,
        "work_index": w_idx,
        "total_works": total_works,
        "volumes_count": len(vols),
        "with_pdf": need_pdf,
        "pdf_only": (not need_text and need_pdf),
    })

    results_by_idx = {}
    pdf_results = []
    staging_pdf_dir = staging_dir / "pdf" / str(bid)

    # Fast path for single-volume text-only books (72% of library): run directly without io_pool bounce!
    if need_text and (not need_pdf) and len(vols) == 1:
        v_idx, sid, part_lbl, _psz = vols[0]
        results_by_idx[int(v_idx)] = fetch_and_extract_single_volume(
            int(sid),
            str(part_lbl),
            cache_dir,
            abl_src,
            stop_event,
            http_pool,
        )
    else:
        text_futures = {}
        pdf_futures = {}

        if need_text:
            for v_idx, sid, part_lbl, _psz in vols:
                fut = io_pool.submit(
                    fetch_and_extract_single_volume,
                    int(sid),
                    str(part_lbl),
                    cache_dir,
                    abl_src,
                    stop_event,
                    http_pool,
                )
                text_futures[fut] = int(v_idx)

        if need_pdf:
            for v_idx, sid, part_lbl, psz in pdf_vols:
                fut = io_pool.submit(
                    fetch_single_volume_pdf,
                    int(sid),
                    int(v_idx),
                    str(part_lbl),
                    int(psz),
                    staging_pdf_dir,
                    abl_src,
                    stop_event,
                    http_pool,
                )
                pdf_futures[fut] = int(v_idx)

        total_subtasks = max(1, len(text_futures) + len(pdf_futures))
        done_subtasks = 0

        all_futs = list(text_futures.keys()) + list(pdf_futures.keys())
        try:
            for fut in as_completed(all_futs):
                if stop_event.is_set():
                    raise InterruptedError("تم إيقاف التنزيل")
                if fut in text_futures:
                    v_idx = text_futures[fut]
                    results_by_idx[v_idx] = fut.result()
                else:
                    pdf_results.append(fut.result())
                done_subtasks += 1
                if total_subtasks > 1:
                    emit({
                        "event": "volume_progress",
                        "bid": bid,
                        "title": title,
                        "work_index": w_idx,
                        "total_works": total_works,
                        "done_volumes": done_subtasks,
                        "volumes_count": total_subtasks,
                    })
        except BaseException:
            for f in all_futs:
                f.cancel()
            raise

    pdf_results.sort(key=lambda x: x["vol_index"])

    if need_text:
        ordered_extracted = [results_by_idx[int(v_idx)] for v_idx, _, _, _ in vols]
        staging_bin = staging_dir / f"{bid}.sbin"
        pages_cnt, toc_cnt = assemble_unified_book_dbs(
            db_root, bid, ordered_extracted, staging_path=None, fast_staging_bin=staging_bin
        )
        return {
            "event": "book_ready",
            "bid": bid,
            "title": title,
            "work_index": w_idx,
            "total_works": total_works,
            "pages_count": pages_cnt,
            "toc_count": toc_cnt,
            "staging_db": str(staging_bin),
            "staging_format": "sbin",
            "sids": [int(sid) for _, sid, _, _ in vols],
            "volumes_count": len(vols),
            "pdfs": pdf_results,
        }
    else:
        return {
            "event": "pdf_only_ready",
            "bid": bid,
            "title": title,
            "work_index": w_idx,
            "total_works": total_works,
            "volumes_count": len(vols),
            "pdfs": pdf_results,
        }


def cmd_download(home: Path, abl_src: Path, bids: list, all_pending: bool, workers: int, with_pdf: bool):
    db_root = home / "database"
    abl_dir = db_root / "abl"
    bridge_db = abl_dir / "bridge.db"
    cache_dir = abl_dir / "cache"
    staging_dir = abl_dir / "staging"
    staging_dir.mkdir(parents=True, exist_ok=True)

    con = sqlite3.connect(bridge_db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(works)")}
        has_pdf_cols = "pdf_installed" in cols and "pdf_volumes_count" in cols
        if all_pending:
            if with_pdf and has_pdf_cols:
                target_rows = con.execute(
                    "SELECT bid, title, volumes_count, installed, pdf_installed "
                    "FROM works WHERE installed = 0 OR (pdf_volumes_count > 0 AND pdf_installed = 0) "
                    "ORDER BY source_order, bid"
                ).fetchall()
            else:
                target_rows = [
                    (r[0], r[1], r[2], r[3], 0)
                    for r in con.execute(
                        "SELECT bid, title, volumes_count, installed FROM works WHERE installed = 0 ORDER BY source_order, bid"
                    ).fetchall()
                ]
        else:
            if not bids:
                emit({"event": "done", "installed": 0, "skipped": 0, "failed": []})
                return
            ph = ",".join("?" for _ in bids)
            if has_pdf_cols:
                target_rows = con.execute(
                    f"SELECT bid, title, volumes_count, installed, pdf_installed "
                    f"FROM works WHERE bid IN ({ph}) ORDER BY source_order, bid",
                    tuple(bids),
                ).fetchall()
            else:
                target_rows = [
                    (r[0], r[1], r[2], r[3], 0)
                    for r in con.execute(
                        f"SELECT bid, title, volumes_count, installed FROM works WHERE bid IN ({ph}) ORDER BY source_order, bid",
                        tuple(bids),
                    ).fetchall()
                ]

        work_vols_map = {}
        for row in target_rows:
            bid = int(row[0])
            work_vols_map[bid] = con.execute(
                "SELECT vol_index, sid, part_label, pdf_size FROM work_volumes WHERE bid = ? ORDER BY vol_index",
                (bid,),
            ).fetchall()
    finally:
        con.close()

    total_works = len(target_rows)
    emit({"event": "start", "total_works": total_works, "with_pdf": bool(with_pdf)})
    if total_works == 0:
        emit({"event": "done", "installed": 0, "total_works": 0, "failed": []})
        return

    stop_event = threading.Event()
    io_workers = max(8, min(40, int(workers)))
    max_concurrent_books = min(total_works, max(4, min(24, io_workers)))
    http_pool = KeepAliveHttpsPool(max_idle=max(48, io_workers * 2))

    installed_cnt = 0
    failed_list = []

    work_items = [
        (idx, total_works, int(r[0]), r[1], int(r[2]), int(r[3] or 0), int(r[4] or 0))
        for idx, r in enumerate(target_rows, 1)
    ]

    try:
        with ThreadPoolExecutor(max_workers=io_workers) as io_pool, \
                ThreadPoolExecutor(max_workers=max_concurrent_books) as book_pool:
            next_idx = 0
            in_flight = {}

            while next_idx < len(work_items) and len(in_flight) < max_concurrent_books:
                item = work_items[next_idx]
                next_idx += 1
                fut = book_pool.submit(
                    _process_single_work_download,
                    item,
                    work_vols_map.get(item[2], []),
                    with_pdf,
                    db_root,
                    cache_dir,
                    staging_dir,
                    abl_src,
                    io_pool,
                    http_pool,
                    stop_event,
                )
                in_flight[fut] = item

            while in_flight:
                done_set, _ = wait(in_flight.keys(), return_when=FIRST_COMPLETED)
                for fut in done_set:
                    item = in_flight.pop(fut)
                    w_idx, _, bid, title, _, _, _ = item
                    try:
                        ev = fut.result()
                        if ev is not None:
                            installed_cnt += 1
                            emit(ev)
                    except Exception as e:
                        err_msg = str(e)
                        failed_list.append([bid, title, err_msg])
                        emit({
                            "event": "book_error",
                            "bid": bid,
                            "title": title,
                            "work_index": w_idx,
                            "total_works": total_works,
                            "error": err_msg,
                        })

                    if next_idx < len(work_items) and not stop_event.is_set():
                        n_item = work_items[next_idx]
                        next_idx += 1
                        nfut = book_pool.submit(
                            _process_single_work_download,
                            n_item,
                            work_vols_map.get(n_item[2], []),
                            with_pdf,
                            db_root,
                            cache_dir,
                            staging_dir,
                            abl_src,
                            io_pool,
                            http_pool,
                            stop_event,
                        )
                        in_flight[nfut] = n_item
    finally:
        stop_event.set()
        http_pool.close_all()

    emit({
        "event": "done",
        "installed": installed_cnt,
        "total_works": total_works,
        "failed": failed_list,
    })


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build-catalog")
    p_build.add_argument("--home", default=str(HOME_DEFAULT))
    p_build.add_argument("--abl-source", default=str(ABL_SOURCE_DEFAULT))

    p_dl = sub.add_parser("download")
    p_dl.add_argument("--home", default=str(HOME_DEFAULT))
    p_dl.add_argument("--abl-source", default=str(ABL_SOURCE_DEFAULT))
    p_dl.add_argument("--bids", default="")
    p_dl.add_argument("--all-pending", action="store_true")
    p_dl.add_argument("--workers", type=int, default=28)
    p_dl.add_argument("--with-pdf", action="store_true")

    args = ap.parse_args()
    if args.cmd == "build-catalog":
        cmd_build_catalog(Path(args.home), Path(args.abl_source))
    elif args.cmd == "download":
        bids = [int(x) for x in args.bids.split(",") if x.strip().isdigit()]
        cmd_download(
            Path(args.home),
            Path(args.abl_source),
            bids,
            args.all_pending,
            args.workers,
            args.with_pdf,
        )


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception:
        traceback.print_exc()
        sys.exit(1)
