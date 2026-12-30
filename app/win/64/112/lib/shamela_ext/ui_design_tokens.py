# -*- coding: utf-8 -*-
"""Folio — Scoped Design Tokens & Local Styling Layer.

Strict contract:
  - Never import QtWidgets during native early startup (safe to import lazily).
  - Never set global QApplication stylesheet or override objectName / class names.
  - Respect active application theme (Settings.effectiveThemeValue), Windows High Contrast,
    and the instant kill-switch env var SHAMELA_EXT_DISABLE_DESIGN=1 (for rollback / T16).
  - Keep native reading and selection preferences local to the reader.
"""
from __future__ import print_function

import ctypes
import os
import sys

# Ivory reading surfaces and warm black panels.
PALETTE_LIGHT = {
    "app_bg": "#F2EEE6",
    "paper": "#FFFBF1",
    "ink": "#211D19",
    "secondary": "#655A4D",
    "accent": "#70502E",
    "on_accent": "#FFFFFF",
    "selection": "#EADCC6",
    "match": "#FFE5A3",
    "copper": "#896237",
    "danger": "#962E32",
    "border": "#D4CFC3",
    "border_strong": "#B3AC9D",
    "hover": "#EDE5D9",
    "pressed": "#E4D6C1",
    "accent_hover": "#5B3F22",
    "accent_pressed": "#493019",
    "danger_bg": "#FCF2F2",
    "danger_hover": "#F5E1E1",
    "danger_border": "#C98B8D",
    "warn_bg": "#FAF4E4",
    "warn_border": "#896237",
    "disabled_ink": "#7A8783",
    "disabled_bg": "#E9E6DE",
}

PALETTE_DARK = {
    "app_bg": "#100F0E",
    "paper": "#1B1917",
    "ink": "#FFFFFF",
    "secondary": "#D0C9BF",
    "accent": "#CEB690",
    "on_accent": "#16130F",
    "selection": "#554936",
    "match": "#624919",
    "copper": "#B8A58A",
    "danger": "#FFA69D",
    "border": "#3A3733",
    "border_strong": "#736858",
    "hover": "#302B25",
    "pressed": "#463A30",
    "accent_hover": "#E9CC9D",
    "accent_pressed": "#B8A58A",
    "danger_bg": "#351F21",
    "danger_hover": "#46282B",
    "danger_border": "#A85E5A",
    "warn_bg": "#2E271A",
    "warn_border": "#B8A58A",
    "disabled_ink": "#A19990",
    "disabled_bg": "#211F1D",
}

_HCF_HIGHCONTRASTON = 0x00000001
_SPI_GETHIGHCONTRAST = 0x0042
_QSS_CACHE = {}


class _HIGHCONTRASTW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("dwFlags", ctypes.c_uint),
        ("lpszDefaultScheme", ctypes.c_wchar_p),
    ]


def is_high_contrast():
    """Return True if Windows High Contrast mode is active (honor system colors)."""
    if os.environ.get("SHAMELA_EXT_FORCE_HIGH_CONTRAST") == "1":
        return True
    if sys.platform != "win32":
        return False
    try:
        hc = _HIGHCONTRASTW()
        hc.cbSize = ctypes.sizeof(_HIGHCONTRASTW)
        ok = ctypes.windll.user32.SystemParametersInfoW(
            _SPI_GETHIGHCONTRAST, hc.cbSize, ctypes.byref(hc), 0
        )
        if ok:
            return bool(hc.dwFlags & _HCF_HIGHCONTRASTON)
    except Exception:
        pass
    return False


def is_design_layer_enabled():
    """Return False when disabled via env var (T16/rollback) or Windows High Contrast."""
    if os.environ.get("SHAMELA_EXT_DISABLE_DESIGN", "").strip() == "1":
        return False
    if is_high_contrast():
        return False
    return True


