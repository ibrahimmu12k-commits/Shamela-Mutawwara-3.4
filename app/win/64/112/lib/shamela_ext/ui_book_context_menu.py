# -*- coding: utf-8 -*-
"""Right-Click Context Menu for Evicting Downloaded Books from Disk in Shamela's Main Book Lists.

Hooks bookslist.BooksWidget (excluding the custom 'added_books' tab which has its own menu)
so right-clicking any installed downloadable book (<500,000) lets the user delete its files
from disk to reclaim space while keeping the book in the catalog for re-downloading later.
"""
from __future__ import print_function

from contextlib import closing
import sqlite3
import traceback

from qtpy.QtCore import Qt
from qtpy.QtWidgets import QMenu, QMessageBox

from shamela_ext import shamela_sync
from shamela_ext.abl_bridge import downloader_ui, indexer
from shamela_ext.catalog_guard import CUSTOM_ID_FLOOR

_installed = False


def _filter_installed_abl_books(book_ids):
    """Return list of (bid, title) for book_ids that are installed downloadable ABL works (<500,000)."""
    cand = [int(b) for b in (book_ids or []) if int(b) < CUSTOM_ID_FLOOR]
    if not cand:
        return []
    bpath = indexer.get_bridge_db_path()
    if not bpath.is_file():
        return []
    out = []
    with closing(sqlite3.connect(bpath.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as con:
        for i in range(0, len(cand), 400):
            chunk = cand[i : i + 400]
            ph = ",".join("?" for _ in chunk)
            rows = con.execute(
                "SELECT bid, title FROM works WHERE bid IN ({}) AND installed > 0".format(ph),
                chunk,
            ).fetchall()
            out.extend((int(r[0]), r[1] or str(r[0])) for r in rows)
    return out


def _attach_context_menu(books_widget):
    view = getattr(books_widget, "view", None)
    if view is None or getattr(view, "_shamela_ext_evict_menu_attached", False):
        return
    view._shamela_ext_evict_menu_attached = True
    view.setContextMenuPolicy(Qt.CustomContextMenu)

    def _on_ctx_menu(pos):
        try:
            idx = view.indexAt(pos)
            if idx.isValid():
                sel_model = view.selectionModel()
                if sel_model is not None and not sel_model.isRowSelected(idx.row(), idx.parent()):
                    view.selectRow(idx.row())

            selected_ids = list(books_widget.selectedIds() or [])
            if not selected_ids:
                return

            inst_items = _filter_installed_abl_books(selected_ids)
            if not inst_items:
                return

            menu = QMenu(view)
            menu.setLayoutDirection(Qt.RightToLeft)
            try:
                from shamela_ext import ui_design_tokens, ui_motion
                ui_design_tokens.style_context_menu(menu, danger=False)
                ui_motion.attach_menu_margin_motion(menu, danger=False)
            except Exception:
                pass
            if len(inst_items) == 1:
                lbl = "حذف الكتاب من القرص (إخلاء المساحة مع إمكانية إعادة التنزيل)"
            else:
                lbl = "حذف الكتب المحددة من القرص ({}) (مع إمكانية إعادة التنزيل)".format(len(inst_items))
            act_evict = menu.addAction(lbl)

            chosen = menu.exec_(view.viewport().mapToGlobal(pos))
            if chosen != act_evict:
                return

            if len(inst_items) == 1:
                msg = (
                    "هل تريد حذف ملفات الكتاب التالي من على القرص لتوفير المساحة؟\n\n"
                    "«{}»\n\n"
                    "• سيبقى الكتاب موجوداً في فهرس المكتبة ويمكنك إعادة تنزيله مرة أخرى في أي وقت."
                ).format(inst_items[0][1])
                win_title = "حذف الكتاب من القرص"
            else:
                preview = "\n".join("• " + t for _, t in inst_items[:8])
                if len(inst_items) > 8:
                    preview += "\n• ... ({} كتاباً إضافياً)".format(len(inst_items) - 8)
                msg = (
                    "هل تريد حذف ملفات الكتب المحددة ({} كتاباً) من على القرص لتوفير المساحة؟\n\n"
                    "{}\n\n"
                    "• ستبقى الكتب في الفهرس ويمكنك إعادة تنزيلها في أي وقت."
                ).format(len(inst_items), preview)
                win_title = "حذف الكتب المحددة من القرص"

            box = QMessageBox(books_widget)
            box.setLayoutDirection(Qt.RightToLeft)
            box.setIcon(QMessageBox.Warning)
            box.setWindowTitle(win_title)
            box.setText(msg)
            btn_yes = box.addButton("حذف من القرص", QMessageBox.DestructiveRole)
            btn_no = box.addButton("إلغاء", QMessageBox.RejectRole)
            box.setDefaultButton(btn_no)
            try:
                from shamela_ext import ui_design_tokens
                ui_design_tokens.style_confirm_messagebox(box, destructive_btn=btn_yes, cancel_btn=btn_no)
            except Exception:
                pass
            box.exec_()
            if box.clickedButton() != btn_yes:
                return

            bids = [b for b, _ in inst_items]
            downloader_ui.close_open_tabs_for_bids(bids)
            res = indexer.evict_downloaded_books_from_disk(bids, compact_index=(len(bids) >= 5))
            shamela_sync.refresh_shamela_ui_caches()
            downloader_ui.refresh_checkmark_toolbar_badge()

            # Also refresh downloader dialog if open
            try:
                import across
                win = getattr(across.Across, "active_main_window", None)
                dl_dlg = getattr(win, "_ext_abl_download_dialog", None) if win is not None else None
                if dl_dlg is not None and hasattr(dl_dlg, "model"):
                    dl_dlg.model.mark_uninstalled(res.get("evicted_bids") or [])
                    dl_dlg._update_summary_header()
            except Exception:
                pass

            freed_txt = downloader_ui._format_size(res.get("freed_bytes") or 0)
            info = QMessageBox(books_widget)
            info.setLayoutDirection(Qt.RightToLeft)
            info.setIcon(QMessageBox.Information)
            info.setWindowTitle("تم إخلاء المساحة")
            info.setText(
                "تم حذف {} كتاباً من على القرص بنجاح ({})، ويمكنك إعادة تنزيلها في أي وقت.".format(
                    int(res.get("evicted_count") or 0), freed_txt
                )
            )
            info.exec_()
        except Exception:
            traceback.print_exc()

    view.customContextMenuRequested.connect(_on_ctx_menu)


def install_book_context_menu():
    global _installed
    if _installed:
        return
    try:
        import bookslist as bl_mod
        BooksWidget = bl_mod.BooksWidget
        if getattr(BooksWidget, "_shamela_ext_ctx_patched", False):
            _installed = True
            return

        orig_init = BooksWidget.__init__

        def patched_init(self, select_widget, screen=None, *args, **kwargs):
            orig_init(self, select_widget, screen, *args, **kwargs)
            try:
                if screen != "added_books":
                    _attach_context_menu(self)
            except Exception:
                traceback.print_exc()

        BooksWidget.__init__ = patched_init
        BooksWidget._shamela_ext_ctx_patched = True
        _installed = True
    except Exception:
        traceback.print_exc()
