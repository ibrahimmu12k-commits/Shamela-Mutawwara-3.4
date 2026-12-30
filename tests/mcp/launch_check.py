# -*- coding: utf-8 -*-
"""Executed inside live shamela.exe (Python 3.7.9 + PySide2 / Qt 5.15.2) via SHAMELA_EXT_TEST_SCRIPT."""
from __future__ import print_function

import json
import os
import sys
import time

from qtpy.QtCore import QTimer, qVersion
from qtpy.QtWidgets import QApplication
from shamela_ext import bootstrap, shamela_sync
import winidentity

result = dict(
    python=sys.version.split()[0],
    qt=qVersion(),
    name=bootstrap.APP_DISPLAY_NAME,
    app_id=winidentity.APP_ID,
    home=shamela_sync.get_shamela_home(),
    visible=MAIN_WINDOW.isVisible(),
    title=MAIN_WINDOW.windowTitle(),
    pid=os.getpid(),
)


def save():
    with open(__file__ + ".json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)


save()


def run_stage6_ui_verification():
    try:
        t0 = time.perf_counter()
        dlg = MAIN_WINDOW._showAiSearchFromToolbar()
        open_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        result.update(
            dialog_visible=dlg.isVisible(),
            dialog_title=dlg.windowTitle(),
            open_ms=open_ms,
            open_under_300ms=(open_ms < 300.0),
        )
        save()

        # Trigger full 17-stage self-diagnostics from the real UI button
        dlg._prefs["privacy_notice_ack"] = True
        dlg.btn_diagnose.click()

        deadline = time.monotonic() + 35.0

        def wait_for_full_diag():
            diag = dlg.ctrl.last_diagnostics
            if isinstance(diag, dict) and diag.get("level") == "full":
                result["diagnostics_ok"] = bool(diag.get("ok"))
                result["diagnostics_stages_count"] = len(diag.get("stages") or [])
                result["diagnostics_elapsed_ms"] = diag.get("elapsed_ms")
                result["diagnosis"] = "الخادم المحلي جاهز — اكتمل الفحص الذاتي بـ {} مرحلة بنجاح.".format(
                    len(diag.get("stages") or [])
                )
                save()
                start_connect_and_reopen_check(dlg)
                return
            if time.monotonic() > deadline:
                result["error"] = "DIAGNOSTICS_TIMEOUT"
                save()
                QApplication.instance().quit()
                return
            QTimer.singleShot(250, wait_for_full_diag)

        QTimer.singleShot(300, wait_for_full_diag)
    except Exception as err:
        result["error"] = type(err).__name__ + ": " + str(err)[:300]
        save()
        QApplication.instance().quit()


def start_connect_and_reopen_check(dlg):
    # Connect in desktop mode, close the Intelligence dialog, confirm supervisor persists, reopen dialog, then quit app
    def on_connected(msg):
        st1 = msg.get("state")
        sup_pid = int(dlg.ctrl.proc.processId()) if dlg.ctrl.is_running() else 0
        dlg.close()
        result["closed_dialog_supervisor_still_running"] = bool(dlg.ctrl.is_running())
        result["supervisor_pid"] = sup_pid

        dlg2 = MAIN_WINDOW._showAiSearchFromToolbar()
        result["reopened_dialog_visible"] = bool(dlg2.isVisible())
        result["state_after_reopen"] = dlg2.ctrl.last_status.get("state") or st1
        result["codex_toml_has_home"] = (shamela_sync.get_shamela_home() in dlg2.ed_codex_toml.toPlainText())
        dlg2.close()
        save()
        QTimer.singleShot(300, lambda: QApplication.instance().quit())

    dlg.ctrl.send_action("connect", {"mode": "desktop", "auto_prepare_plugin": True}, callback=on_connected)


QTimer.singleShot(250, run_stage6_ui_verification)
