"""An extra page of MainWindow.mainArea, independent of native session/tab ownership."""
import os
import queue
import threading
import traceback
from functools import partial
from types import MethodType

from qtpy import QtCore as C, QtGui as G, QtWidgets as W

from . import ui_design_tokens as tokens, ui_motion
from .ui_book_3d_stage import BookStage, Volume, ease
from .ui_cover_fetcher import Covers, cache_key
from .ui_folio_art import Rect, Qt, arabic_font, binding
from .ui_recent_books import ADDED, FILTERS, group_for, read_recent


class _Delivery(C.QObject):
    # The relay has no window parent. Qt drops queued calls to a destroyed receiver.
    snapshot = C.Signal(object, object, object, object)
    image = C.Signal(object, str, object)


def _web_jobs(delivery, stop, covers, pending):
    while not stop.is_set():
        try:
            book = pending.get_nowait()
        except queue.Empty:
            return
        image = covers.online(book, stop)
        if image is not None and not stop.is_set():
            delivery.image.emit(stop, cache_key(book), image)


def _load(delivery, stop, covers, existing, live):
    try:
        books, categories = read_recent(covers.root.parent, live=live)
        art = {}
        for book in books:
            if stop.is_set():
                return
            key = cache_key(book)
            if key not in existing:
                art[key] = binding(book)
        delivery.snapshot.emit(stop, books, categories, art)
    except Exception:
        traceback.print_exc()
        delivery.snapshot.emit(stop, None, {}, {})
        return
    pending = queue.Queue()
    for book in books:
        if stop.is_set():
            return
        key = cache_key(book)
        if existing.get(key, False):
            continue
        try:
            image = covers.local(book)
        except Exception:
            image = None
        if image is None:
            pending.put(book)
        elif not stop.is_set():
            delivery.image.emit(stop, key, image)
    for _ in range(min(2, pending.qsize())):
        threading.Thread(target=_web_jobs, args=(delivery, stop, covers, pending),
                         name="folio-web", daemon=True).start()


class _LocalJob(C.QRunnable):
    """Qt font shaping caches require a QThread even with a detached image."""
    def __init__(self, *args):
        super().__init__()
        self.args = args

    def run(self):
        _load(*self.args)


class FilterButton(W.QPushButton):
    browse = C.Signal()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.browse.emit()
        else:
            super().mouseDoubleClickEvent(event)


