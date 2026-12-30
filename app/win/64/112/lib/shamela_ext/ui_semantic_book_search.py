# -*- coding: utf-8 -*-
"""In-Book Semantic Search ("البحث بالمعنى") Sidebar Section for Opened Books (v3.3).

Non-destructively attaches a dedicated «البحث بالمعنى» tab inside Shamela's native
DisplayBook SideBar (`sidebar.SideBar`) right alongside the literal in-book search tab.
"""
from __future__ import print_function

import html
import traceback

from qtpy import QtCore as C
from qtpy import QtGui as G
from qtpy import QtWidgets as W

from shamela_ext import semantic_engine

_installed = False


class _SemanticSearchWorker(C.QThread):
    finished_search = C.Signal(int, dict, str)

    def __init__(self, req_id, book_id, query, parent=None):
        super(_SemanticSearchWorker, self).__init__(parent)
        self.req_id = int(req_id)
        self.book_id = int(book_id)
        self.query = str(query)
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            res = semantic_engine.search_book_by_meaning(
                self.book_id,
                self.query,
                cancel_fn=lambda: self._cancelled,
            )
            if not self._cancelled:
                self.finished_search.emit(self.req_id, res, "")
        except Exception:
            if not self._cancelled:
                self.finished_search.emit(self.req_id, {}, traceback.format_exc())


def _digits(value):
    return str(value).translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩"))


