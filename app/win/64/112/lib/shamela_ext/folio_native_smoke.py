"""Isolated mainwindow integration checks. Run in a dedicated Python 3.7.9 process.

Put lib and library.zip on PYTHONPATH, with compatible native dependencies for
the test OS first. The actual 3.5 widgets, resources and native tab methods are
used. Shell, indexing, catalogue writes, OCR probing and MCP services stay off.
"""
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from qtpy import QtCore as C, QtGui as G, QtWidgets as W

from .folio_smoke import pump, write_db
from . import bootstrap, ui_design_tokens


def exercise(folder):
    if sys.platform == "win32":
        # The frozen loader resolves dotted extensions (e.g. regex._regex) at
        # the top of lib. Provide that lookup in this standalone test only.
        from importlib import machinery, util

        class BundledExtensions:
            def find_spec(self, fullname, path=None, target=None):
                if "." in fullname:
                    for suffix in machinery.EXTENSION_SUFFIXES:
                        file = Path(__file__).resolve().parents[1] / (fullname + suffix)
                        if file.is_file():
                            return util.spec_from_file_location(fullname, str(file))
                return None

        sys.meta_path.insert(0, BundledExtensions())
    import qtresources
    install = Path(__file__).resolve().parents[2]
    qtresources.resourceFile = lambda: str(install / "shamela.rcc")
    import mainwindow as mw
    from across import Across
    from settings import Settings
    from . import shamela_sync, ui_add_books, ui_mcp_intelligence
    from .abl_bridge import downloader_ui

    class Monitor(C.QObject):
        enabledChanged = C.Signal(bool)
        enabled = False

    app = W.QApplication([])
    app.setLayoutDirection(C.Qt.RightToLeft)
    translator = C.QTranslator()
    assert translator.load(":/lang/ar.qm")
    app.installTranslator(translator)
    for name in ("VazirmatnShamela-Regular", "VazirmatnShamela-Bold", "Traditional Naskh"):
        G.QFontDatabase.addApplicationFont(":/fonts/%s.ttf" % name)
    app.setFont(G.QFont("Vazirmatn Shamela", 11))
    Across.home_directory = Across.bin_directory = folder
    Across.active_theme = "light"
    Across.os = "linux" if sys.platform != "win32" else "win"
    mw.show_startup_window = lambda *a, **kw: None
    mw._refreshShortcuts = lambda: None
    Settings.getValue = staticmethod(lambda key, *a: key == "show_main_toolbar_text")
    Settings.effectiveThemeValue = staticmethod(lambda: "light")
    shamela_sync.reconcile_indexed_books_on_startup = lambda: None
    shamela_sync.get_categories = lambda: [(1, "التفسير")]
    downloader_ui.ensure_startup_index = lambda *a: None
    downloader_ui.AhlulbaytDownloadDialog.reload_catalog = lambda self: None
    ui_mcp_intelligence.autostart_mcp_if_enabled = lambda: None
    ui_mcp_intelligence.McpIntelligenceDialog.refresh_status = lambda self: None
    ui_add_books.AddBooksDialog._probe_hardware_async = lambda self: None
    bootstrap._install_mainwindow_hooks()
    Across.app = SimpleNamespace(progress=mw.ProgressHub(app), updates=mw.UpdateChain(app),
                                 memoir_monitor=Monitor())
    root = Path(folder) / "database"
    (root / "user").mkdir(parents=True)
    write_db(root / "master.db", """
        CREATE TABLE category(category_id, category_name);
        INSERT INTO category VALUES(1,'التفسير');
        CREATE TABLE author(author_id INTEGER, author_name);
        CREATE TABLE book(book_id INTEGER PRIMARY KEY,book_name,book_category,main_author);
        INSERT INTO book VALUES(17,'كتاب الاختبار',1,NULL),(22,'قراءة جديدة',1,NULL);
    """)
    write_db(root / "user" / "data.db", """
        CREATE TABLE last_viewed(book_id,page_id,part,page,time,modified);
        INSERT INTO last_viewed VALUES(17,22,'1',19,1,1);
    """)
    win = mw.MainWindow(app)
    win.resize(1200, 760)
    win.show()
    app.processEvents()
    assert win.showAiSearch() is None
    assert win.memoir_capture_indicator.isHidden()
    assert not win.windowsButton.menu().menuAction().isVisible()
    hidden = bootstrap._HIDDEN_MAIN_ICONS.union({":/icons/email.png", ":/icons/donate.png"})
    for button in win.findChildren(W.QToolButton):
        if getattr(button, "_icon_path", "") in hidden:
            assert not button.isVisible()
    keys = {s.key().toString() for s in win.findChildren(W.QShortcut)}
    assert {"Ctrl+U", "F3", "F10", "Ctrl+Q", "Ctrl+N"} <= keys
    assert win._add_books_toolbar_button.objectName() == "shamelaExtAddBooksButton"
    assert win.searchLine.objectName() == "searchLine"
    assert win.update_toolbar.pdfButton is not None
    assert len(win.main_toolbar_buttons) == 7
    if ui_design_tokens.is_design_layer_enabled():
        home = win._folio_home
        assert win.mainArea.currentWidget() is home
        pump(lambda: len(home.stage.items) == 1)
        for width, height in ((900, 600), (1050, 730), (1920, 1080), (3840, 2160)):
            win.resize(width, height)
            app.processEvents()
            assert win.width() == width, (width, win.size(), win.minimumSize())
            assert home.filters.width() <= width, (width, home.filters.sizeHint())
            assert win.searchLine.width() >= 90
            assert all(b.isVisible() for b in win.main_toolbar_buttons)
        win.resize(1120, 680)
        app.processEvents()
        reader = W.QWidget()
        reader.book_id, reader.page_id = 22, 78
        reader.part, reader.page = "2", 71
        reader.textBrowser = W.QTextBrowser(reader)
        reader.closeTab = lambda: None
        win.showInTab(reader, G.QIcon(), "كتاب", "كتاب", None)
        assert win.mainArea.currentWidget() is win.dual
        assert not home.stage.timer.isActive()
        win._folio_bar.brand.click()
        assert win.mainArea.currentWidget() is home
        pump(lambda: len(home.stage.items) == 2)
        assert home.stage.items[0].book.page_id == 78
        win._folio_bar.brand.click()
        assert win.mainArea.currentWidget() is win.dual
        win.dual.first_widget.closeTab(0)
        assert win.mainArea.currentWidget() is home
        callbacks = []
        for name in ("showSelectBook", "showQuran", "showSearch", "controlPanel", "showOptions"):
            def record(self, checked=False, key=name):
                callbacks.append(key)
            setattr(mw.MainWindow, name, record)
        second = mw.MainWindow(app)
        second.show()
        pump(lambda: len(second._folio_home.volumes) == 1)
        assert second._folio_home is not home
        for i in (0, 1, 2, 4, 5):
            second.main_toolbar_buttons[i].click()
        assert callbacks == ["showSelectBook", "showQuran", "showSearch", "controlPanel", "showOptions"]
        second.hide()
        second.deleteLater()
    else:
        assert not hasattr(win, "_folio_home")
        assert win.mainArea.currentWidget() is win.imageLabel

    import sidebar
    import selectwidget
    import bookslist
    from . import ui_added_books_tab, ui_book_context_menu
    assert bookslist.BooksWidget._shamela_ext_ctx_patched
    assert selectwidget.SelectWidget._shamela_ext_added_tab_patched
    owner = W.QWidget()
    owner.book_id = None
    # Keep the title tree and main-script lookup out of the database-free sidebar fixture.
    sidebar.SideBar.showTitles = lambda self: None
    side = sidebar.SideBar(owner, None, owner)
    assert side.semanticButton.objectName() == "shamelaExtSemanticSearchButton"
    assert all(button.isHidden() for button in side.group.buttons()
               if getattr(button, "_icon_path", None) == ":/icons/annotation.png")
    side.semanticButton.click()
    assert side.pages.currentWidget() is side.semanticPanel
    for context in ("search", "select"):
        selector = W.QWidget()
        selector.context = context
        selector.group = W.QButtonGroup(selector)
        toolbar = selectwidget.FittingToolBar(selector)
        selected = []
        selector.showAddedBooks = lambda: selected.append(True)
        ui_added_books_tab._attach_added_books_tab(selector)
        button = selector._added_books_btn
        assert button.objectName() == "shamelaExtAddedBooksTabButton"
        button.click()
        assert selected == [True]
    (root / "abl").mkdir(exist_ok=True)
    write_db(root / "abl" / "bridge.db", """
        CREATE TABLE works(bid,title,installed,volumes_count);
        INSERT INTO works VALUES(17,'مثال',1,1),(500001,'شخصي',1,1);
    """)
    assert ui_book_context_menu._filter_installed_abl_books([17, 500001]) == [(17, "مثال")]
    win._add_books_toolbar_button.click()
    add = win._ext_add_books_dialog
    assert add.isVisible() and add.tabs.count() >= 3
    add.ed_title.setText("العنوان")
    add.hide()
    win._add_books_toolbar_button.click()
    assert win._ext_add_books_dialog is add and add.ed_title.text() == "العنوان"
    add.hide()
    win.update_toolbar.updateButton.click()
    assert win._ext_abl_download_dialog.isVisible()
    win._ext_abl_download_dialog.hide()
    win.main_toolbar_buttons[3].click()
    assert win._ext_mcp_dialog.isVisible()
    win._ext_mcp_dialog.hide()
    win.hide()
    win.deleteLater()
    C.QThreadPool.globalInstance().waitForDone(5000)
    C.QCoreApplication.sendPostedEvents(None, C.QEvent.DeferredDelete)
    print("PASS native toolbar, dialogs and navigation", C.qVersion(),
          "design", ui_design_tokens.is_design_layer_enabled())


if __name__ == "__main__":
    os.environ["SHAMELA_EXT_OFFLINE_COVERS"] = "1"
    errors = []
    sys.excepthook = lambda *exc: (errors.append(exc), sys.__excepthook__(*exc))
    with tempfile.TemporaryDirectory() as directory:
        exercise(directory)
    assert not errors, errors