def is_dark_theme(palette=None):
    """Detect effective app theme via Settings.effectiveThemeValue(), with QPalette fallback."""
    try:
        from settings import Settings
        return Settings.effectiveThemeValue() == Settings.THEME_DARK
    except Exception:
        pass
    if palette is not None:
        try:
            from qtpy.QtGui import QPalette
            return palette.color(QPalette.Base).lightness() < 128
        except Exception:
            pass
    try:
        from qtpy.QtWidgets import QApplication
        from qtpy.QtGui import QPalette
        app = QApplication.instance()
        if app is not None:
            return app.palette().color(QPalette.Window).lightness() < 128
    except Exception:
        pass
    return False


def get_tokens(dark=None, palette=None):
    """Return active color tokens dictionary for light or dark theme."""
    if dark is None:
        dark = is_dark_theme(palette=palette)
    return dict(PALETTE_DARK if dark else PALETTE_LIGHT)


def _install_theme_refresh(widget, apply_fn):
    """Attach a single non-duplicating event filter that re-applies local styling on theme change."""
    from qtpy import QtCore as C

    if getattr(widget, "_shamela_design_filter", None) is not None:
        widget._shamela_design_apply_fn = apply_fn
        return

    class _ThemeSyncFilter(C.QObject):
        def __init__(self, target):
            super(_ThemeSyncFilter, self).__init__(target)
            self._busy = False

        def eventFilter(self, obj, event):
            etype = event.type()
            if etype in (C.QEvent.ApplicationPaletteChange, C.QEvent.StyleChange):
                if not self._busy:
                    self._busy = True
                    try:
                        fn = getattr(obj, "_shamela_design_apply_fn", None)
                        if callable(fn):
                            fn(obj)
                    except Exception:
                        pass
                    finally:
                        self._busy = False
            return False

    widget._shamela_design_apply_fn = apply_fn
    flt = _ThemeSyncFilter(widget)
    widget._shamela_design_filter = flt
    widget.installEventFilter(flt)


def _apply_scoped_qss(widget, prop_name, prop_val, qss):
    """Set a custom visual property and apply scoped QSS only to this widget subtree."""
    if widget.property(prop_name) != prop_val:
        widget.setProperty(prop_name, prop_val)
    if widget.styleSheet() != qss:
        widget.setStyleSheet(qss)


# ---------------------------------------------------------------------------
# Sample 1: Main Toolbar "إضافة كتب" Button & Toolbar Buttons
# ---------------------------------------------------------------------------

def style_toolbar_button(btn, is_add_books=False):
    """Locally style a main toolbar button without altering objectName, icon size, or shortcuts."""
    if btn is None:
        return

    def _apply(w):
        if not is_design_layer_enabled():
            if w.styleSheet():
                w.setStyleSheet("")
            return
        t = get_tokens(palette=w.palette())
        role = "add_books" if is_add_books else "toolbar_cmd"
        if w.property("folioNavigation"):
            qss = """
                QToolButton { background:transparent; color:#F6F4F1; border:1px solid transparent;
                              padding:5px 4px; border-radius:9px; font-size:14px; }
                QToolButton:hover { color:#E3C7A2; background:#191816; }
                QToolButton:focus { border-color:#B8A58A; }
                QToolButton:pressed { background:#40352A; }
                QToolButton:disabled { color:#827F7A; }
            """
            if is_add_books:
                qss += """
                    QToolButton { background:#FFFFFF; color:#000000; padding:6px 15px;
                                  border-radius:17px; font-weight:bold; }
                    QToolButton:hover { color:black; background:#F5EBDD; }
                    QToolButton:pressed { background:#D9C8B0; }
                """
                from . import ui_motion
                if ui_motion.animations_enabled():
                    qss += "QToolButton:hover {padding-top:5px; padding-bottom:7px;}"
            _apply_scoped_qss(w, "shamelaRole", role, qss)
            return
        rest_border_bottom = ("2px solid %s" % t["copper"]) if is_add_books else "2px solid transparent"
        qss = (
            'QToolButton[shamelaRole="%(role)s"] {'
            '  background-color: transparent;'
            '  color: %(ink)s;'
            '  border: 2px solid transparent;'
            '  border-bottom: %(rest_bb)s;'
            '  border-radius: 6px;'
            '  padding: 3px 6px;'
            '}'
            'QToolButton[shamelaRole="%(role)s"]:hover {'
            '  background-color: %(hover)s;'
            '  border-bottom: 2px solid %(accent)s;'
            '}'
            'QToolButton[shamelaRole="%(role)s"]:pressed {'
            '  background-color: %(pressed)s;'
            '  color: %(ink)s;'
            '  border-bottom: 2px solid %(accent)s;'
            '}'
            'QToolButton[shamelaRole="%(role)s"]:checked {'
            '  background-color: %(selection)s;'
            '  color: %(ink)s;'
            '  border-bottom: 2px solid %(accent)s;'
            '}'
            'QToolButton[shamelaRole="%(role)s"]:focus {'
            '  border: 2px solid %(accent)s;'
            '  padding: 3px 6px;'
            '}'
            'QToolButton[shamelaRole="%(role)s"]:disabled {'
            '  color: %(disabled_ink)s;'
            '  border-bottom: 2px solid transparent;'
            '}'
        ) % dict(t, role=role, rest_bb=rest_border_bottom)
        _apply_scoped_qss(w, "shamelaRole", role, qss)

    _apply(btn)
    _install_theme_refresh(btn, _apply)