class _ResultDelegate(W.QStyledItemDelegate):
    """Paint on demand so long books do not allocate a QWidget per result."""

    def _content_width(self, option):
        # Unify measurement (sizeHint) and drawing (paint) width; reserve room for 3px tongue + padding
        parent_w = self.parent().viewport().width() if self.parent() is not None else 240
        rect_w = option.rect.width() if option.rect.width() > 20 else parent_w
        return max(60, min(parent_w, rect_w) - 18)

    def _document(self, option, index):
        data = index.data(C.Qt.UserRole)
        palette = option.palette
        try:
            from shamela_ext import ui_design_tokens
            design_on = ui_design_tokens.is_design_layer_enabled()
        except Exception:
            design_on = False
            ui_design_tokens = None

        try:
            from settings import Settings
            dark = Settings.effectiveThemeValue() == Settings.THEME_DARK
        except (ImportError, AttributeError):
            dark = palette.color(G.QPalette.Base).lightness() < 128

        if design_on and ui_design_tokens is not None:
            tok = ui_design_tokens.get_tokens(dark=dark, palette=palette)
            text = tok["ink"]
            mark_bg = tok["match"]
            mark_fg = tok["ink"]
            badge_bg = tok["selection"]
            badge_fg = tok["ink"]
            accent = tok["accent"]
            secondary = tok["secondary"]
            doc_margin = 7
        else:
            text = palette.color(G.QPalette.Text).name()
            badge_bg, accent, mark_bg = (
                ("#223f48", "#9ee6dc", "#604b16") if dark else ("#e1f2ef", "#125b55", "#ffe79c")
            )
            badge_fg = accent
            mark_fg = "#fff6cd" if dark else "#352700"
            secondary = accent
            doc_margin = 6

        doc = G.QTextDocument()
        doc.setDefaultFont(self.parent().font())
        doc.setDocumentMargin(doc_margin)
        doc.setTextWidth(self._content_width(option))
        doc.setDefaultStyleSheet(
            "body {color:%s; line-height:135%%} b {background-color:%s; color:%s; padding:0 2px} "
            ".badge {background-color:%s; color:%s; font-weight:600} "
            ".label {color:%s} .meta {color:%s}" % (
                text, mark_bg, mark_fg, badge_bg, badge_fg, accent, secondary
            )
        )
        doc.setHtml(
            '<body dir="rtl"><div dir="rtl"><span class="label">%s</span> '
            '<span class="badge">&nbsp;ج %s · ص %s&nbsp;</span> %s</div>'
            '<div dir="rtl">%s</div><div dir="rtl" class="meta">%s شاهد · صلة %s٪</div></body>'
            % (
                _digits(data["rank"]), html.escape(_digits(data["part"] or 1)),
                html.escape(_digits(data["printed_page"])), html.escape(data["chapter"]),
                data["snippet_html"], _digits(data["evidence"]), _digits(data["relevance_pct"])
            )
        )
        return doc

    def sizeHint(self, option, index):
        doc = self._document(option, index)
        fm = G.QFontMetrics(self.parent().font())
        # Preserve vertical room for Arabic diacritics (e.g. كِتَابٌ مُحَقَّقٌ)
        extra_h = max(8, fm.leading() + 8)
        size = doc.size().toSize()
        return C.QSize(size.width() + 10, size.height() + extra_h)

    def paint(self, painter, option, index):
        painter.save()
        try:
            try:
                from shamela_ext import ui_design_tokens
                design_on = ui_design_tokens.is_design_layer_enabled()
            except Exception:
                design_on = False
                ui_design_tokens = None

            if not design_on or ui_design_tokens is None:
                rect = option.rect.adjusted(1, 1, -1, -1)
                painter.setClipRect(rect)
                painter.fillRect(rect, option.palette.brush(G.QPalette.Base))
                role = G.QPalette.Highlight if option.state & W.QStyle.State_Selected else G.QPalette.Midlight
                painter.setPen(option.palette.color(role))
                painter.drawRoundedRect(rect, 5, 5)
                painter.translate(rect.topLeft())
                self._document(option, index).drawContents(painter)
                return

            try:
                from settings import Settings
                dark = Settings.effectiveThemeValue() == Settings.THEME_DARK
            except (ImportError, AttributeError):
                dark = option.palette.color(G.QPalette.Base).lightness() < 128

            tok = ui_design_tokens.get_tokens(dark=dark, palette=option.palette)
            is_selected = bool(option.state & W.QStyle.State_Selected)
            is_hover = bool(option.state & W.QStyle.State_MouseOver)
            is_focus = bool(option.state & W.QStyle.State_HasFocus)

            rect = option.rect.adjusted(2, 2, -2, -2)
            painter.setRenderHint(G.QPainter.Antialiasing, True)
            painter.setClipRect(rect)

            bg_hex = tok["selection"] if is_selected else (tok["hover"] if is_hover else tok["paper"])
            border_hex = tok["accent"] if is_selected else tok["border"]
            painter.setBrush(G.QColor(bg_hex))
            painter.setPen(G.QPen(G.QColor(border_hex), 1))
            painter.drawRoundedRect(rect, 6, 6)

            # RTL right-hand selection tongue (3px wide, accent color when selected, copper trace on hover)
            if is_selected or is_hover:
                tongue_color = G.QColor(tok["accent"] if is_selected else tok["copper"])
                tongue_rect = C.QRect(rect.right() - 3, rect.top() + 3, 3, max(4, rect.height() - 6))
                painter.fillRect(tongue_rect, tongue_color)

            # Independent 2px focus ring inset by 2px inside available space
            if is_focus:
                focus_rect = rect.adjusted(2, 2, -2, -2)
                painter.setBrush(C.Qt.NoBrush)
                painter.setPen(G.QPen(G.QColor(tok["accent"]), 2))
                painter.drawRoundedRect(focus_rect, 4, 4)

            # Translate leaving room for the 3px RTL tongue
            painter.translate(rect.topLeft() + C.QPoint(2, 2))
            self._document(option, index).drawContents(painter)
        finally:
            painter.restore()


