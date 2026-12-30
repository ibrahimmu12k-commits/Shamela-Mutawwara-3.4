# -*- coding: utf-8 -*-
"""Haamish Al-Muhaqqiq (هامش المحقّق) — Scoped Margin & Tongue Motion Layer.

Strict rules (Shamela-35-Plan.md Section 4 & TESTS.md T15):
  - Animate ONLY margin lines or selection tongues via mouse-transparent, no-focus overlays.
  - Never animate layout geometry, reader text area, or result list width.
  - Exact timings:
      Hover enter/leave: 100ms / 80ms (OutQuad)
      Button press/release: 70ms / 100ms (OutQuad)
      Custom menu margin line: 140ms (OutCubic) — text & selection appear immediately
      Visible tab switch tongue: 170ms (OutCubic) — immediate if previous tab not visible
      Panel edge accent reveal: 180ms (OutCubic) from 8px inset after layout settles
      Search result arrival trace: 240ms (OutQuad) on margin only after confirmed jump
  - Honor Windows SPI_GETCLIENTAREAANIMATION (default to reduced/still if unreadable,
    or if SHAMELA_EXT_REDUCE_MOTION=1 or SHAMELA_EXT_DISABLE_DESIGN=1).
  - Bind QVariantAnimation lifetime strictly to owner widget; stop on Hide/Destroy;
    start interruptions from current visible value; zero leaked animations or connections.
"""
from __future__ import print_function

import ctypes
import os
import sys

from shamela_ext import ui_design_tokens

_SPI_GETCLIENTAREAANIMATION = 0x1042

DUR_HOVER_IN = 100
DUR_HOVER_OUT = 80
DUR_PRESS_IN = 70
DUR_PRESS_OUT = 100
DUR_MENU_OPEN = 140
DUR_TAB_SWITCH = 170
DUR_PANEL_SHOW = 180
DUR_ARRIVAL_TRACE = 240


def animations_enabled():
    """Query Windows SPI_GETCLIENTAREAANIMATION; default to False (still) on failure or override."""
    if not ui_design_tokens.is_design_layer_enabled():
        return False
    if os.environ.get("SHAMELA_EXT_REDUCE_MOTION", "").strip() == "1":
        return False
    if os.environ.get("SHAMELA_EXT_FORCE_MOTION", "").strip() == "1":
        return True
    if sys.platform != "win32":
        return False
    try:
        enabled = ctypes.c_int(0)
        ok = ctypes.windll.user32.SystemParametersInfoW(
            _SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(enabled), 0
        )
        if not ok:
            return False
        return bool(enabled.value)
    except Exception:
        return False


