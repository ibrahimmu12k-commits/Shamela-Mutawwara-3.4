"""Bounded, cancellable cover lookup. Workers return detached QImages only."""
import hashlib
import json
import os
import re
import sqlite3
import ssl
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from qtpy import QtCore as C, QtGui as G

from .ui_recent_books import normalize, read_only

_MAX_BYTES = 8 * 1024 * 1024
_PDF_LOCK = threading.Lock()
_NETWORK = threading.BoundedSemaphore(3)
_HOSTS = ("www.googleapis.com", "books.google.com", "books.googleusercontent.com",
          "openlibrary.org", "covers.openlibrary.org", "archive.org",
          "commons.wikimedia.org", "upload.wikimedia.org")


def cache_key(book):
    digest = hashlib.sha256((book.title + "\n" + book.author).encode("utf-8")).hexdigest()
    return "%d-%s" % (book.id, digest[:20])


def _check_url(url):
    p = urlsplit(url)
    if (p.scheme != "https" or p.port not in (None, 443) or p.username is not None
            or not (p.hostname in _HOSTS or (p.hostname or "").endswith(".archive.org"))):
        raise ValueError("Unexpected cover URL")


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, limit):
    _check_url(url)
    import certifi
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    opener = urllib.request.build_opener(_Redirect(), urllib.request.HTTPSHandler(context=context))
    request = urllib.request.Request(url, headers={"User-Agent": "ShamelaFolio/3.5 (book covers)"})
    with opener.open(request, timeout=8) as response:
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Cover response too large")
        return data


def decode(data, remote=False):
    """Reject malformed, blank, truncated and oversized images before caching."""
    if not data or len(data) > _MAX_BYTES:
        return None
    raw = bytes(data)
    if remote:
        if raw.startswith(b"\xff\xd8"):
            if b"\xff\xd9" not in raw[-64:]:
                return None
        elif raw.startswith(b"\x89PNG"):
            if b"IEND" not in raw[-32:]:
                return None
        elif not (raw.startswith(b"RIFF") and raw[8:12] == b"WEBP"
                  and int.from_bytes(raw[4:8], "little") + 8 == len(raw)):
            return None
    buf = C.QBuffer()
    buf.setData(raw)
    buf.open(C.QIODevice.ReadOnly)
    size = G.QImageReader(buf).size()
    w, h = size.width(), size.height()
    if w < 48 or h < 56 or w * h > 20000000 or max(w, h) > 8000:
        return None
    if remote and (w < 350 or not 1.25 <= h / w <= 1.85):
        return None
    image = G.QImage()
    if not image.loadFromData(raw) or image.isNull():
        return None
    sample = image.scaled(20, 30, C.Qt.IgnoreAspectRatio, C.Qt.SmoothTransformation)
    values = [sample.pixelColor(x, y).lightness() for y in range(30) for x in range(20)
              if sample.pixelColor(x, y).alpha() > 100]
    if len(values) < 450 or max(values) - min(values) < 22:
        return None
    # A scanned blank board can have a high-contrast spine or scanner border.
    # Check the inner field independently, ignoring isolated dust and glare.
    center = sorted(sample.pixelColor(x, y).lightness()
                    for y in range(4, 26) for x in range(3, 17))
    if center[-6] - center[5] < 18:
        return None
    if image.width() > 1200 or image.height() > 1800:
        image = image.scaled(1200, 1800, C.Qt.KeepAspectRatio, C.Qt.SmoothTransformation)
    return image.convertToFormat(G.QImage.Format_RGB32)


def _native_paths(root, bid):
    # Native ABL multi-volume installs use author/title folders, including aliases.
    # Reuse the two native path helpers against a thread-local, read-only cursor.
    core = getattr(sys.modules.get("dbmanager"), "_CoreDb", None)
    if core is None or not hasattr(core, "pdfFiles") or not hasattr(core, "authorFolder"):
        return ()

    class Catalogue:
        authorFolder = core.authorFolder
        pdfFiles = core.pdfFiles

    try:
        with read_only(root / "master.db") as db:
            db.row_factory = sqlite3.Row
            catalog = Catalogue()
            catalog.db = db
            catalog.cur = db.cursor()
            return tuple(Path(entry["file"]) for entry in catalog.pdfFiles(bid)
                         if entry.get("file") and entry["file"].lower().endswith(".pdf"))
    except (OSError, ValueError, TypeError, sqlite3.Error, AttributeError, KeyError, IndexError):
        return ()


def _pdf_paths(root, book):
    for name in book.pdfs:
        path = Path(name.replace("\\", os.sep))
        if path.suffix.lower() == ".pdf":
            yield path if path.is_absolute() else root.parent / path
    yield from _native_paths(root, book.id)
    key = str(book.id)
    bucket = "%03d" % (book.id % 1000)
    for base in (root / "book", root.parent / "pdf", root / "pdf"):
        for folder in (base / bucket, base):
            yield folder / (key + ".pdf")
            sub = folder / key
            if sub.is_dir():
                yield from sorted(sub.glob("*.pdf"))[:1]


def _pdf_image(path):
    # PyMuPDF 1.22 does not support concurrent calls from multiple worker threads.
    with _PDF_LOCK:
        import fitz
        with fitz.open(str(path)) as doc:
            page = doc.load_page(0)
            scale = min(2.5, 2160.0 / max(page.rect.width, page.rect.height, 1))
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB,
                                  alpha=False)
            return decode(pix.tobytes("png"))


