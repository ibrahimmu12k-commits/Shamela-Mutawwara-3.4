"""Run with CPython 3.7.9 and PySide2 5.15.2: python -m shamela_ext.folio_smoke.

Uses temporary databases, synthetic API responses and an in-memory PDF.
No internet access, GUI automation drivers or installed library are required.
"""
import gc
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
import weakref
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from qtpy import QtCore as C, QtGui as G, QtWidgets as W

from . import ui_design_tokens, ui_motion
from .ui_book_3d_stage import BookStage, Volume, spring
from .ui_cover_fetcher import Covers, decode
from .ui_folio_art import Qt, binding
from .ui_folio_home import FolioHome
from .ui_recent_books import ADDED, Book, group_for, read_recent

BOOK = Book(500001, "نَهج البلاغة (ط ٢)", "الشريف الرضي", 2, "٣", 71, 93, ())


def png(image):
    buf = C.QBuffer()
    buf.open(C.QIODevice.WriteOnly)
    assert image.save(buf, "PNG")
    return bytes(buf.data())


def pump(condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition():
        W.QApplication.processEvents()
        time.sleep(.003)
        if time.monotonic() > end:
            raise AssertionError("Timed out waiting for Qt")
    W.QApplication.processEvents()


def write_db(path, sql, args=()):
    with closing(sqlite3.connect(str(path))) as db:
        if args:
            db.execute(sql, args)
        else:
            db.executescript(sql)
        db.commit()


class FolioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = W.QApplication.instance() or W.QApplication([])
        font = Path(__file__).parent / "branding" / "Amiri-Bold.ttf"
        assert G.QFontDatabase.addApplicationFont(str(font)) >= 0
        cls.image = binding(BOOK)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / "database"
        self.user = self.root / "user"
        self.user.mkdir(parents=True)
        self.history = self.user / "data.db"
        self.covers = Covers(self.home)
        write_db(self.root / "master.db", """
            CREATE TABLE category(category_id,category_name);
            INSERT INTO category VALUES(1,'مصادر رجال الحديث'),(2,'مصادر التفسير عند الشيعة');
            CREATE TABLE author(author_id INTEGER,author_name);
            INSERT INTO author VALUES(77,'الشيخ');
            CREATE TABLE book(book_id INTEGER PRIMARY KEY,book_name,book_category,
                              authors,main_author,major_ondisk);
        """)
        write_db(self.history, "CREATE TABLE last_viewed(book_id,page_id,time,part,page,modified);")

    def fill(self, n):
        for i in range(n):
            bid = 500001 if i == 0 else i
            write_db(self.root / "master.db", "INSERT INTO book VALUES(?,?,1,'77',NULL,1)",
                     (bid, "كتاب %d" % bid))
            write_db(self.history, "INSERT INTO last_viewed VALUES(?,?,?,'1',?,?)",
                     (bid, i+2, i, i+1, n-i if i < 2 else None))
        write_db(self.user / "custom_books_ext.db", """
            CREATE TABLE layer1_sources(shamela_book_id,book_title,author_name,category_id,
                                        vault_pdf_path,original_pdf_path);
            INSERT INTO layer1_sources VALUES(500001,'عنوان مضاف','المؤلف',2,'vault.pdf','orig.pdf');
        """)

    def test_empty(self):
        self.assertEqual(read_recent(self.home)[0], [])
        self.assertFalse((self.user / "custom_books_ext.db").exists())

    def test_three_and_refresh(self):
        self.fill(3)
        books, categories = read_recent(self.home)
        self.assertEqual([v.id for v in books], [500001, 1, 2])
        self.assertEqual(books[0].title, "عنوان مضاف")
        self.assertEqual(books[0].pdfs, ("vault.pdf", "orig.pdf"))
        self.assertEqual(books[1].author, "الشيخ")
        self.assertEqual(group_for(categories[1]), 6)
        self.assertEqual(group_for(categories[2]), 4)
        write_db(self.history, "UPDATE last_viewed SET modified=20,page_id=88 WHERE book_id=2")
        self.assertEqual(read_recent(self.home)[0][0].page_id, 88)
        live, _ = read_recent(self.home, live=((1, 89, "2", 45),))
        self.assertEqual([v.id for v in live], [1, 2, 500001])
        self.assertEqual(live[0].page_id, 89)
        self.assertEqual(read_recent(self.home)[0][0].page_id, 88)

    def test_limit_evicted_and_page_fallback(self):
        self.fill(36)
        write_db(self.root / "master.db", "UPDATE book SET major_ondisk=0 WHERE book_id=35")
        write_db(self.history, "UPDATE last_viewed SET page_id=NULL WHERE book_id=1")
        folder = self.root / "book" / "001"
        folder.mkdir(parents=True)
        write_db(folder / "1.db", "CREATE TABLE page(id,part,page); INSERT INTO page VALUES(22,'1',2);")
        books, _ = read_recent(self.home)
        self.assertEqual(len(books), 32)
        self.assertEqual(books[1].page_id, 22)
        self.assertEqual(books[2].id, 34)

    def test_database_and_disk_cache(self):
        path = self.root / "cover.db"
        write_db(path, "CREATE TABLE cover(id,cover);")
        write_db(path, "INSERT INTO cover VALUES(?,?)", (BOOK.id, png(self.image)))
        self.assertEqual(self.covers.local(BOOK).size(), C.QSize(600, 900))
        dest = self.covers.path(BOOK)
        dest.parent.mkdir()
        dest.write_bytes(png(self.image.scaled(480, 720)))
        write_db(path, "DELETE FROM cover;")
        self.assertEqual(self.covers.local(BOOK).width(), 480)
        self.assertIsNone(self.covers.local(BOOK._replace(title="كتاب آخر")))

    def test_pdf_first_page(self):
        import fitz
        path = self.home / "pdf-test.pdf"
        with fitz.open() as doc:
            page = doc.new_page(width=360, height=540)
            page.insert_image(page.rect, stream=png(self.image))
            doc.new_page()
            doc.save(str(path))
        book = BOOK._replace(pdfs=(str(path),))
        self.assertEqual(self.covers.local(book).size(), C.QSize(900, 1350))
        self.assertTrue(self.covers.path(book).exists())

    def test_image_quality(self):
        blank = G.QImage(500, 750, G.QImage.Format_RGB32)
        blank.fill(Qt.white)
        board = blank.copy()
        paint = G.QPainter(board)
        paint.fillRect(0, 0, 45, 750, Qt.black)
        paint.end()
        for data in (b"html", png(blank), png(board), png(self.image)[:-40],
                     png(self.image.scaled(349, 450)), png(self.image.scaled(550, 550))):
            self.assertIsNone(decode(data, True))

    @patch.dict(os.environ, SHAMELA_EXT_OFFLINE_COVERS="0")
    def test_network_chain(self):
        calls = []
        def request(url, limit):
            calls.append(url)
            if "volumes?" in url:
                value = {"items": [{"volumeInfo": {"title": "نهج البلاغة", "imageLinks": {
                    "thumbnail": "http://books.google.com/test?edge=curl&zoom=1"}}}]}
            elif "search.json" in url:
                value = {"docs": [{"title": BOOK.title, "cover_i": 2}]}
            elif "advancedsearch" in url:
                value = {"response": {"docs": [{"title": BOOK.title, "identifier": "test"}]}}
            elif "api.php" in url:
                value = {"query": {"pages": {"1": {"title": "File:نهج البلاغة",
                         "imageinfo": [{"url": "https://upload.wikimedia.org/cover.png"}]}}}}
            elif "upload.wikimedia.org" in url:
                return png(self.image)
            else:
                return png(self.image.scaled(160, 240))
            return json.dumps(value).encode("utf-8")
        self.covers.request = request
        result = self.covers.online(BOOK, threading.Event())
        self.assertEqual(result.size(), self.image.size())
        self.assertIn("https://books.google.com/test?zoom=3", calls)
        self.assertTrue(any("/b/id/2-L" in url for url in calls))
        self.assertTrue(any("/page/cover" in url for url in calls))
        self.assertTrue(self.covers.path(BOOK).exists())

    def test_offline_and_cancel(self):
        def offline(url, limit):
            raise OSError("offline")
        self.covers.request = offline
        with patch.dict(os.environ, SHAMELA_EXT_OFFLINE_COVERS="0"):
            self.assertIsNone(self.covers.online(BOOK, threading.Event()))
        # Compare the complete cover twice with the same Qt glyph cache state.
        current = binding(BOOK)
        self.assertEqual(current, binding(BOOK))
        # The frame and ID-based color also stay identical across Qt font cache resets.
        self.assertEqual(self.image.copy(0, 0, 600, 260), current.copy(0, 0, 600, 260))
        self.assertIsNotNone(decode(png(self.image)))
        stop = threading.Event()
        stop.set()
        self.assertIsNone(self.covers.online(BOOK, stop))

    def test_spring_and_accessibility(self):
        y = v = 0.
        for _ in range(150):
            y, v = spring(y, v, 220, 1/60.)
        self.assertEqual((y, v), (220, 0.))
        with patch.dict(os.environ, SHAMELA_EXT_FORCE_HIGH_CONTRAST="1"):
            self.assertFalse(ui_design_tokens.is_design_layer_enabled())
        with patch.dict(os.environ, SHAMELA_EXT_DISABLE_DESIGN="1"):
            self.assertFalse(ui_design_tokens.is_design_layer_enabled())
        with patch.dict(os.environ, SHAMELA_EXT_REDUCE_MOTION="1", SHAMELA_EXT_FORCE_MOTION="1"):
            self.assertFalse(ui_motion.animations_enabled())

    @patch.dict(os.environ, SHAMELA_EXT_REDUCE_MOTION="1", SHAMELA_EXT_OFFLINE_COVERS="1")
    def test_home_filter_click_refresh(self):
        self.fill(3)
        window = W.QWidget()
        window.mainArea = W.QStackedWidget(window)
        window.resize(980, 600)
        window.mainArea.resize(window.size())
        home = FolioHome(window, self.home)
        window.mainArea.addWidget(home)
        calls = []
        window.showBook = lambda bid, pid: calls.append((bid, pid))
        window.show()
        pump(lambda: len(home.stage.poses) == 3)
        home.buttons[ADDED].click()
        self.app.processEvents()
        self.assertFalse(home.stage.timer.isActive())
        self.assertEqual(len(home.stage.items), 1)
        pos = home.stage.poses[0].center
        home.stage.press(pos)
        home.stage.release(pos)
        self.assertEqual(calls, [(500001, 2)])
        window.hide()
        write_db(self.history, "UPDATE last_viewed SET modified=100,page_id=42 WHERE book_id=1")
        window.show()
        pump(lambda: home.stage.items[0].book.id == 1)
        self.assertEqual(home.stage.items[0].book.page_id, 42)
        window.hide()
        window.deleteLater()
        C.QCoreApplication.sendPostedEvents(None, C.QEvent.DeferredDelete)

    @patch.dict(os.environ, SHAMELA_EXT_FORCE_MOTION="1", SHAMELA_EXT_REDUCE_MOTION="0")
    def test_stage_hit_and_hover(self):
        window = W.QWidget()
        window.resize(1280, 700)
        stage = BookStage(window)
        stage.resize(window.size())
        window.show()
        stage.display([Volume(BOOK._replace(id=i), self.image) for i in range(32)])
        stage.started -= 3
        self.app.processEvents()
        self.assertEqual(len(stage.poses), 32)
        self.assertEqual(stage.hit(C.QPointF(0, 0)), -1)
        hits = {stage.hit(C.QPointF(x, 500)) for x in range(0, 1280, 3)}
        self.assertTrue(set(range(32)).issubset(hits))
        pos = stage.poses[-1].center
        stage.point_at(pos)
        for _ in range(90):
            stage.last_tick -= .016
            stage.advance()
        self.app.processEvents()
        self.assertGreater(stage.items[0].height, stage.items[1].height)
        self.assertGreater(stage.items[1].height, stage.items[-1].height)
        self.assertLess(stage.poses[-1].polygon.boundingRect().top(), 180)
        self.assertEqual(stage.hit(stage.poses[-1].center), 0)
        window.showMinimized()
        self.app.processEvents()
        self.assertFalse(stage.timer.isActive() or stage.idle.isActive())
        window.hide()
        window.deleteLater()
        C.QCoreApplication.sendPostedEvents(None, C.QEvent.DeferredDelete)

    @patch.dict(os.environ, SHAMELA_EXT_FORCE_MOTION="1", SHAMELA_EXT_REDUCE_MOTION="0")
    def test_fifty_cycles(self):
        refs = []
        for i in range(50):
            host = W.QWidget()
            host.resize(900, 600)
            stage = BookStage(host)
            stage.resize(host.size())
            stage.display([Volume(BOOK, self.image)])
            stage.started -= 3
            host.show()
            self.app.processEvents()
            self.assertTrue(stage.timer.isActive())
            host.close()
            self.assertFalse(stage.timer.isActive() or stage.idle.isActive())
            refs.extend(weakref.ref(obj) for obj in (stage, stage.timer, stage.idle, stage.items[0]))
            host.deleteLater()
            C.QCoreApplication.sendPostedEvents(None, C.QEvent.DeferredDelete)
            del host, stage
        gc.collect()
        self.assertEqual(sum(ref() is not None for ref in refs), 0)


if __name__ == "__main__":
    unittest.main()