def _make_overlay_class():
    from qtpy import QtCore as C
    from qtpy import QtGui as G
    from qtpy import QtWidgets as W

    class _MarginOverlay(W.QWidget):
        """Mouse-transparent, focus-free overlay painting only thin margin/tongue strokes."""

        def __init__(self, parent):
            super(_MarginOverlay, self).__init__(parent)
            self.setAttribute(C.Qt.WA_TransparentForMouseEvents, True)
            self.setAttribute(C.Qt.WA_NoSystemBackground, True)
            self.setAutoFillBackground(False)
            self.setFocusPolicy(C.Qt.NoFocus)
            self._progress = 0.0
            self._mode = "none"  # 'hover' | 'press' | 'menu' | 'panel' | 'arrival' | 'tongue'
            self._color_role = "accent"
            self._tongue_rect = None
            self._anim = C.QVariantAnimation(self)
            self._anim.valueChanged.connect(self._on_val)
            self._anim.finished.connect(self._on_finished)
            self._sync_geometry()

        def _sync_geometry(self):
            p = self.parentWidget()
            if p is not None:
                self.setGeometry(p.rect())

        def _on_val(self, val):
            if self._mode == "tongue":
                prev = self._tongue_rect
                self._tongue_rect = val
                dirty = None
                if isinstance(prev, C.QRectF) and isinstance(val, C.QRectF):
                    dirty = prev.united(val).toAlignedRect().adjusted(-2, -2, 2, 2)
                elif isinstance(val, C.QRectF):
                    dirty = val.toAlignedRect().adjusted(-2, -2, 2, 2)
                if dirty is not None and not dirty.isEmpty():
                    self.update(dirty)
                    return
            else:
                try:
                    self._progress = float(val)
                except Exception:
                    self._progress = 0.0
            self.update()

        def _on_finished(self):
            if self._mode == "arrival" and self._progress <= 0.01:
                self.hide()
            elif self._mode in ("hover", "press") and self._progress <= 0.01:
                self.hide()

        def stop_immediately(self):
            if self._anim.state() == C.QAbstractAnimation.Running:
                self._anim.stop()

        def animate_scalar(self, mode, target, duration_ms, easing_type, color_role="accent", start_from=None):
            self._mode = mode
            self._color_role = color_role
            self._sync_geometry()
            cur = self._progress if start_from is None else float(start_from)
            if self._anim.state() == C.QAbstractAnimation.Running:
                try:
                    cur = float(self._anim.currentValue())
                except Exception:
                    pass
                self._anim.stop()
            if not animations_enabled() or duration_ms <= 0:
                self._progress = float(target)
                if self._progress > 0.01:
                    self.show()
                    self.raise_()
                    self.update()
                else:
                    self.hide()
                return
            self.show()
            self.raise_()
            self._anim.setDuration(int(duration_ms))
            self._anim.setEasingCurve(C.QEasingCurve(easing_type))
            self._anim.setStartValue(float(cur))
            self._anim.setEndValue(float(target))
            self._anim.start()

        def animate_rect(self, start_rect, end_rect, duration_ms, color_role="accent"):
            self._mode = "tongue"
            self._color_role = color_role
            self._sync_geometry()
            cur = self._tongue_rect if isinstance(self._tongue_rect, C.QRectF) else C.QRectF(start_rect)
            if self._anim.state() == C.QAbstractAnimation.Running:
                cv = self._anim.currentValue()
                if isinstance(cv, C.QRectF):
                    cur = cv
                self._anim.stop()
            if not animations_enabled() or duration_ms <= 0 or start_rect is None:
                self._tongue_rect = C.QRectF(end_rect)
                self.show()
                self.raise_()
                self.update()
                return
            if not self.isVisible():
                self.show()
                self.raise_()
            self._anim.setDuration(int(duration_ms))
            self._anim.setEasingCurve(C.QEasingCurve.OutCubic)
            self._anim.setStartValue(cur)
            self._anim.setEndValue(C.QRectF(end_rect))
            self._anim.start()

        def paintEvent(self, event):
            if not ui_design_tokens.is_design_layer_enabled():
                return
            tok = ui_design_tokens.get_tokens(palette=self.palette())
            color = G.QColor(tok.get(self._color_role, tok["accent"]))
            w = self.width()
            h = self.height()
            if w <= 2 or h <= 2:
                return

            p = G.QPainter(self)
            try:
                p.setRenderHint(G.QPainter.Antialiasing, True)
                if self._mode == "hover":
                    if self._progress <= 0.01:
                        return
                    line_w = max(2, int(round((w - 12) * self._progress)))
                    # RTL: extend from right edge (start of line)
                    x = max(6, w - 6 - line_w)
                    color.setAlpha(int(210 * self._progress))
                    p.fillRect(C.QRect(x, h - 3, line_w, 2), color)
                elif self._mode == "press":
                    if self._progress <= 0.01:
                        return
                    color.setAlpha(int(48 * self._progress))
                    p.setBrush(color)
                    p.setPen(C.Qt.NoPen)
                    p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 6, 6)
                elif self._mode == "menu":
                    if self._progress <= 0.01:
                        return
                    line_h = max(4, int(round((h - 8) * self._progress)))
                    p.fillRect(C.QRect(w - 3, 4, 3, line_h), color)
                elif self._mode == "panel":
                    if self._progress <= 0.01:
                        return
                    inset = int(round(8.0 * (1.0 - self._progress)))
                    color.setAlpha(int(220 * self._progress))
                    p.fillRect(C.QRect(w - 3 - inset, 8, 2, max(12, h - 16)), color)
                elif self._mode == "arrival":
                    if self._progress <= 0.01:
                        return
                    color.setAlpha(int(235 * self._progress))
                    p.fillRect(C.QRect(w - 4, 4, 3, max(10, h - 8)), color)
                elif self._mode == "tongue":
                    if isinstance(self._tongue_rect, C.QRectF) and not self._tongue_rect.isEmpty():
                        p.fillRect(self._tongue_rect, color)
            finally:
                p.end()

    return _MarginOverlay


_OverlayCls = None


def _get_overlay(widget):
    global _OverlayCls
    if _OverlayCls is None:
        _OverlayCls = _make_overlay_class()
    ov = getattr(widget, "_shamela_motion_overlay", None)
    if ov is not None:
        try:
            ov.parentWidget()
            return ov
        except RuntimeError:
            ov = None
    ov = _OverlayCls(widget)
    widget._shamela_motion_overlay = ov
    return ov