class SemanticBookSearchWidget(W.QWidget):
    """Dedicated 'البحث بالمعنى' widget embedded inside DisplayBook's SideBar."""

    def __init__(self, owner, parent=None):
        super(SemanticBookSearchWidget, self).__init__(parent)
        self.owner = owner
        self.book_id = getattr(owner, "book_id", None)
        self._req_seq = 0
        self._worker = None

        self.setLayoutDirection(C.Qt.RightToLeft)
        root = W.QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # Title header
        title_lbl = W.QLabel("البحث بالمعنى داخل الكتاب")
        f = title_lbl.font()
        f.setBold(True)
        title_lbl.setFont(f)
        root.addWidget(title_lbl)

        # Input row
        in_lay = W.QHBoxLayout()
        in_lay.setSpacing(4)
        self.query_edit = W.QLineEdit()
        self.query_edit.setPlaceholderText("اكتب المعنى أو المسألة (مثال: بر الوالدين)...")
        self.query_edit.setClearButtonEnabled(True)
        self.query_edit.returnPressed.connect(self.start_search)
        in_lay.addWidget(self.query_edit, 1)

        self.btn_search = W.QPushButton("بحث")
        self.btn_search.setMinimumHeight(28)
        self.btn_search.clicked.connect(self.start_search)
        in_lay.addWidget(self.btn_search)
        root.addLayout(in_lay)

        # Status & concept expansion bar
        self.status_lbl = W.QLabel("ابحث بالمعنى أو المفهوم داخل الكتاب المفتوح بدقة عالية.")
        self.status_lbl.setWordWrap(True)
        root.addWidget(self.status_lbl)

        self.concepts_lbl = W.QLabel("")
        self.concepts_lbl.setWordWrap(True)
        self.concepts_lbl.setVisible(False)
        self.concepts_lbl.setTextFormat(C.Qt.PlainText)
        root.addWidget(self.concepts_lbl)

        # Results list
        self.results_list = W.QListWidget()
        try:
            from customs import QtFont
            from settings import Settings
            self.results_list.setFont(QtFont(Settings.getValue("font_search_tables")))
        except (ImportError, AttributeError, TypeError):
            self.results_list.setFont(self.font())
        self.results_list.setItemDelegate(_ResultDelegate(self.results_list))
        self.results_list.setLayoutMode(W.QListView.Batched)
        self.results_list.setResizeMode(W.QListView.Adjust)
        self.results_list.setVerticalScrollMode(W.QAbstractItemView.ScrollPerPixel)
        self.results_list.setSelectionMode(W.QAbstractItemView.SingleSelection)
        self.results_list.setHorizontalScrollBarPolicy(C.Qt.ScrollBarAlwaysOff)
        self.results_list.setSpacing(2)
        self.results_list.itemClicked.connect(self._on_item_activated)
        self.results_list.itemActivated.connect(self._on_item_activated)
        root.addWidget(self.results_list, 1)

        # Stage 3/5: Scoped surface, controls styling, and margin motion for SemanticBookSearchWidget
        try:
            from shamela_ext import ui_design_tokens, ui_motion
            ui_design_tokens.style_dialog_surface(self, role="semantic_panel")
            ui_design_tokens.style_push_button(self.btn_search, variant="primary")
            ui_design_tokens.style_status_banner(self.concepts_lbl, kind="info")
            ui_motion.attach_button_motion(self.btn_search)
            ui_motion.attach_panel_edge_motion(self)
        except Exception:
            traceback.print_exc()

    def setBook(self, book_id):
        if self.book_id == book_id:
            return
        self.book_id = book_id
        self._cancel_worker()
        self.results_list.clear()
        self.concepts_lbl.setVisible(False)
        self.status_lbl.setText("ابحث بالمعنى أو المفهوم داخل الكتاب المفتوح بدقة عالية.")

    def closeTab(self):
        self._cancel_worker()

    def resizeEvent(self, event):
        super(SemanticBookSearchWidget, self).resizeEvent(event)
        if hasattr(self, "results_list"):
            self.results_list.doItemsLayout()

    def _cancel_worker(self):
        self._req_seq += 1
        self.btn_search.setEnabled(True)
        w = self._worker
        self._worker = None
        if w is not None:
            w.cancel()
            w.wait()
            w.deleteLater()

    def start_search(self):
        q = self.query_edit.text().strip()
        if not q:
            self._cancel_worker()
            self.results_list.clear()
            self.concepts_lbl.setVisible(False)
            self.status_lbl.setText("أدخل عبارة أو معنى للبحث داخل هذا الكتاب.")
            return

        bid = getattr(self.owner, "book_id", None) or self.book_id
        if not bid:
            self.status_lbl.setText("لم يُحدد كتاب مفتوح حالياً.")
            return
        self.book_id = int(bid)

        self._cancel_worker()
        self._req_seq += 1
        req_id = self._req_seq

        self.btn_search.setEnabled(False)
        self.results_list.clear()
        self.status_lbl.setText("جاري البحث بالمعنى وتحليل السياق داخل الكتاب...")

        w = _SemanticSearchWorker(req_id, self.book_id, q, parent=self)
        w.finished_search.connect(self._on_search_finished, C.Qt.QueuedConnection)
        self._worker = w
        w.start()

    def _on_search_finished(self, req_id, payload, err_tb):
        if req_id != self._req_seq:
            return
        self.btn_search.setEnabled(True)
        if err_tb:
            self.status_lbl.setText("حدث خطأ أثناء البحث بالمعنى.")
            print(err_tb)
            return

        results = payload.get("results") or []
        elapsed_ms = float(payload.get("elapsed_ms") or 0.0)
        concepts_summary = payload.get("concepts_summary") or ""

        if concepts_summary:
            self.concepts_lbl.setText("المفاهيم المستهدفة: " + concepts_summary)
            self.concepts_lbl.setVisible(True)
        else:
            self.concepts_lbl.setVisible(False)

        self.results_list.clear()
        if not results:
            self.status_lbl.setText(
                "لم يتم العثور على مواضع دقيقة مطابقة لهذا المعنى داخل الكتاب ({:.0f} م.ث). "
                "جرّب عبارة أخرى أو استخدم * للواصق.".format(elapsed_ms)
            )
            return

        self.status_lbl.setText(
            "تم العثور على {} موضعاً مطابقاً للمعنى بدقة ({:.0f} م.ث) — انقر على أي نتيجة للانتقال للصفحة:".format(
                len(results), elapsed_ms
            )
        )

        for item_data in results:
            lw_item = W.QListWidgetItem()
            lw_item.setData(C.Qt.UserRole, item_data)
            self.results_list.addItem(lw_item)

    def _on_item_activated(self, lw_item):
        if lw_item is None:
            return
        pid = lw_item.data(C.Qt.UserRole)["page_id"]
        if not pid:
            return
        navigated = False
        try:
            if hasattr(self.owner, "goId"):
                self.owner.goId(int(pid))
                navigated = True
            elif hasattr(self.owner, "goPageId"):
                self.owner.goPageId(int(pid))
                navigated = True
        except Exception:
            traceback.print_exc()
        if navigated:
            try:
                from shamela_ext import ui_motion
                ui_motion.trigger_arrival_trace(self.results_list)
            except Exception:
                pass