# ---------------------------------------------------------------------------
# Sample 2: Book Context Menu & Confirmation MessageBox
# ---------------------------------------------------------------------------

def style_context_menu(menu, danger=False):
    """Locally style a transient QMenu (preserving creation lifecycle and exec_ position)."""
    if menu is None or not is_design_layer_enabled():
        return
    dark = is_dark_theme(palette=menu.palette())
    role = "ctx_menu_danger" if danger else "ctx_menu"
    cache_key = (role, dark)
    qss = _QSS_CACHE.get(cache_key)
    if qss is None:
        t = get_tokens(dark=dark)
        sel_bg = t["danger_bg"] if danger else t["selection"]
        sel_fg = t["danger"] if danger else t["ink"]
        # RTL right-hand copper margin line ("هامش المحقّق")
        margin_accent = t["danger"] if danger else t["copper"]
        qss = (
            'QMenu[shamelaRole="%(role)s"] {'
            '  background-color: %(paper)s;'
            '  color: %(ink)s;'
            '  border: 1px solid %(border_strong)s;'
            '  border-right: 3px solid %(margin_accent)s;'
            '  border-radius: 6px;'
            '  padding: 6px 4px;'
            '}'
            'QMenu[shamelaRole="%(role)s"]::item {'
            '  background-color: transparent;'
            '  color: %(ink)s;'
            '  padding: 7px 14px 7px 18px;'
            '  margin: 1px 4px;'
            '  border-radius: 4px;'
            '}'
            'QMenu[shamelaRole="%(role)s"]::item:selected {'
            '  background-color: %(sel_bg)s;'
            '  color: %(sel_fg)s;'
            '}'
            'QMenu[shamelaRole="%(role)s"]::item:disabled {'
            '  color: %(disabled_ink)s;'
            '}'
            'QMenu[shamelaRole="%(role)s"]::separator {'
            '  height: 1px;'
            '  background: %(border)s;'
            '  margin: 5px 10px;'
            '}'
        ) % dict(t, role=role, sel_bg=sel_bg, sel_fg=sel_fg, margin_accent=margin_accent)
        _QSS_CACHE[cache_key] = qss
    _apply_scoped_qss(menu, "shamelaRole", role, qss)