def _save(path, image):
    temp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=str(path.parent), delete=False) as handle:
            temp = handle.name
        if image.save(temp, "PNG"):
            os.replace(temp, str(path))
            temp = None
    except OSError:
        pass
    finally:
        if temp:
            try:
                os.unlink(temp)
            except OSError:
                pass


def _clean(text):
    return normalize(re.sub(r"[\(\[【].*?[\)\]】]|(?:الطبعة|طبعة|ط|ج)\s*\d+", " ", text))[:150]


def _matches(title, candidate):
    expected = set(title.split())
    found = set(normalize(candidate).split())
    return bool(expected) and len(expected & found) >= 0.75 * len(expected)


def _google_image(url):
    parts = urlsplit(url)
    params = dict(parse_qsl(parts.query))
    params.pop("edge", None)
    params["zoom"] = "3"
    return urlunsplit(("https", parts.netloc, parts.path, urlencode(params), ""))


def _candidates(provider, title, author, request):
    def search(url, params):
        return json.loads(request(url + "?" + urlencode(params), 1024 * 1024))

    query = (title + " " + author).strip()
    if provider == "google":
        data = search("https://www.googleapis.com/books/v1/volumes",
                      {"q": query, "maxResults": 6, "fields": "items(volumeInfo(title,imageLinks))"})
        for row in data.get("items", []):
            info = row.get("volumeInfo", {})
            if _matches(title, info.get("title")):
                links = info.get("imageLinks", {})
                for name in ("extraLarge", "large", "medium", "thumbnail", "smallThumbnail"):
                    if links.get(name):
                        yield _google_image(links[name])
                        break
    elif provider == "openlibrary":
        data = search("https://openlibrary.org/search.json",
                      {"q": query, "fields": "title,cover_i", "limit": 6})
        for row in data.get("docs", []):
            if row.get("cover_i") and _matches(title, row.get("title")):
                yield "https://covers.openlibrary.org/b/id/%d-L.jpg?default=false" % int(row["cover_i"])
    elif provider == "archive":
        q = 'mediatype:texts AND title:"%s"' % title
        if author:
            q += ' AND creator:"%s"' % author
        data = search("https://archive.org/advancedsearch.php",
                      {"q": q, "fl[]": "identifier,title", "rows": 6, "output": "json"})
        ids = [quote(row["identifier"], safe="") for row in data.get("response", {}).get("docs", [])
               if _matches(title, row.get("title"))]
        # services/img is frequently only a 180px thumbnail.
        for ident in ids[:4]:
            yield "https://archive.org/download/%s/page/cover_w900.jpg" % ident
        for ident in ids[:2]:
            yield "https://archive.org/services/img/" + ident
    else:
        data = search("https://commons.wikimedia.org/w/api.php", {
            "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
            "gsrsearch": query + " غلاف", "gsrlimit": 6, "prop": "imageinfo",
            "iiprop": "url", "iiurlwidth": 1000})
        for row in data.get("query", {}).get("pages", {}).values():
            if _matches(title, row.get("title")):
                for info in row.get("imageinfo", []):
                    yield info.get("thumburl") or info["url"]


class Covers:
    def __init__(self, home, request=fetch):
        self.root = Path(home) / "database"
        self.request = request
        self.misses = {}

    def path(self, book):
        return self.root / "user" / "cover_cache" / (cache_key(book) + ".png")

    def local(self, book):
        try:
            with read_only(self.root / "cover.db") as db:
                row = db.execute("SELECT cover FROM cover WHERE id=? AND length(cover)<=?",
                                 (book.id, _MAX_BYTES)).fetchone()
            if row:
                image = decode(row[0])
                if image is not None:
                    return image
        except (OSError, sqlite3.Error, TypeError):
            pass
        path = self.path(book)
        try:
            with path.open("rb") as stream:
                image = decode(stream.read(_MAX_BYTES + 1))
                if image is not None:
                    return image
        except OSError:
            pass
        for pdf in _pdf_paths(self.root, book):
            try:
                if pdf.is_file():
                    image = _pdf_image(pdf)
                    if image is not None:
                        _save(path, image)
                        return image
            except Exception:
                continue  # Damaged/encrypted PDF or an unavailable removable drive.
        return None

    def online(self, book, stop):
        key = cache_key(book)
        title, author = _clean(book.title), _clean(book.author)
        if (not title or os.environ.get("SHAMELA_EXT_OFFLINE_COVERS") == "1"
                or self.misses.get(key, 0) > time.monotonic()):
            return None
        with _NETWORK:
            for provider in ("google", "openlibrary", "archive", "commons"):
                if stop.is_set():
                    return None
                try:
                    for index, url in enumerate(_candidates(provider, title, author, self.request)):
                        if stop.is_set() or index >= (6 if provider == "archive" else 2):
                            break
                        try:
                            _check_url(url)
                            image = decode(self.request(url, _MAX_BYTES), remote=True)
                            if image is not None and not stop.is_set():
                                _save(self.path(book), image)
                                return image
                        except Exception:
                            continue
                except Exception:
                    continue
        if not stop.is_set():
            self.misses[key] = time.monotonic() + 900
        return None