def _attach_semantic_tab_to_sidebar(sb):
    """Attach the 'البحث بالمعنى' button and panel cleanly to an instance of sidebar.SideBar."""
    if getattr(sb, "_semantic_search_attached", False):
        return
    sb._semantic_search_attached = True

    import customs

    sb.semanticPanel = None
    btn = customs.customToolButton(
        ":/icons/search.png",
        "البحث بالمعنى داخل الكتاب المفتوح",
        slot=sb.showSemanticSearch,
        iconsize=18,
        text="معنى",
        text_below=False,
    )
    btn.setObjectName("shamelaExtSemanticSearchButton")
    btn.setCheckable(True)
    btn.setAutoRaise(True)
    btn.setToolTip("البحث بالمعنى داخل الكتاب المفتوح (يستهدف المعنى والمرادفات والجذور بدقة عالية)")
    sbtn = getattr(sb, "searchButton", None)
    if sbtn is not None and sbtn.height() > 0:
        btn.setFixedHeight(max(26, sbtn.height()))
    sb.semanticButton = btn

    grp = getattr(sb, "group", None)
    existing_btns = list(grp.buttons()) if grp is not None else []
    if grp is not None:
        grp.addButton(btn)

    row = getattr(sb, "buttonsRow", None)
    if row is not None and hasattr(row, "fill") and existing_btns:
        try:
            insert_at = (existing_btns.index(sbtn) + 1) if (sbtn in existing_btns) else min(2, len(existing_btns))
            ordered = list(existing_btns)
            ordered.insert(insert_at, btn)
            # Pin titleButton, searchButton, AND semanticButton so they never collapse into overflow!
            overflow = ordered[: insert_at + 1 : -1] if len(ordered) > insert_at + 1 else []
            row.fill(ordered + [0], overflow=overflow)
            try:
                from shamela_ext import ui_design_tokens
                for sb_btn in ordered:
                    if sb_btn is not None and getattr(sb_btn, "_icon_path", None) != ":/icons/annotation.png":
                        ui_design_tokens.style_sidebar_tab_button(sb_btn, vertical_indicator=False)
            except Exception:
                traceback.print_exc()
            return
        except Exception:
            traceback.print_exc()

    if row is not None:
        if hasattr(row, "addButton"):
            row.addButton(btn)
        elif hasattr(row, "addWidget"):
            row.addWidget(btn)
        elif row.layout() is not None:
            row.layout().addWidget(btn)
    try:
        from shamela_ext import ui_design_tokens
        ui_design_tokens.style_sidebar_tab_button(btn, vertical_indicator=False)
    except Exception:
        traceback.print_exc()