def style_confirm_messagebox(box, destructive_btn=None, cancel_btn=None):
    """Locally style a destructive/evict QMessageBox while keeping Cancel as default button."""
    if box is None or not is_design_layer_enabled():
        return
    t = get_tokens(palette=box.palette())
    qss = (
        'QMessageBox[shamelaRole="confirm_box"] {'
        '  background-color: %(paper)s;'
        '  color: %(ink)s;'
        '}'
        'QMessageBox[shamelaRole="confirm_box"] QLabel {'
        '  color: %(ink)s;'
        '}'
    ) % t
    _apply_scoped_qss(box, "shamelaRole", "confirm_box", qss)
    if destructive_btn is not None:
        style_push_button(destructive_btn, variant="danger")
    if cancel_btn is not None:
        style_push_button(cancel_btn, variant="secondary")


# ---------------------------------------------------------------------------
# Reusable Scoped Controls (used across Stages 2, 3, and 4)
# ---------------------------------------------------------------------------

def style_push_button(btn, variant="secondary"):
    """Style a QPushButton locally: 'primary' | 'secondary' | 'danger' | 'subtle'."""
    if btn is None:
        return

    def _apply(w):
        if not is_design_layer_enabled():
            if w.styleSheet():
                w.setStyleSheet("")
            return
        t = get_tokens(palette=w.palette())
        role = "btn_" + variant
        if variant == "primary":
            qss = (
                'QPushButton[shamelaRole="%(role)s"] {'
                '  background-color: %(accent)s;'
                '  color: %(on_accent)s;'
                '  border: 2px solid %(accent)s;'
                '  border-radius: 6px;'
                '  padding: 5px 14px;'
                '  font-weight: 600;'
                '}'
                'QPushButton[shamelaRole="%(role)s"]:hover {'
                '  background-color: %(accent_hover)s;'
                '  border-color: %(accent_hover)s;'
                '}'
                'QPushButton[shamelaRole="%(role)s"]:pressed {'
                '  background-color: %(accent_pressed)s;'
                '  border-color: %(accent_pressed)s;'
                '}'
                'QPushButton[shamelaRole="%(role)s"]:focus {'
                '  border: 2px solid %(on_accent)s;'
                '  outline: 2px solid %(accent)s;'
                '}'
                'QPushButton[shamelaRole="%(role)s"]:disabled {'
                '  background-color: %(disabled_bg)s;'
                '  color: %(disabled_ink)s;'
                '  border-color: %(border)s;'
                '}'
            ) % dict(t, role=role)
        elif variant == "danger":
            qss = (
                'QPushButton[shamelaRole="%(role)s"] {'
                '  background-color: %(danger_bg)s;'
                '  color: %(danger)s;'
                '  border: 1px solid %(danger_border)s;'
                '  border-radius: 6px;'
                '  padding: 5px 12px;'
                '  font-weight: 600;'
                '}'
                'QPushButton[shamelaRole="%(role)s"]:hover {'
                '  background-color: %(danger_hover)s;'
                '  border-color: %(danger)s;'
                '}'
                'QPushButton[shamelaRole="%(role)s"]:pressed {'
                '  background-color: %(danger_hover)s;'
                '}'
                'QPushButton[shamelaRole="%(role)s"]:focus {'
                '  border: 2px solid %(danger)s;'
                '}'
                'QPushButton[shamelaRole="%(role)s"]:disabled {'
                '  background-color: %(disabled_bg)s;'
                '  color: %(disabled_ink)s;'
                '  border-color: %(border)s;'
                '}'
            ) % dict(t, role=role)
        elif variant == "collapsible":
            qss = (
                'QPushButton[shamelaRole="%(role)s"] {'
                '  background-color: %(paper)s;'
                '  color: %(ink)s;'
                '  border: 1px solid %(border)s;'
                '  border-right: 3px solid %(copper)s;'
                '  border-radius: 6px;'
                '  padding: 7px 12px;'
                '  text-align: right;'
                '  font-weight: 600;'
                '}'
                'QPushButton[shamelaRole="%(role)s"]:hover {'
                '  background-color: %(hover)s;'
                '  border-color: %(border_strong)s;'
                '}'
                'QPushButton[shamelaRole="%(role)s"]:checked {'
                '  background-color: %(selection)s;'
                '  border-right: 3px solid %(accent)s;'
                '}'
                'QPushButton[shamelaRole="%(role)s"]:focus {'
                '  border: 2px solid %(accent)s;'
                '}'
            ) % dict(t, role=role)
        else:
            # secondary / default
            qss = (
                'QPushButton[shamelaRole="%(role)s"] {'
                '  background-color: %(paper)s;'
                '  color: %(ink)s;'
                '  border: 1px solid %(border_strong)s;'
                '  border-radius: 6px;'
                '  padding: 5px 12px;'
                '}'
                'QPushButton[shamelaRole="%(role)s"]:hover {'
                '  background-color: %(hover)s;'
                '  border-color: %(accent)s;'
                '}'
                'QPushButton[shamelaRole="%(role)s"]:pressed {'
                '  background-color: %(pressed)s;'
                '}'
                'QPushButton[shamelaRole="%(role)s"]:focus {'
                '  border: 2px solid %(accent)s;'
                '}'
                'QPushButton[shamelaRole="%(role)s"]:disabled {'
                '  background-color: %(disabled_bg)s;'
                '  color: %(disabled_ink)s;'
                '  border-color: %(border)s;'
                '}'
            ) % dict(t, role=role)
        _apply_scoped_qss(w, "shamelaRole", role, qss)

    _apply(btn)
    _install_theme_refresh(btn, _apply)