def attach_button_motion(btn):
    """Attach 100/80ms hover margin line and 70/100ms press deepening without moving the icon."""
    if btn is None or getattr(btn, "_shamela_btn_motion_installed", False):
        return
    from qtpy import QtCore as C

    class _BtnMotionFilter(C.QObject):
        def eventFilter(self, obj, event):
            et = event.type()
            if et == C.QEvent.Enter:
                if obj.isEnabled() and ui_design_tokens.is_design_layer_enabled():
                    _get_overlay(obj).animate_scalar("hover", 1.0, DUR_HOVER_IN, C.QEasingCurve.OutQuad, "accent")
            elif et == C.QEvent.Leave:
                ov = getattr(obj, "_shamela_motion_overlay", None)
                if ov is not None:
                    ov.animate_scalar("hover", 0.0, DUR_HOVER_OUT, C.QEasingCurve.OutQuad, "accent")
            elif et == C.QEvent.MouseButtonPress:
                if obj.isEnabled() and ui_design_tokens.is_design_layer_enabled():
                    _get_overlay(obj).animate_scalar("press", 1.0, DUR_PRESS_IN, C.QEasingCurve.OutQuad, "accent")
            elif et in (C.QEvent.MouseButtonRelease, C.QEvent.FocusOut):
                ov = getattr(obj, "_shamela_motion_overlay", None)
                if ov is not None and ov._mode == "press":
                    ov.animate_scalar("press", 0.0, DUR_PRESS_OUT, C.QEasingCurve.OutQuad, "accent")
            elif et in (C.QEvent.Hide, C.QEvent.Close):
                ov = getattr(obj, "_shamela_motion_overlay", None)
                if ov is not None:
                    ov.stop_immediately()
                    ov.hide()
                    ov.setParent(None)
                    ov.deleteLater()
                    obj._shamela_motion_overlay = None
            elif et == C.QEvent.Resize:
                ov = getattr(obj, "_shamela_motion_overlay", None)
                if ov is not None:
                    ov._sync_geometry()
            return False

    flt = _BtnMotionFilter(btn)
    btn._shamela_btn_motion_filter = flt
    btn._shamela_btn_motion_installed = True
    btn.installEventFilter(flt)


def attach_menu_margin_motion(menu, danger=False):
    """Draw the RTL copper/danger margin line from top (140ms OutCubic) while menu items appear immediately."""
    if menu is None or getattr(menu, "_shamela_menu_motion_installed", False):
        return
    from qtpy import QtCore as C

    role_color = "danger" if danger else "copper"

    class _MenuMotionFilter(C.QObject):
        def eventFilter(self, obj, event):
            et = event.type()
            if et == C.QEvent.Show:
                if ui_design_tokens.is_design_layer_enabled():
                    ov = _get_overlay(obj)
                    ov.animate_scalar("menu", 1.0, DUR_MENU_OPEN, C.QEasingCurve.OutCubic, role_color, start_from=0.0)
            elif et in (C.QEvent.Hide, C.QEvent.Close):
                ov = getattr(obj, "_shamela_motion_overlay", None)
                if ov is not None:
                    ov.stop_immediately()
                    ov.hide()
                    ov.setParent(None)
                    ov.deleteLater()
                    obj._shamela_motion_overlay = None
            elif et == C.QEvent.Resize:
                ov = getattr(obj, "_shamela_motion_overlay", None)
                if ov is not None:
                    ov._sync_geometry()
            return False

    flt = _MenuMotionFilter(menu)
    menu._shamela_menu_motion_filter = flt
    menu._shamela_menu_motion_installed = True
    menu.installEventFilter(flt)


def attach_panel_edge_motion(panel):
    """Reveal an 8px-inset RTL edge accent (180ms OutCubic) when a panel is shown."""
    if panel is None or getattr(panel, "_shamela_panel_motion_installed", False):
        return
    from qtpy import QtCore as C

    class _PanelMotionFilter(C.QObject):
        def eventFilter(self, obj, event):
            et = event.type()
            if et == C.QEvent.Show:
                if ui_design_tokens.is_design_layer_enabled():
                    ov = _get_overlay(obj)
                    ov.animate_scalar("panel", 1.0, DUR_PANEL_SHOW, C.QEasingCurve.OutCubic, "copper", start_from=0.0)
            elif et in (C.QEvent.Hide, C.QEvent.Close):
                ov = getattr(obj, "_shamela_motion_overlay", None)
                if ov is not None:
                    ov.stop_immediately()
                    ov.hide()
                    ov.setParent(None)
                    ov.deleteLater()
                    obj._shamela_motion_overlay = None
            elif et == C.QEvent.Resize:
                ov = getattr(obj, "_shamela_motion_overlay", None)
                if ov is not None:
                    ov._sync_geometry()
            return False

    flt = _PanelMotionFilter(panel)
    panel._shamela_panel_motion_filter = flt
    panel._shamela_panel_motion_installed = True
    panel.installEventFilter(flt)


