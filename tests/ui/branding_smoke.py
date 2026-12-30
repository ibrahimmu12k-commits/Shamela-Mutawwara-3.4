# -*- coding: utf-8 -*-
"""Run in a separate Python 3.7.9 process with PySide2/Qt 5.15.2 and QtPy.

The original startup module comes from v3.4.0. No library engines or user data
are opened. Run once per QT_SCALE_FACTOR, with QT_QPA_PLATFORM=offscreen on Linux.
"""
import gc
import os
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "app/win/64/112/lib"
sys.path.insert(0, str(LIB))
sys.path.append(str(LIB / "library.zip"))

from shamela_ext import bootstrap, ui_identity

EXPECTED_NAME = "المكتبة الشيعية الشاملة 3.5"
ASSETS = LIB / "shamela_ext/branding"


def check_startup():
    # Stub only the Windows shell boundary. Exercise the actual import watcher
    # and the unmodified zipimport loader, including the preloaded module case.
    win = SimpleNamespace(setProcessIdentity=lambda: True, setWindowIdentity=lambda *_: True)
    sys.modules["winidentity"] = win
    if "--preload" in sys.argv:
        __import__("startupsplash")
    bootstrap.install()
    bootstrap.install()
    import startupsplash
    assert "library.zip" in startupsplash.__file__
    assert win.APP_NAME == EXPECTED_NAME and win.APP_ID.endswith(".3.5")
    assert startupsplash._shamela_identity_installed
    assert "PySide2.QtWidgets" not in sys.modules

    sizes = {100: (398, 122), 125: (498, 152), 150: (597, 183), 175: (696, 214),
             200: (796, 244), 225: (896, 274), 250: (995, 305), 300: (1194, 366)}
    for percent, size in sizes.items():
        scale, w, h, raw = ui_identity._picture(percent)
        assert scale == percent and (w, h) == size
        assert len(raw) == 4 * w * h and raw[:4] == bytes(4)
        assert all(max(b, g, r) <= a for b, g, r, a in struct.iter_unpack("BBBB", raw))
    assert ui_identity._picture(275)[0] == 300
    assert ui_identity._picture(75)[0] == 100

    # Loss of the replacement assets must leave the original splash usable.
    fallback = SimpleNamespace(_picture=lambda percent: ("original", percent))
    ui_identity.install_splash(fallback)
    original_path = ui_identity._ASSETS
    try:
        ui_identity._ASSETS = str(ASSETS / "missing")
        assert fallback._picture(150) == ("original", 150)
    finally:
        ui_identity._ASSETS = original_path
    return startupsplash


def check_qt(startupsplash):
    from qtpy.QtCore import qVersion
    from qtpy.QtGui import QImage
    from qtpy.QtWidgets import QApplication, QWidget
    assert qVersion() == "5.15.2"
    app = QApplication([])
    app.setApplicationName("المكتبة الشاملة")
    ui_identity.apply_application()
    ui_identity.apply_application()
    assert app.applicationName() == "المكتبة الشاملة"
    assert app.applicationDisplayName() == EXPECTED_NAME
    assert app.applicationVersion() == "3.5"
    window = QWidget()
    assert not window.windowIcon().pixmap(32, 32).isNull()
    splash = startupsplash._qtSplash()
    app.processEvents()
    gc.collect()
    assert splash.isVisible()
    scale = round(app.primaryScreen().devicePixelRatio() * 100)
    pct, w, h, expected = ui_identity._picture(scale)
    # Reading independently after garbage collection also checks QImage ownership.
    pixmap = splash.pixmap()
    assert abs(pixmap.devicePixelRatio() * 100 - pct) < .01
    image = pixmap.toImage().convertToFormat(QImage.Format_ARGB32_Premultiplied)
    assert (image.width(), image.height()) == (w, h)
    assert bytes(image.constBits()) == expected
    if os.environ.get("SPLASH_CAPTURE"):
        assert pixmap.save(os.environ["SPLASH_CAPTURE"])
    splash.close()
    app.processEvents()
    assert not splash.isVisible()
    print("PASS", pct, w, h, app.applicationDisplayName())


if __name__ == "__main__":
    check_qt(check_startup())