def style_sidebar_tab_button(btn, vertical_indicator=False):
    """Style a checkable sidebar/tab button (e.g., «معنى» or «المضافة») with a 3px accent tongue."""
    if btn is None:
        return

    def _apply(w):
        if not is_design_layer_enabled():
            if w.styleSheet():
                w.setStyleSheet("")
            return
        t = get_tokens(palette=w.palette())
        role = "sidebar_tab_v" if vertical_indicator else "sidebar_tab_h"
        checked_edge = (
            ("border-right: 3px solid %s;" % t["accent"])
            if vertical_indicator
            else ("border-bottom: 3px solid %s;" % t["accent"])
        )
        rest_edge = "border-right: 3px solid transparent;" if vertical_indicator else "border-bottom: 3px solid transparent;"
        qss = (
            'QToolButton[shamelaRole="%(role)s"] {'
            '  background-color: transparent;'
            '  color: %(ink)s;'
            '  border: 2px solid transparent;'
            '  %(rest_edge)s'
            '  border-radius: 6px;'
            '  padding: 2px 6px;'
            '}'
            'QToolButton[shamelaRole="%(role)s"]:hover {'
            '  background-color: %(hover)s;'
            '}'
            'QToolButton[shamelaRole="%(role)s"]:pressed {'
            '  background-color: %(pressed)s;'
            '}'
            'QToolButton[shamelaRole="%(role)s"]:checked {'
            '  background-color: %(selection)s;'
            '  color: %(ink)s;'
            '  %(checked_edge)s'
            '}'
            'QToolButton[shamelaRole="%(role)s"]:focus {'
            '  border: 2px solid %(accent)s;'
            '}'
        ) % dict(t, role=role, rest_edge=rest_edge, checked_edge=checked_edge)
        _apply_scoped_qss(w, "shamelaRole", role, qss)

    _apply(btn)
    _install_theme_refresh(btn, _apply)


