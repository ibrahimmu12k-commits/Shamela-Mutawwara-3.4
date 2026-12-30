"""Read-only Folio catalogue snapshot. No native DB connection crosses threads."""
import re
import sqlite3
import unicodedata
from collections import namedtuple
from contextlib import closing, nullcontext
from itertools import chain, islice
from pathlib import Path

Book = namedtuple("Book", "id title author category part page page_id pdfs")
FILTERS = ("الكل", "القرآن وعلومه", "الفقه الشيعي", "مصادر الحديث",
           "التفسير", "أصول الفقه", "الرجال والعقائد", "الكتب المضافة")
ADDED = len(FILTERS) - 1


def normalize(text):
    text = "".join(c for c in unicodedata.normalize("NFKD", str(text or ""))
                   if not unicodedata.combining(c) and c != "ـ")
    return " ".join(re.findall(r"\w+", text.lower()))


def group_for(name):
    text = normalize(name)
    for group, terms in ((1, ("قران",)), (5, ("اصول الفقه",)), (4, ("تفسير",)),
                         (6, ("رجال", "عقائد", "عقيدة", "كلام")),
                         (3, ("حديث",)), (2, ("فقه",))):
        if any(term in text for term in terms):
            return group
    return None


def read_only(path):
    uri = Path(path).absolute().as_uri() + "?mode=ro"
    return closing(sqlite3.connect(uri, uri=True, timeout=0.5))


def _columns(db, table):
    return {row[1] for row in db.execute("PRAGMA table_info(%s)" % table)}


def _personal(path, ids):
    if not path.is_file() or not ids:
        return {}
    try:
        with read_only(path) as db:
            fields = _columns(db, "layer1_sources")
            names = ("vault_pdf_path", "original_pdf_path", "shamela_pdf_rel", "book_uid")
            query = ("SELECT shamela_book_id,book_title,author_name,category_id,%s "
                     "FROM layer1_sources WHERE shamela_book_id IN (%s)") % (
                         ",".join(k if k in fields else "NULL" for k in names),
                         ",".join("?" for _ in ids))
            return {row[0]: row[1:] for row in db.execute(query, ids)}
    except sqlite3.Error:
        return {}  # Personal store may be absent or busy during import.


def _page(root, bid, page_id, part, page):
    try:
        if int(page_id or 0) > 0:
            return int(page_id)
    except (TypeError, ValueError):
        pass
    if page is not None:
        try:
            with read_only(root / "book" / ("%03d" % (bid % 1000)) / ("%d.db" % bid)) as db:
                row = db.execute("SELECT id FROM page WHERE page=? AND (? IS NULL OR part=?) "
                                 "ORDER BY id LIMIT 1", (page, part, part)).fetchone()
                if row:
                    return row[0]
        except sqlite3.Error:
            pass
    return 1


def read_recent(home, limit=32, live=()):
    root = Path(home) / "database"
    history = root / "user" / "data.db"
    books = []
    with read_only(root / "master.db") as db:
        categories = dict(db.execute("SELECT category_id,category_name FROM category"))
        if not history.is_file() and not live:
            return books, categories
        columns = _columns(db, "book")
        # showBook itself rejects entries that have since been evicted.
        installed = "major_ondisk" if "major_ondisk" in columns else "1"
        authors = "authors" if "authors" in columns else "NULL"
        select = ("SELECT book_name, book_category, main_author, %s, %s "
                  "FROM book WHERE book_id=?") % (authors, installed)
        with (read_only(history) if history.is_file() else nullcontext()) as user:
            rows = ()
            if user is not None:
                rows = user.execute("SELECT book_id, page_id, part, page FROM last_viewed "
                                    "ORDER BY COALESCE(modified, 0) DESC, COALESCE(time, 0) DESC")
            # The native DisplayBook commits last_viewed only in closeTab.
            rows = chain(live, rows)
            seen = set()
            while len(books) < min(limit, 32):
                batch = list(islice(rows, 64))
                if not batch:
                    break
                custom = _personal(root / "user" / "custom_books_ext.db",
                                   [r[0] for r in batch if isinstance(r[0], int) and r[0] >= 500000])
                for bid, page_id, part, page in batch:
                    if not isinstance(bid, int) or bid in seen:
                        continue
                    seen.add(bid)
                    row = db.execute(select, (bid,)).fetchone()
                    personal = custom.get(bid)
                    if (not row and not personal) or (row and not row[4]):
                        continue
                    title, category, aid, other, _ = row or (None,) * 5
                    author, paths = None, []
                    if personal:
                        name, author, cid, vault, original, linked, uid = personal
                        title, category = name or title, cid or category
                        paths = [p for p in (vault, original, linked) if p]
                        if uid and re.fullmatch(r"[\w-]+", uid):
                            paths.append(str(root / "user" / "custom_vault" / uid / "source_original.pdf"))
                    if not title:
                        continue
                    if not author:
                        for key in [aid] + re.findall(r"\d+", str(other or "")):
                            match = db.execute("SELECT author_name FROM author WHERE author_id=?",
                                               (key,)).fetchone()
                            if match and match[0]:
                                author = match[0]
                                break
                    books.append(Book(bid, title.strip(), author or "", category, part, page,
                                      _page(root, bid, page_id, part, page), tuple(paths)))
                    if len(books) >= min(limit, 32):
                        break
    return books, categories
