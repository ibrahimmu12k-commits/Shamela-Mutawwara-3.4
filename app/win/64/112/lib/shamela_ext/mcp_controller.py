# -*- coding: utf-8 -*-
"""Asynchronous Qt QProcess controller for Shamela 3.4 MCP Supervisor (Python 3.7.9 + Qt 5.15.2)."""
from __future__ import print_function

import json
import os
import uuid

from qtpy.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal
from shamela_ext import shamela_sync

_CONTROLLER_SINGLETON = None


def get_mcp_controller():
    global _CONTROLLER_SINGLETON
    if _CONTROLLER_SINGLETON is None:
        _CONTROLLER_SINGLETON = McpSupervisorController()
    return _CONTROLLER_SINGLETON


def shutdown_mcp_supervisor():
    global _CONTROLLER_SINGLETON
    if _CONTROLLER_SINGLETON is not None:
        _CONTROLLER_SINGLETON.shutdown_blocking()
        _CONTROLLER_SINGLETON = None


def maybe_autostart_mcp():
    """Start supervisor and auto-connect ONLY if user previously acknowledged privacy notice and opted in."""
    try:
        local_app = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local")
        base_dir = os.path.join(local_app, "ShamelaMutawwara", "3.4", "MCP")
        if not os.path.isdir(base_dir):
            return
        from shamela_ext.mcp_cred_store import get_installation_id

        home = os.path.abspath(shamela_sync.get_shamela_home())
        inst_id = get_installation_id(home)
        prefs_file = os.path.join(base_dir, inst_id, "preferences.json")
        if not os.path.isfile(prefs_file):
            return
        with open(prefs_file, "rb") as f:
            prefs = json.loads(f.read().decode("utf-8"))
        if not (isinstance(prefs, dict) and prefs.get("auto_connect") and prefs.get("privacy_notice_ack")):
            return
        mode = prefs.get("preferred_mode") or "desktop"
        ctrl = get_mcp_controller()
        ctrl.ensure_started()
        if mode == "http":
            ctrl.send_action("start_local_http", {"mode": "http", "port": int(prefs.get("http_port") or 18755)})
        elif mode == "tunnel":
            ctrl.send_action("start_tunnel", {"mode": "tunnel"})
        else:
            ctrl.send_action("connect", {"mode": "desktop"})
    except Exception:
        pass