class FolioHome(W.QWidget):
    def __init__(self, window, home):
        super().__init__(window.mainArea)
        self.setObjectName("shamelaExtFolioHome")
        self.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Ignored)
        self.setLayoutDirection(Qt.RightToLeft)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.background = None
        self.covers = Covers(home)
        self.stop = threading.Event()
        self._active = [self.stop]
        self.destroyed.connect(lambda obj=None, active=self._active: active[0].set())
        self.volumes = {}
        self.loaded = set()
        self.recent_tabs = []
        self.categories = {}
        self.current = 0
        self.message = "جارٍ استعادة آخر قراءاتك…"
        self.filters = W.QWidget(self)
        self.filters.setStyleSheet("""
            QPushButton { color:#CCC9C5; border:0; background:transparent;
                          padding:4px 1px; border-bottom:2px solid transparent; }
            QPushButton:checked { color:white; border-bottom:2px solid #B8A58A; }
            QPushButton:hover, QPushButton:focus { color:#E7CDA7; border-bottom:2px solid #8B785F; }
        """)
        row = W.QHBoxLayout(self.filters)
        row.setContentsMargins(0, 0, 0, 0)
        self.buttons = []
        for index, name in enumerate(FILTERS):
            button = FilterButton(name)
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(partial(self.filter_books, index))
            button.browse.connect(partial(self.browse, index))
            button.setMouseTracking(True)
            button.installEventFilter(self)
            row.addWidget(button)
            self.buttons.append(button)
        self.buttons[0].setChecked(True)
        self.explore = W.QPushButton("تصفّح الكتب", self)
        self.explore.clicked.connect(self.explore_current)
        self.explore.setCursor(Qt.PointingHandCursor)
        self.explore.setStyleSheet("""
            QPushButton { color:#F2E8D9; background:#15130F; border:1px solid #907858;
                          border-radius:20px; padding:6px 26px; font-size:15px; }
            QPushButton:hover, QPushButton:focus { color:black; background:#EAD9BB; }
        """)
        self.explore.hide()
        self.stage = BookStage(self)
        self.stage.activate.connect(self.open_book)
        self.intro = C.QVariantAnimation(self)
        self.intro.setStartValue(0.)
        self.intro.setEndValue(1.)
        self.intro.setDuration(1310)
        self.intro.valueChanged.connect(self._progress)
        self.progress = 1.
        self.window().installEventFilter(self)

    def _progress(self, t):
        self.progress = t
        self._place_filters()
        self.update()

    def _place_filters(self):
        self.filters.move((self.width()-self.filters.width())//2, round(
            self.height()*.401 - self.filters.height()/2 + 15*(1-ease(self.progress*1.45))))
        self.explore.move((self.width()-self.explore.width())//2, int(self.height()*.746))

    def resizeEvent(self, event):
        self.background = None
        self.stage.setGeometry(self.rect())
        self.explore.resize(162, 42)
        self.filters.layout().setSpacing(max(6, min(45, self.width()//48)))
        size = min(21, max(12, int(self.width()/87)))
        while size >= 10:
            font = self.font()
            font.setPixelSize(size)
            for button in self.buttons:
                button.setFont(font)
            self.filters.layout().invalidate()
            if self.filters.sizeHint().width() <= self.width()-30:
                break
            size -= 1
        self.filters.resize(self.filters.sizeHint())
        self._place_filters()

    def showEvent(self, event):
        self.refresh()
        if ui_motion.animations_enabled() and not self.window().isMinimized():
            ui_motion.fade_navigation(self.filters)
            self.intro.start()
        else:
            self._progress(1.)

    def hideEvent(self, event):
        self.stop.set()
        self.background = None
        self.intro.stop()

    @C.Slot(int)
    def reader_changed(self, index):
        pane = self.sender()
        if index < 0 or pane is None:
            return
        reader = pane.widget(index)
        bid = getattr(reader, "book_id", None)
        if bid and hasattr(reader, "page_id"):
            self.recent_tabs = [bid] + [key for key in self.recent_tabs if key != bid][:31]
            tokens.style_reader_page(reader)

    def _live_pages(self):
        dual = getattr(self.window(), "dual", None)
        if dual is None:
            return ()
        # Copy only immutable values here. Workers never inspect native Qt tabs.
        pages = {}
        for pane in (dual.first_widget, dual.second_widget):
            for index in range(pane.count()):
                reader = pane.widget(index)
                bid = getattr(reader, "book_id", None)
                page_id = getattr(reader, "page_id", None)
                if bid and page_id and (bid not in pages or index == pane.currentIndex()):
                    pages[bid] = (bid, page_id, getattr(reader, "part", None),
                                  getattr(reader, "page", None))
        order = self.recent_tabs + [key for key in pages if key not in self.recent_tabs]
        return tuple(pages[key] for key in order if key in pages)

    def refresh(self):
        self.stop.set()
        self.stop = threading.Event()
        self._active[0] = self.stop
        relay = _Delivery()
        relay.snapshot.connect(self._snapshot, Qt.QueuedConnection)
        relay.image.connect(self._image, Qt.QueuedConnection)
        existing = {key: key in self.loaded for key in self.volumes}
        C.QThreadPool.globalInstance().start(_LocalJob(relay, self.stop, self.covers, existing, self._live_pages()))

    @C.Slot(object, object, object, object)
    def _snapshot(self, stop, books, categories, art):
        if stop is not self.stop or stop.is_set():
            return
        if books is None:
            self.stage.display([])
            self.background = None
            self.message = "تعذّرت قراءة السجل الآن"
            self.explore.show()
            self.update()
            return
        volumes = {}
        for book in books:
            key = cache_key(book)
            item = self.volumes.get(key)
            if item is None:
                item = Volume(book, art[key])
            item.book = book
            volumes[key] = item
        self.volumes = volumes
        self.loaded.intersection_update(volumes)
        self.categories = categories
        self.current = 0
        self.buttons[0].setChecked(True)
        self.filter_books(0)

    @C.Slot(object, str, object)
    def _image(self, stop, key, image):
        if stop is not self.stop or stop.is_set() or key not in self.volumes:
            return
        self.loaded.add(key)
        item = self.volumes[key]
        item.replace(image, self.stage.motion and item in self.stage.items)
        self.stage.wake()

    def filter_books(self, index, clicked=False):
        self.current = index
        self.buttons[index].setChecked(True)
        items = [v for v in self.volumes.values() if not index
                 or (index == ADDED and v.book.id >= 500000)
                 or group_for(self.categories.get(v.book.category)) == index]
        self.background = None
        self.stage.display(items)
        self.message = "" if items else ("لم تقرأ كتابًا من هذا القسم بعد" if index else
                                         "ستجد هنا آخر الكتب التي تفتحها")
        self.explore.setVisible(not items)
        self.update()
        if clicked and not items and index:
            self.browse(index)

    def explore_current(self):
        self.browse(self.current)

    def browse(self, index):
        window = self.window()
        window.showSelectBook()
        if not index:
            return
        selector = window.select_window.select_widget
        if index == ADDED:
            selector.showAddedBooks()
            return
        selector.showCategories()
        panel = selector.categories
        if panel.line.text():
            panel.line.clear()
            panel.updateLine()
        for row, record in enumerate(panel.view.model().source or []):
            if group_for(self.categories.get(record[0])) == index:
                panel.view.setCurrentIndex(panel.view.model().index(row, 0))
                panel.view.selectRow(row)
                break

    @C.Slot(object)
    def open_book(self, book):
        window = self.window()
        if window.showBook(book.id, book.page_id) is None and window.mainArea.currentWidget() is self:
            self.refresh()

    def eventFilter(self, obj, event):
        if event.type() == C.QEvent.WindowStateChange and obj.isMinimized():
            self.intro.stop()
            self._progress(1.)
        elif isinstance(obj, FilterButton):
            if event.type() == C.QEvent.Enter:
                if self.stage.hit(self.mapFromGlobal(G.QCursor.pos())) < 0:
                    self.stage.point_at(None)
            elif event.type() in (C.QEvent.MouseMove, C.QEvent.MouseButtonPress,
                                  C.QEvent.MouseButtonRelease, C.QEvent.MouseButtonDblClick):
                point = obj.mapTo(self, event.pos())
                if self.stage.hit(point) >= 0:
                    if event.type() == C.QEvent.MouseMove:
                        self.stage.point_at(point)
                    elif event.button() == Qt.LeftButton:
                        if event.type() == C.QEvent.MouseButtonRelease:
                            self.stage.release(point)
                        else:
                            self.stage.press(point)
                    return True
                if event.type() == C.QEvent.MouseMove:
                    self.stage.point_at(None)
        return False

    def mouseMoveEvent(self, event):
        self.stage.point_at(event.pos())

    def leaveEvent(self, event):
        self.stage.point_at(None)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.stage.press(event.pos())

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.stage.release(event.pos())
        elif event.button() == Qt.RightButton:
            self.window().showSearch()

    def paintEvent(self, event):
        p = G.QPainter(self)
        try:
            w, h = self.width(), self.height()
            if self.background is None:
                self.background = G.QPixmap(self.size())
                self.background.fill(Qt.black)
                bg = G.QPainter(self.background)
                bg.translate(w*.5, h*.79)
                bg.scale(w*.63, h*.46)
                light = G.QRadialGradient(0., 0., 1.)
                light.setColorAt(0., G.QColor("#28231F"))
                light.setColorAt(1., G.QColor("#000000"))
                bg.fillRect(Rect(-1, -1, 2, 2), light)
                bg.resetTransform()
                for x, y, size in self.stage.layout_positions():
                    bg.save()
                    bg.translate(x, y + size*.756)
                    bg.scale(size, size*.15)
                    shadow = G.QRadialGradient(0, 0, .69)
                    shadow.setColorAt(0, G.QColor(0, 0, 0, 205))
                    shadow.setColorAt(1, G.QColor(0, 0, 0, 0))
                    bg.fillRect(Rect(-.7, -.7, 1.4, 1.4), shadow)
                    bg.restore()
                bg.end()
            p.drawPixmap(0, 0, self.background)
            p.setRenderHints(G.QPainter.Antialiasing | G.QPainter.TextAntialiasing)
            if not self.message and event.rect().top() > h*.37:
                return
            title = "كتبي الأخيرة"
            font = arabic_font(180, True)
            bounds = G.QFontMetricsF(font).tightBoundingRect(title)
            font.setPixelSize(max(16, int(180*min(w*.67/bounds.width(), h*.284/bounds.height()))))
            bounds = G.QFontMetricsF(font).tightBoundingRect(title)
            p.setFont(font)
            p.setPen(Qt.white)
            progress = ease(self.progress)
            p.setOpacity(progress)
            p.drawText(C.QPointF(w*.5-bounds.center().x(), h*.197-bounds.center().y()
                                 + 32*(1.-progress)), title)
            if self.message:
                p.setFont(arabic_font(min(42, h*.053)))
                p.setPen(G.QColor("#DED1BD"))
                p.drawText(Rect(0, h*.555, w, h*.15), int(Qt.AlignCenter), self.message)
        finally:
            p.end()


class Brand(W.QAbstractButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("المكتبة الشيعية الشاملة • الرئيسية وألسنة القراءة")
        self.setToolTip("كتبي الأخيرة / العودة إلى القراءة")
        self.setFocusPolicy(Qt.StrongFocus)
        asset = os.path.join(os.path.dirname(__file__), "branding", "quill")
        self.seal = None
        self.icon_file = G.QIcon(asset + ".png")
        try:
            from qtpy.QtSvg import QSvgRenderer
            with open(asset + ".svg", "rb") as handle:
                svg = handle.read()
            for color, tint in ((b"#15375e", b"#B8A58A"), (b"#fff8e8", b"#17130F"),
                                (b"#173960", b"#D2BDA0"), (b"#cba46a", b"#4D3D2E"),
                                (b"#d4a159", b"#4D3D2E"), (b"#c69554", b"#684F35")):
                svg = svg.replace(color, tint)
            self.seal = QSvgRenderer(C.QByteArray(svg), self)
        except (ImportError, OSError):
            pass
        self.setFixedSize(211, 58)

    def paintEvent(self, event):
        p = G.QPainter(self)
        try:
            p.setRenderHints(G.QPainter.Antialiasing | G.QPainter.TextAntialiasing)
            if self.seal is not None and self.seal.isValid():
                self.seal.render(p, Rect(self.width()-45, 8, 42, 42))
            else:
                self.icon_file.paint(p, self.width()-45, 8, 42, 42)
            if self.width() > 60:
                p.setPen(G.QColor("#FFFFFF"))
                p.setFont(arabic_font(19, True))
                p.drawText(Rect(0, 2, self.width()-54, 32),
                           int(Qt.AlignRight | Qt.AlignVCenter), "المكتبة الشيعية الشاملة")
                p.setFont(arabic_font(14))
                p.setPen(G.QColor("#CCB393"))
                p.drawText(Rect(0, 29, self.width()-54, 24),
                           int(Qt.AlignRight | Qt.AlignVCenter), "الإصدار 3.5")
            if self.hasFocus() or self.underMouse():
                p.setPen(G.QColor("#B8A58A"))
                p.drawLine(8, 56, self.width()-8, 56)
        finally:
            p.end()


def _search_placeholder(line):
    # The native LineEdit normally resets this role to the application-wide palette.
    palette = line.palette()
    color = G.QColor("#B8B3AF")
    if palette.color(G.QPalette.PlaceholderText) != color:
        palette.setColor(G.QPalette.PlaceholderText, color)
        line.setPalette(palette)


class Navigation(W.QWidget):
    """Keep the original toolbar, including search modes, badge, progress and PDF button."""
    def __init__(self, window, home):
        super().__init__(window)
        self.home = home
        self.setLayoutDirection(Qt.RightToLeft)
        self.setObjectName("shamelaExtFolioBar")
        self.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet("#shamelaExtFolioBar {background:#000000;}")
        self.brand = Brand(self)
        self.brand.clicked.connect(self.toggle)
        self.update_bar = window.update_toolbar
        self.search = window.searchLine
        self.buttons = list(window.main_toolbar_buttons)
        self.add = window._add_books_toolbar_button
        self.download = W.QPushButton("تنزيل الكتب", self)
        self.download.clicked.connect(self.update_bar.updateButton.click)
        self.download.setCursor(Qt.PointingHandCursor)
        self.download.setStyleSheet("QPushButton {color:#EEEAE4; background:transparent;"
                                    "border:0; font-size:14px;} QPushButton:hover,"
                                    "QPushButton:focus {color:#D2B995;}")
        self.badge = W.QLabel(self)
        self.badge.setStyleSheet("color:#F2DBB5; background:#3C3022; padding:1px 6px;"
                                 "font-size:12px; border-radius:9px;")
        self.badge.setFixedHeight(20)
        self.badge.setAlignment(Qt.AlignCenter)
        self.badge.setAccessibleName("عدد الكتب المنصّبة")
        self.update_bar.chain.stateChanged.connect(self.refresh_count)
        self.refresh_count()

    def refresh_count(self):
        count = getattr(self.update_bar.chain, "folio_installed", None)
        self.badge.setText(str(count) if count is not None else "")
        self.badge.setToolTip(self.update_bar.updateButton.toolTip())

    def mount(self, root, index):
        upper = root.takeAt(index).layout()
        upper.setParent(None)
        self.setLayout(upper)
        root.insertWidget(index, self)
        upper.removeWidget(self.add)
        upper.insertWidget(0, self.brand)
        upper.insertStretch(1, 1)
        upper.addWidget(self.add)
        self.update_bar.layout().setSpacing(3)
        row = self.update_bar.layout()
        row.removeWidget(self.update_bar.updateButton)
        row.insertWidget(0, self.badge)
        row.insertWidget(0, self.update_bar.updateButton)
        row.insertWidget(0, self.download)
        self.search.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Fixed)
        if hasattr(self.search, "_syncPlaceholderPalette"):
            self.search._syncPlaceholderPalette = MethodType(_search_placeholder, self.search)
        _search_placeholder(self.search)
        self.search.setStyleSheet("""
            QLineEdit {font-size:14px; color:white; background:#151515; border:1px solid #393735;
                       padding:5px 11px; border-radius:15px; selection-background-color:#735D44;}
            QLineEdit:focus {border-color:#C6AE90;}
        """)
        self.window().searchModeButton.setStyleSheet(
            "QToolButton {background:#292622; color:white; border:none; border-radius:7px;}"
            "QToolButton::menu-indicator {image:none; width:0px;}")
        for button in self.buttons:
            button.setProperty("folioNavigation", True)
            button.setCursor(Qt.PointingHandCursor)
            tokens.style_toolbar_button(button, button is self.add)
            if button is self.add or button.toolButtonStyle() != Qt.ToolButtonIconOnly:
                button.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.show()
        self.adjust_spacing()
        if ui_motion.animations_enabled():
            ui_motion.fade_navigation(self)

    def adjust_spacing(self):
        if self.layout() is None:
            return
        w = self.window().width()
        margins = max(8, min(130, int((w-860)*.106)))
        self.layout().setContentsMargins(margins, 5, margins, 5)
        self.layout().setSpacing(max(2, min(26, (w-845)//24)))
        self.brand.setFixedWidth(211 if w >= 990 else (195 if w >= 900 else 50))
        self.download.setVisible(w >= 990)
        self.badge.setVisible(w >= 820 and bool(self.badge.text()))
        self.search.setMaximumWidth(max(120, min(285, int(w*.183))))
        self.search.setMinimumWidth(104 if w < 1090 else min(235, int(w*.16)))

    def resizeEvent(self, event):
        self.adjust_spacing()

    def toggle(self):
        window = self.window()
        if window.mainArea.currentWidget() is self.home:
            if window.dual.first_widget.count() or window.dual.second_widget.count():
                window.mainArea.setCurrentWidget(window.dual)
                window.dual.setFocus()
            else:
                window.showSelectBook()
        else:
            window.mainArea.setCurrentWidget(self.home)

    @C.Slot(int)
    def page_changed(self, index):
        window = self.window()
        if window.mainArea.currentWidget() is window.dual:
            ui_motion.reveal_reader(window.mainArea)
        elif window.mainArea.currentWidget() is window.imageLabel:
            window.mainArea.setCurrentWidget(self.home)


_font_id = None


def install(window, home_dir):
    global _font_id
    if not tokens.is_design_layer_enabled() or hasattr(window, "_folio_home"):
        return
    root = window.layout()
    index = next((i for i in range(root.count()) if root.itemAt(i).layout() is not None
                  and root.itemAt(i).layout().indexOf(window.update_toolbar) >= 0), None)
    if index is None:
        return
    if _font_id is None:
        asset = os.path.join(os.path.dirname(__file__), "branding", "Amiri-Bold.ttf")
        _font_id = G.QFontDatabase.addApplicationFont(asset)
    home = FolioHome(window, home_dir)
    bar = Navigation(window, home)
    bar.mount(root, index)
    window.setMinimumWidth(min(window.minimumWidth(), 900))
    window._folio_home = home
    window._folio_bar = bar
    window.mainArea.addWidget(home)
    window.mainArea.currentChanged.connect(bar.page_changed)
    window.mainArea.setCurrentWidget(home)
    for pane in (window.dual.first_widget, window.dual.second_widget):
        tokens.style_reader_tabs(pane.tabBar())
        pane.currentChanged.connect(home.reader_changed)
        for i in range(pane.count()):
            tokens.style_reader_page(pane.widget(i))
