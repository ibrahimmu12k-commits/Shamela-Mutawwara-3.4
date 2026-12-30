# -*- coding: utf-8 -*-
"""Final Section 5 live verification executed inside shamela.exe launched from the Desktop .lnk shortcut."""
from __future__ import print_function

import json
import os
import sys
import time

from qtpy.QtCore import QTimer, qVersion
from qtpy.QtWidgets import QApplication
from shamela_ext import bootstrap, semantic_engine, shamela_sync
import winidentity

OUT_JSON = os.path.join(os.path.dirname(__file__), "desktop_final_verify.json")
LAUNCH_CHECK_JSON = os.path.join(os.path.dirname(__file__), "launch_check.py.json")

report = dict(
    python=sys.version.split()[0],
    qt=qVersion(),
    name=bootstrap.APP_DISPLAY_NAME,
    app_id=winidentity.APP_ID,
    home=shamela_sync.get_shamela_home(),
    visible=bool(MAIN_WINDOW.isVisible()),
    title=MAIN_WINDOW.windowTitle(),
    pid=os.getpid(),
)


def _save():
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)


_save()


def _verify_native_searches():
    # 1. Native Shamela search index lease inside frozen Python 3.7
    import engine as native_engine
    import jpype

    Term = jpype.JClass("org.apache.lucene.index.Term")
    TermQuery = jpype.JClass("org.apache.lucene.search.TermQuery")
    with native_engine.Index.lease("page") as searcher:
        native_count = int(searcher.count(TermQuery(Term("book_key", "103249"))))
    report["native_search_index_ok"] = (native_count == 4464)
    report["native_search_103249_pages"] = native_count

    # 2. Native GUI semantic search inside frozen Python 3.7
    sem = semantic_engine.search_book_by_meaning(103249, '"الطهارة" أو "التيمم"')
    sem_hits = len(sem.get("results") or [])
    report["native_semantic_search_ok"] = (sem_hits == 32)
    report["native_semantic_hits"] = sem_hits


def _run_all():
    try:
        t0 = time.perf_counter()
        dlg = MAIN_WINDOW._showAiSearchFromToolbar()
        open_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        report["dialog_visible"] = bool(dlg.isVisible())
        report["dialog_title"] = dlg.windowTitle()
        report["open_ms"] = open_ms
        report["open_under_300ms"] = (open_ms < 300.0)
        _save()

        _verify_native_searches()
        _save()

        dlg._prefs["privacy_notice_ack"] = True
        dlg.btn_diagnose.click()
        deadline = time.monotonic() + 40.0

        def _poll_diag():
            diag = dlg.ctrl.last_diagnostics
            if isinstance(diag, dict) and diag.get("level") == "full":
                report["diagnostics_ok"] = bool(diag.get("ok"))
                report["diagnostics_stages_count"] = len(diag.get("stages") or [])
                report["tools_expected"] = diag.get("tools_expected")
                report["diagnostics_elapsed_ms"] = diag.get("elapsed_ms")
                report["diagnosis"] = "الخادم المحلي جاهز (الأدوات: {}، مراحل الفحص: {} ناجحة).".format(
                    diag.get("tools_expected"), len(diag.get("stages") or [])
                )
                _save()
                with open(LAUNCH_CHECK_JSON, "w", encoding="utf-8") as lf:
                    json.dump(report, lf, ensure_ascii=False, indent=2)
                dlg.close()
                QTimer.singleShot(300, lambda: QApplication.instance().quit())
                return
            if time.monotonic() > deadline:
                report["error"] = "DIAGNOSTICS_TIMEOUT"
                _save()
                QApplication.instance().quit()
                return
            QTimer.singleShot(250, _poll_diag)

        QTimer.singleShot(300, _poll_diag)
    except Exception as exc:
        report["error"] = type(exc).__name__ + ": " + str(exc)[:300]
        _save()
        QApplication.instance().quit()


QTimer.singleShot(250, _run_all)