class McpSupervisorController(QObject):
    status_updated = Signal(dict)
    diagnostics_ready = Signal(dict)
    action_completed = Signal(str, dict)
    action_failed = Signal(str, str, dict)

    def __init__(self, parent=None):
        super(McpSupervisorController, self).__init__(parent)
        self.home = os.path.abspath(shamela_sync.get_shamela_home())
        self.py_exe = os.path.join(self.home, "ext_runtime", "python", "python.exe")
        self.src_dir = os.path.join(self.home, "ext_runtime", "src")
        self.proc = None
        self._rx_buffer = b""
        self._tx_queue = []
        self._pending = {}
        self._shutting_down = False
        self.last_status = {
            "state": "DISABLED",
            "mode": "desktop",
            "http_port": 18755,
            "runtime_ready": True,
            "catalog_ready": True,
            "index_ready": True,
            "plugin_installed": False,
            "tools_expected": 17,
            "tools_discovered": False,
            "client_verified": False,
            "error_code": None,
        }
        self.last_diagnostics = None

    def is_running(self):
        return self.proc is not None and self.proc.state() != QProcess.NotRunning

    def ensure_started(self):
        if self._shutting_down:
            return False
        if self.is_running():
            return True
        if not os.path.isfile(self.py_exe):
            self.last_status = dict(self.last_status, state="ERROR", error_code="RUNTIME_MISSING", runtime_ready=False)
            self.status_updated.emit(dict(self.last_status))
            return False

        p = QProcess(self)
        self.proc = p
        self._rx_buffer = b""
        env = QProcessEnvironment()
        for key in (
            "SystemRoot",
            "WINDIR",
            "SYSTEMDRIVE",
            "USERPROFILE",
            "LOCALAPPDATA",
            "APPDATA",
            "TEMP",
            "TMP",
            "PROGRAMDATA",
            "PROGRAMFILES",
            "PROGRAMFILES(X86)",
            "COMSPEC",
            "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE",
        ):
            val = os.environ.get(key)
            if val:
                env.insert(key, val)
        sys_root = os.environ.get("SystemRoot", "C:\\Windows")
        env.insert("PATH", os.path.join(sys_root, "System32") + ";" + sys_root)
        env.insert("PYTHONPATH", self.src_dir)
        env.insert("PYTHONUTF8", "1")
        p.setProcessEnvironment(env)
        p.setWorkingDirectory(self.home)
        p.readyReadStandardOutput.connect(self._on_stdout)
        p.readyReadStandardError.connect(self._on_stderr)
        p.started.connect(self._flush_tx_queue)
        p.finished.connect(self._on_finished)
        p.start(self.py_exe, ["-B", "-X", "utf8", "-m", "shamela_mcp.supervisor"])
        return True

    def send_action(self, action, params=None, callback=None):
        req_id = "ui-" + uuid.uuid4().hex[:12]
        payload = {"schema_version": 1, "request_id": req_id, "action": str(action)}
        if isinstance(params, dict):
            payload.update(params)
        self._pending[req_id] = (str(action), callback)
        raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        if not self.ensure_started():
            self._pending.pop(req_id, None)
            if callback is not None:
                callback(dict(self.last_status))
            return req_id
        if self.proc.state() == QProcess.Running:
            self.proc.write(raw)
        else:
            self._tx_queue.append(raw)
        return req_id

    def _flush_tx_queue(self):
        if self.proc is None or self.proc.state() != QProcess.Running:
            return
        while self._tx_queue:
            chunk = self._tx_queue.pop(0)
            self.proc.write(chunk)

    def _on_stderr(self):
        if self.proc is not None:
            self.proc.readAllStandardError()

    def _on_stdout(self):
        if self.proc is None:
            return
        self._rx_buffer += bytes(self.proc.readAllStandardOutput())
        while b"\n" in self._rx_buffer:
            line, self._rx_buffer = self._rx_buffer.split(b"\n", 1)
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line.decode("utf-8", "replace"))
            except Exception:
                continue
            if not isinstance(msg, dict):
                continue
            self._handle_message(msg)

    def _handle_message(self, msg):
        if "state" in msg:
            self.last_status = dict(msg)
            self.status_updated.emit(dict(msg))
        if isinstance(msg.get("diagnostics"), dict):
            self.last_diagnostics = dict(msg["diagnostics"])
            self.diagnostics_ready.emit(dict(msg["diagnostics"]))
        req_id = msg.get("request_id")
        if req_id and req_id in self._pending:
            act_name, cb = self._pending.pop(req_id)
            err = msg.get("error_code")
            if err:
                self.action_failed.emit(act_name, str(err), dict(msg))
            else:
                self.action_completed.emit(act_name, dict(msg))
            if cb is not None:
                try:
                    cb(dict(msg))
                except Exception:
                    pass

    def _on_finished(self, *_args):
        p = self.proc
        self.proc = None
        self._tx_queue = []
        pending = list(self._pending.values())
        self._pending.clear()
        if not self._shutting_down:
            self.last_status = dict(
                self.last_status,
                state="DISABLED",
                client_verified=False,
                tools_discovered=False,
            )
            self.status_updated.emit(dict(self.last_status))
        for _act, cb in pending:
            if cb is not None:
                try:
                    cb(dict(self.last_status))
                except Exception:
                    pass
        if p is not None:
            p.deleteLater()

    def shutdown_blocking(self):
        self._shutting_down = True
        p = self.proc
        if p is None or p.state() == QProcess.NotRunning:
            self.proc = None
            return
        try:
            msg = json.dumps({"schema_version": 1, "request_id": "ui-shutdown", "action": "shutdown"}) + "\n"
            p.write(msg.encode("utf-8"))
            p.waitForBytesWritten(500)
            p.closeWriteChannel()
            if not p.waitForFinished(3500):
                p.terminate()
                if not p.waitForFinished(1500):
                    p.kill()
                    p.waitForFinished(1000)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
        self.proc = None