def install_semantic_book_search():
    global _installed
    if _installed:
        return
    try:
        import sidebar as sb_mod
        SideBar = sb_mod.SideBar
        if getattr(SideBar, "_shamela_ext_semantic_patched", False):
            _installed = True
            return

        orig_init = SideBar.__init__
        orig_view_changed = SideBar.viewChanged
        orig_close_tab = SideBar.closeTab
        orig_show_search = SideBar.showSearch
        orig_trigger_search = sb_mod.SearchBook.triggerSearch

        def patched_show_search(self, *args, **kwargs):
            # Only a lone bool is the clicked(bool) signal. Preserve search_info
            # and explicit nofocus arguments when restoring a tab.
            if len(args) == 1 and isinstance(args[0], bool) and not kwargs:
                args = ()
            result = orig_show_search(self, *args, **kwargs)
            book_id = self.owner.book_id
            if book_id and self.searchPanel.book_id != book_id:
                self.searchPanel.setBook(book_id)
            return result

        def patched_trigger_search(self, info):
            if not self.owner.book_id:
                return
            self.book_id = self.book_id or self.owner.book_id
            if not self.book_id:
                return
            if self.owner.book_id and self.owner.book_id != self.book_id:
                self.setBook(self.owner.book_id)
            return orig_trigger_search(self, info)

        def show_semantic_search(self):
            if getattr(self, "semanticPanel", None) is None:
                self.semanticPanel = SemanticBookSearchWidget(self.owner, self)
                self.pages.addWidget(self.semanticPanel)
            else:
                self.semanticPanel.setBook(getattr(self.owner, "book_id", None))
            self.pages.setCurrentWidget(self.semanticPanel)
            btn = getattr(self, "semanticButton", None)
            if btn is not None and not btn.isChecked():
                btn.setChecked(True)
            try:
                self.semanticPanel.query_edit.setFocus()
                self.semanticPanel.query_edit.selectAll()
            except Exception:
                pass

        def patched_init(self, *args, **kwargs):
            orig_init(self, *args, **kwargs)
            try:
                _attach_semantic_tab_to_sidebar(self)
            except Exception:
                traceback.print_exc()

        def patched_view_changed(self, *_ignored):
            res = orig_view_changed(self)
            try:
                panel = getattr(self, "semanticPanel", None)
                if panel is not None:
                    panel.setBook(getattr(self.owner, "book_id", None))
            except Exception:
                traceback.print_exc()
            return res

        def patched_close_tab(self, *args, **kwargs):
            try:
                panel = getattr(self, "semanticPanel", None)
                if panel is not None:
                    panel.closeTab()
            except Exception:
                pass
            return orig_close_tab(self, *args, **kwargs)

        SideBar.showSemanticSearch = show_semantic_search
        SideBar.__init__ = patched_init
        SideBar.viewChanged = patched_view_changed
        SideBar.showSearch = patched_show_search
        sb_mod.SearchBook.triggerSearch = patched_trigger_search
        SideBar.closeTab = patched_close_tab
        SideBar._shamela_ext_semantic_patched = True
        _installed = True
    except Exception:
        traceback.print_exc()