def style_dialog_surface(dialog, role="dialog_surface"):
    """Apply Haamish Al-Muhaqqiq local surface stylesheet to an extension dialog/panel."""
    if dialog is None:
        return

    def _apply(w):
        if not is_design_layer_enabled():
            if w.styleSheet():
                w.setStyleSheet("")
            return
        t = get_tokens(palette=w.palette())
        qss = (
            'QWidget[shamelaSurface="%(role)s"] {'
            '  background-color: %(app_bg)s;'
            '  color: %(ink)s;'
            '}'
            'QWidget[shamelaSurface="%(role)s"] QGroupBox {'
            '  background-color: %(paper)s;'
            '  color: %(ink)s;'
            '  border: 1px solid %(border)s;'
            '  border-radius: 8px;'
            '  margin-top: 12px;'
            '  padding: 12px 10px 10px 10px;'
            '  font-weight: 600;'
            '}'
            'QWidget[shamelaSurface="%(role)s"] QGroupBox::title {'
            '  subcontrol-origin: margin;'
            '  subcontrol-position: top right;'
            '  right: 12px;'
            '  padding: 0 6px;'
            '  color: %(ink)s;'
            '}'
            'QWidget[shamelaSurface="%(role)s"] QFrame[frameShape="6"] {'
            '  background-color: %(paper)s;'
            '  border: 1px solid %(border)s;'
            '  border-radius: 8px;'
            '}'
            'QWidget[shamelaSurface="%(role)s"] QLineEdit,'
            'QWidget[shamelaSurface="%(role)s"] QPlainTextEdit,'
            'QWidget[shamelaSurface="%(role)s"] QComboBox {'
            '  background-color: %(paper)s;'
            '  color: %(ink)s;'
            '  border: 1px solid %(border_strong)s;'
            '  border-radius: 6px;'
            '  padding: 4px 8px;'
            '  selection-background-color: %(selection)s;'
            '  selection-color: %(ink)s;'
            '}'
            'QWidget[shamelaSurface="%(role)s"] QLineEdit:focus,'
            'QWidget[shamelaSurface="%(role)s"] QPlainTextEdit:focus,'
            'QWidget[shamelaSurface="%(role)s"] QComboBox:focus {'
            '  border: 2px solid %(accent)s;'
            '}'
            'QWidget[shamelaSurface="%(role)s"] QTabWidget::pane {'
            '  background-color: %(paper)s;'
            '  border: 1px solid %(border)s;'
            '  border-top: 2px solid %(copper)s;'
            '  border-radius: 8px;'
            '  padding: 6px;'
            '}'
            'QWidget[shamelaSurface="%(role)s"] QTabBar::tab {'
            '  background-color: %(app_bg)s;'
            '  color: %(secondary)s;'
            '  border: 1px solid %(border)s;'
            '  border-bottom: none;'
            '  border-top-left-radius: 6px;'
            '  border-top-right-radius: 6px;'
            '  padding: 7px 14px;'
            '  margin-left: 4px;'
            '}'
            'QWidget[shamelaSurface="%(role)s"] QTabBar::tab:selected {'
            '  background-color: %(paper)s;'
            '  color: %(ink)s;'
            '  border-top: 3px solid %(accent)s;'
            '  font-weight: 600;'
            '}'
            'QWidget[shamelaSurface="%(role)s"] QTabBar::tab:hover:!selected {'
            '  background-color: %(hover)s;'
            '  color: %(ink)s;'
            '}'
            'QWidget[shamelaSurface="%(role)s"] QTableView,'
            'QWidget[shamelaSurface="%(role)s"] QTableWidget,'
            'QWidget[shamelaSurface="%(role)s"] QListWidget {'
            '  background-color: %(paper)s;'
            '  alternate-background-color: %(app_bg)s;'
            '  color: %(ink)s;'
            '  border: 1px solid %(border)s;'
            '  border-radius: 6px;'
            '  selection-background-color: %(selection)s;'
            '  selection-color: %(ink)s;'
            '  gridline-color: %(border)s;'
            '}'
            'QWidget[shamelaSurface="%(role)s"] QHeaderView::section {'
            '  background-color: %(app_bg)s;'
            '  color: %(ink)s;'
            '  border: none;'
            '  border-bottom: 2px solid %(copper)s;'
            '  border-left: 1px solid %(border)s;'
            '  padding: 5px 4px;'
            '  font-weight: 600;'
            '}'
            'QWidget[shamelaSurface="%(role)s"] QProgressBar {'
            '  background-color: %(paper)s;'
            '  color: %(ink)s;'
            '  border: 1px solid %(border_strong)s;'
            '  border-radius: 6px;'
            '  text-align: center;'
            '  min-height: 20px;'
            '}'
            'QWidget[shamelaSurface="%(role)s"] QProgressBar::chunk {'
            '  background-color: %(accent)s;'
            '  border-radius: 4px;'
            '}'
            'QWidget[shamelaSurface="%(role)s"] QLabel {'
            '  color: %(ink)s;'
            '}'
            'QWidget[shamelaSurface="%(role)s"] QCheckBox,'
            'QWidget[shamelaSurface="%(role)s"] QRadioButton {'
            '  color: %(ink)s;'
            '  spacing: 6px;'
            '}'
        ) % dict(t, role=role)
        _apply_scoped_qss(w, "shamelaSurface", role, qss)
        # Ensure high-contrast QLineEdit placeholder text in both light and dark themes
        try:
            from qtpy.QtGui import QColor, QPalette
            from qtpy.QtWidgets import QLineEdit
            ph_role = getattr(QPalette, "PlaceholderText", None)
            if ph_role is not None:
                ph_color = QColor(t["secondary"])
                for le in w.findChildren(QLineEdit):
                    pal = le.palette()
                    if pal.color(ph_role) != ph_color:
                        pal.setColor(ph_role, ph_color)
                        le.setPalette(pal)
        except Exception:
            pass

    _apply(dialog)
    _install_theme_refresh(dialog, _apply)


