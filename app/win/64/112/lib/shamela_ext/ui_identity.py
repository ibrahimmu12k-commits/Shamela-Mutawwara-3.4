# -*- coding: utf-8 -*-
"""Visible identity for the 64-bit UI. No Qt imports during native startup."""
import os
import zlib
from functools import lru_cache

VERSION = "3.5"
DISPLAY_NAME = "المكتبة الشيعية الشاملة " + VERSION
APP_ID = "Shamela.Shia." + VERSION
DOWNLOAD_TITLE = "تنزيل وتنصيب كتب أهل البيت ومدرسة الفقاهة — " + DISPLAY_NAME

_ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "branding")
_SCALES = (100, 125, 150, 175, 200, 225, 250, 300)


def _picture(scale):
    """Same (percent, width, height, premultiplied BGRA) contract as startupsplash."""
    nearest = min(_SCALES, key=lambda n: (abs(n - scale), -n))
    width = round(398 * nearest / 100)
    height = round(122 * nearest / 100)
    path = os.path.join(_ASSETS, "splash-{}.bgra.z".format(nearest))
    with open(path, "rb") as source:
        pixels = zlib.decompress(source.read())
    if len(pixels) != width * height * 4:
        raise ValueError("Invalid splash pixel count")
    return nearest, width, height, pixels


def install_splash(module):
    """Keep both native and Qt launchers' original timing, scaling and teardown."""
    if getattr(module, "_shamela_identity_installed", False):
        return
    original = module._picture

    # QPixmap may share the bytes passed to QImage after _qtSplash returns.
    # Keep the backing buffer alive even on the fallback path.
    @lru_cache(maxsize=len(_SCALES))
    def picture(scale):
        try:
            return _picture(scale)
        except (OSError, ValueError, zlib.error):
            # A partial installation must not prevent the application from opening.
            return original(scale)

    module._picture = picture
    module._shamela_identity_installed = True


def apply_application():
    from qtpy.QtGui import QIcon
    from qtpy.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None or getattr(app, "_shamela_identity_installed", False):
        return
    # Leave applicationName and organizationName alone: Qt uses them for settings.
    app.setApplicationDisplayName(DISPLAY_NAME)
    app.setApplicationVersion(VERSION)
    icon = QIcon(os.path.join(_ASSETS, "quill.png"))
    if not icon.isNull():
        app.setWindowIcon(icon)
    app._shamela_identity_installed = True


def install_relaunch_icon(winidentity):
    """Use the same icon for the Windows taskbar as for the desktop shortcut."""
    path = os.path.join(_ASSETS, "quill.ico")
    if getattr(winidentity, "_shamela_icon_installed", False) or not os.path.isfile(path):
        return
    original = winidentity.setWindowIdentity

    def set_window_identity(hwnd, relaunch=None):
        result = original(hwnd, relaunch)
        if result and relaunch and os.path.isfile(relaunch):
            try:
                from win32comext.propsys import propsys, pscon
                store = propsys.SHGetPropertyStoreForWindow(int(hwnd), propsys.IID_IPropertyStore)
                store.SetValue(pscon.PKEY_AppUserModel_RelaunchIconResource,
                               winidentity._variant(path + ",0"))
                store.Commit()
            except Exception:
                # The shell property store may be unavailable. Preserve the native result.
                pass
        return result

    winidentity.setWindowIdentity = set_window_identity
    winidentity._shamela_icon_installed = True