def attach_tabbar_motion(tab_widget):
    """Slide a thin 3px accent tongue between visible tabs (170ms OutCubic); snap immediately if previous hidden."""
    if tab_widget is None or getattr(tab_widget, "_shamela_tab_motion_installed", False):
        return
    from qtpy import QtCore as C

    tb = tab_widget.tabBar()
    if tb is None:
        return
    tb._shamela_last_tab_rect = None

    def _tongue_for(idx):
        r = tb.tabRect(idx)
        if not r.isValid() or r.width() <= 0:
            return None
        return C.QRectF(r.left() + 4, r.top() + 1, max(4, r.width() - 8), 3)

    def _on_tab_changed(idx):
        if not ui_design_tokens.is_design_layer_enabled():
            ov = getattr(tb, "_shamela_motion_overlay", None)
            if ov is not None:
                ov.stop_immediately()
                ov.hide()
            return
        end_r = _tongue_for(idx)
        if end_r is None:
            return
        prev_r = getattr(tb, "_shamela_last_tab_rect", None)
        tb._shamela_last_tab_rect = end_r
        ov = _get_overlay(tb)
        if prev_r is None or not tb.isVisible():
            ov.animate_rect(None, end_r, 0, "accent")
        else:
            ov.animate_rect(prev_r, end_r, DUR_TAB_SWITCH, "accent")

    class _TabBarFilter(C.QObject):
        def eventFilter(self, obj, event):
            et = event.type()
            if et in (C.QEvent.Hide, C.QEvent.Close):
                ov = getattr(obj, "_shamela_motion_overlay", None)
                if ov is not None:
                    ov.stop_immediately()
                    ov.hide()
            elif et in (C.QEvent.Resize, C.QEvent.Show):
                ov = getattr(obj, "_shamela_motion_overlay", None)
                if ov is not None:
                    ov._sync_geometry()
                r = _tongue_for(tab_widget.currentIndex())
                if r is not None:
                    obj._shamela_last_tab_rect = r
            return False

    flt = _TabBarFilter(tb)
    tb._shamela_tab_motion_filter = flt
    tb.installEventFilter(flt)
    tab_widget.currentChanged.connect(_on_tab_changed)
    tab_widget._shamela_tab_motion_installed = True


def trigger_arrival_trace(widget):
    """Brief 240ms OutQuad margin arrival fade on a target widget after confirmed navigation."""
    if widget is None or not ui_design_tokens.is_design_layer_enabled():
        return
    from qtpy import QtCore as C

    ov = _get_overlay(widget)
    if not animations_enabled():
        # Reduced motion: do not linger or delay; clear any active trace immediately.
        ov.stop_immediately()
        ov.hide()
        return
    ov.animate_scalar("arrival", 0.0, DUR_ARRIVAL_TRACE, C.QEasingCurve.OutQuad, "accent", start_from=1.0)


def fade_navigation(widget):
    """Short entrance on the toolbar or filter strip, without moving their hit targets."""
    from qtpy import QtCore as C, QtWidgets as W
    effect = W.QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(effect)
    animation = C.QPropertyAnimation(effect, b"opacity", effect)
    animation.setStartValue(.12)
    animation.setEndValue(1.)
    animation.setDuration(900)
    animation.setEasingCurve(C.QEasingCurve.OutCubic)
    animation.finished.connect(lambda: effect.setEnabled(False))
    animation.start()


def reveal_reader(area):
    """Short, input-transparent transition without animating or snapshotting text."""
    if not animations_enabled():
        return
    from qtpy import QtCore as C, QtWidgets as W

    class Curtain(W.QWidget):
        def __init__(self):
            super().__init__(area)
            self.setGeometry(area.rect())
            self.setAttribute(C.Qt.WA_TransparentForMouseEvents)
            self.setFocusPolicy(C.Qt.NoFocus)
            self.setAttribute(C.Qt.WA_StyledBackground)
            self.setStyleSheet("background-color:black")
            self.effect = W.QGraphicsOpacityEffect(self)
            self.setGraphicsEffect(self.effect)
            self.fade = C.QPropertyAnimation(self.effect, b"opacity", self)
            self.fade.setDuration(185)
            self.fade.setStartValue(.74)
            self.fade.setEndValue(0.)
            self.fade.setEasingCurve(C.QEasingCurve.OutCubic)
            self.fade.finished.connect(self.deleteLater)
            self.show()
            self.raise_()
            self.fade.start()

    Curtain()