def style_status_banner(label, kind="info"):
    """Style an inline info/warning/error label (e.g., MCP error box or HW banner) for both themes."""
    if label is None:
        return

    def _apply(w):
        if not is_design_layer_enabled():
            return
        t = get_tokens(palette=w.palette())
        role = "banner_" + kind
        if kind == "danger":
            bg, fg, bd = t["danger_bg"], t["danger"], t["danger_border"]
        elif kind == "warning":
            bg, fg, bd = t["warn_bg"], t["ink"], t["warn_border"]
        else:
            bg, fg, bd = t["paper"], t["secondary"], t["border"]
        qss = (
            'QLabel[shamelaRole="%(role)s"] {'
            '  background-color: %(bg)s;'
            '  color: %(fg)s;'
            '  border: 1px solid %(bd)s;'
            '  border-right: 3px solid %(bd)s;'
            '  border-radius: 6px;'
            '  padding: 8px 10px;'
            '}'
        ) % {"role": role, "bg": bg, "fg": fg, "bd": bd}
        _apply_scoped_qss(w, "shamelaRole", role, qss)

    _apply(label)
    _install_theme_refresh(label, _apply)


def style_reader_tabs(bar):
    """Leave the native text renderer, selection and custom tab geometry untouched."""
    def apply(w):
        if is_design_layer_enabled():
            t = get_tokens(palette=w.palette())
            w.setStyleSheet("""
                QTabBar::tab {background:%(app_bg)s; color:%(secondary)s;
                              border-bottom:2px solid transparent;}
                QTabBar::tab:selected {background:%(paper)s; color:%(ink)s;
                                       border-bottom:2px solid %(copper)s;}
                QTabBar::tab:hover {background:%(hover)s; color:%(ink)s;}
            """ % t)

    apply(bar)
    _install_theme_refresh(bar, apply)


def style_reader_page(reader):
    """Tint the native paper only, respecting custom backgrounds and text formats."""
    from qtpy.QtGui import QPalette, QColor
    from qtpy.QtWidgets import QApplication
    page = getattr(reader, "textBrowser", None)
    if page is None or getattr(page, "_folio_paper", False):
        return

    def apply(w):
        if not is_design_layer_enabled():
            return
        palette = w.palette()
        base = palette.color(QPalette.Base)
        default = QApplication.palette().color(QPalette.Base)
        previous = getattr(w, "_folio_paper", None)
        if base != default and base != previous:
            return
        paper = QColor(get_tokens(palette=palette)["paper"])
        if abs(paper.lightness() - palette.color(QPalette.Text).lightness()) < 110:
            return
        w._folio_paper = paper
        palette.setColor(QPalette.Base, paper)
        w.setPalette(palette)

    apply(page)
    _install_theme_refresh(page, apply)
