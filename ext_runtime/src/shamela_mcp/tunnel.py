"""Unified OpenAI Secure MCP Tunnel manager (v0.0.23). Shell-free, hash-pinned, and secret-isolated."""
import ctypes
from ctypes import wintypes as W
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time

import win32api
import win32event

from . import credentials, diagnostics
from .config import ROOT, installation
from .diagnostics import TUNNEL_BINARY_SHA256, redact_obj, redact_text
from .health import create_private_health_url_file, poll_tunnel_health
from .ipc import expected as expected_bridge_sha256
from .process_manager import clean_env, delay, kernel
from .security import Fault, check, safe_data

TUNNEL_ID_RE = re.compile(r'^tunnel_([a-z0-9]{4}_)?[a-z0-9]{32}$')
API_KEY_RE = re.compile(r'^[!-~]{16,2200}$')
TUNNEL_BINARY_SIZE = 26949120

PERMANENT_TUNNEL_ERRORS = {
    'TUNNEL_BINARY_INVALID',
    'BRIDGE_BINARY_INVALID',
    'TUNNEL_ID_INVALID',
    'TUNNEL_UNAUTHORIZED',
    'TUNNEL_FORBIDDEN',
    'TUNNEL_ASSOCIATION_REQUIRED',
    'RUNTIME_MISSING',
    'CREDENTIAL_NOT_FOUND',
    'CREDENTIAL_INVALID_FORMAT',
}


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ('dwSize', W.DWORD),
        ('cntUsage', W.DWORD),
        ('th32ProcessID', W.DWORD),
        ('th32DefaultHeapID', ctypes.c_size_t),
        ('th32ModuleID', W.DWORD),
        ('cntThreads', W.DWORD),
        ('th32ParentProcessID', W.DWORD),
        ('pcPriClassBase', ctypes.c_long),
        ('dwFlags', W.DWORD),
        ('szExeFile', W.WCHAR * 260),
    ]


def _sha256(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def validate_tunnel_id(tunnel_id):
    tid = str(tunnel_id or '').strip()
    check(bool(TUNNEL_ID_RE.fullmatch(tid)), 'TUNNEL_ID_INVALID')
    return tid


def validate_runtime_key(api_key):
    key = str(api_key or '').strip()
    check(bool(API_KEY_RE.fullmatch(key)), 'CREDENTIAL_INVALID_FORMAT')
    return key


def verify_tunnel_binary(home=ROOT):
    exe = Path(home).resolve() / 'ext_runtime' / 'bin' / 'tunnel-client.exe'
    check(exe.is_file(), 'RUNTIME_MISSING')
    check(exe.stat().st_size == TUNNEL_BINARY_SIZE and _sha256(exe) == TUNNEL_BINARY_SHA256, 'TUNNEL_BINARY_INVALID')
    return exe


def verify_bridge_binary(home=ROOT):
    home = Path(home).resolve()
    exe = home / 'ext_runtime' / 'bin' / 'shamela-mcp-bridge.exe'
    sha_file = home / 'integrations' / 'chatgpt' / 'bridge-src' / 'bridge.sha256'
    check(exe.is_file() and sha_file.is_file(), 'RUNTIME_MISSING')
    check(_sha256(exe) == sha_file.read_text('ascii').strip(), 'BRIDGE_BINARY_INVALID')
    return exe


def parse_command_argv(command_str):
    """Exact Python mirror of Go v0.0.23 runtimeconfig.parseCommandArgv for preflight verification."""
    s = str(command_str or '')
    args = []
    cur = []
    in_token = False
    quote = None
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if quote is None:
            if ch.isspace():
                if in_token:
                    args.append(''.join(cur))
                    cur.clear()
                    in_token = False
                i += 1
                continue
            if ch in ('"', "'"):
                quote = ch
                in_token = True
                i += 1
                continue
            if ch == '\\':
                check(i + 1 < n, 'INVALID_MCP_COMMAND')
                cur.append(s[i + 1])
                in_token = True
                i += 2
                continue
            cur.append(ch)
            in_token = True
            i += 1
        elif quote == "'":
            if ch == "'":
                quote = None
            else:
                cur.append(ch)
            i += 1
        else:  # double quote '"'
            if ch == '"':
                quote = None
                i += 1
            elif ch == '\\':
                check(i + 1 < n, 'INVALID_MCP_COMMAND')
                nxt = s[i + 1]
                if nxt in ('"', '\\'):
                    cur.append(nxt)
                    i += 2
                else:
                    cur.append(nxt)
                    i += 2
            else:
                cur.append(ch)
                i += 1
    check(quote is None, 'INVALID_MCP_COMMAND')
    if in_token:
        args.append(''.join(cur))
    check(bool(args), 'INVALID_MCP_COMMAND')
    return args


def format_bridge_command(bridge_path, instance_id):
    """Format --mcp.command with forward slashes and Go-compatible quoting, then self-verify roundtrip."""
    check(bool(re.fullmatch(r'[0-9a-f]{32}', str(instance_id or ''))), 'INVALID_CONFIGURATION')
    fwd = Path(bridge_path).resolve().as_posix()
    check('\n' not in fwd and '\r' not in fwd and '\x00' not in fwd, 'INVALID_MCP_COMMAND')
    escaped = fwd.replace('\\', '\\\\').replace('"', '\\"')
    cmd = f'"{escaped}" --instance {instance_id}'
    parsed = parse_command_argv(cmd)
    check(parsed == [fwd, '--instance', instance_id], 'INVALID_MCP_COMMAND')
    return cmd


def build_tunnel_common_flags(tunnel_id, bridge_cmd, max_concurrent=4):
    tid = validate_tunnel_id(tunnel_id)
    check(1 <= int(max_concurrent) <= 10, 'INVALID_ARGUMENT')
    parse_command_argv(bridge_cmd)
    return [
        '--control-plane.tunnel-id',
        tid,
        '--control-plane.api-key',
        'env:CONTROL_PLANE_API_KEY',
        '--control-plane.poll-channel',
        'main',
        '--mcp.command',
        bridge_cmd,
        '--mcp.stdio-failure-policy',
        'restart',
        '--mcp.max-concurrent-requests',
        str(int(max_concurrent)),
        '--admin-ui.enabled=false',
        '--log.format',
        'json',
        '--log.level',
        'warn',
    ]


def build_tunnel_run_argv(home, tunnel_id, health_url_file, max_concurrent=4):
    home = Path(home).resolve()
    exe = verify_tunnel_binary(home)
    bridge = verify_bridge_binary(home)
    bridge_cmd = format_bridge_command(bridge, installation(home))
    flags = build_tunnel_common_flags(tunnel_id, bridge_cmd, max_concurrent=max_concurrent)
    argv = [
        str(exe),
        'run',
        *flags,
        '--health.listen-addr',
        '127.0.0.1:0',
        '--health.url-file',
        str(Path(health_url_file).resolve()),
    ]
    # Hard safety invariant: never allow raw logging, remote UI, or inline API keys in argv
    joined = ' '.join(argv).lower()
    check('--log.http-raw-unsafe' not in joined and '--allow-remote-ui' not in joined and 'sk-' not in joined, 'POLICY_DENIED')
    return argv


def acquire_tunnel_lock(tunnel_id):
    """Per-tunnel Windows mutex derived strictly from tunnel_id digest (never contains API key)."""
    tid = validate_tunnel_id(tunnel_id)
    digest = hashlib.sha256(tid.encode('ascii')).hexdigest()[:32]
    handle = win32event.CreateMutex(None, False, f'Local\\ShamelaMCP.Tunnel.{digest}')
    if win32api.GetLastError() == 183:
        handle.Close()
        raise Fault('TUNNEL_ALREADY_RUNNING')
    return handle


def _run_sanitized_cli(argv, api_key=None, timeout=20.0, cwd=ROOT):
    env = clean_env()
    if api_key is not None:
        env['CONTROL_PLANE_API_KEY'] = api_key
    proc = subprocess.run(
        argv,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=timeout,
        shell=False,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    out = redact_text(proc.stdout or '')
    err = redact_text(proc.stderr or '')
    parsed = None
    if (proc.stdout or '').strip().startswith('{'):
        try:
            parsed = redact_obj(json.loads(proc.stdout))
        except ValueError:
            parsed = None
    return {
        'returncode': proc.returncode,
        'json': parsed,
        'stdout': out[:4000],
        'stderr': err[:2000],
    }


def run_tunnel_doctor(home, tunnel_id, api_key, explain=False, base_url=None):
    home = Path(home).resolve()
    exe = verify_tunnel_binary(home)
    bridge = verify_bridge_binary(home)
    tid = validate_tunnel_id(tunnel_id)
    key = validate_runtime_key(api_key)
    bridge_cmd = format_bridge_command(bridge, installation(home))
    argv = [
        str(exe),
        'doctor',
        '--json',
        *(['--explain'] if explain else []),
        *build_tunnel_common_flags(tid, bridge_cmd),
        '--health.listen-addr',
        '127.0.0.1:0',
    ]
    if base_url:
        argv.extend(['--control-plane.base-url', str(base_url)])
    res = _run_sanitized_cli(argv, api_key=key, timeout=15.0, cwd=home)
    return {
        'ok': res['returncode'] == 0 and (res['json'] or {}).get('result') == 'ok',
        'returncode': res['returncode'],
        'report': res['json'],
    }


def inspect_tunnel_metadata(home, tunnel_id, api_key, base_url=None):
    """Run 'tunnel-client admin --json tunnels get <TUNNEL_ID>' using the runtime key."""
    home = Path(home).resolve()
    exe = verify_tunnel_binary(home)
    tid = validate_tunnel_id(tunnel_id)
    key = validate_runtime_key(api_key)
    argv = [str(exe), 'admin', '--json', 'tunnels', 'get', tid]
    if base_url:
        argv.extend(['--control-plane.base-url', str(base_url)])
    res = _run_sanitized_cli(argv, api_key=key, timeout=15.0, cwd=home)
    combined = (res['stdout'] + '\n' + res['stderr']).lower()
    if res['returncode'] != 0:
        if '401' in combined or 'unauthorized' in combined or 'invalid_api_key' in combined:
            raise Fault('TUNNEL_UNAUTHORIZED')
        if '403' in combined or 'forbidden' in combined or 'permission' in combined:
            raise Fault('TUNNEL_FORBIDDEN')
        if 'tls' in combined or 'x509' in combined or 'certificate' in combined:
            raise Fault('TLS_FAILED')
        if 'dial tcp' in combined or 'no such host' in combined or 'timeout' in combined or 'refused' in combined:
            raise Fault('NETWORK_OFFLINE')
        raise Fault('TUNNEL_ID_INVALID' if '404' in combined or 'not found' in combined else 'TUNNEL_FORBIDDEN')
    info = res['json'] if isinstance(res['json'], dict) else {}
    workspaces = info.get('workspace_ids')
    if isinstance(workspaces, list) and len(workspaces) == 0:
        raise Fault('TUNNEL_ASSOCIATION_REQUIRED')
    return {
        'ok': True,
        'tunnel_id': tid,
        'name': info.get('name'),
        'workspace_associated': not (isinstance(workspaces, list) and len(workspaces) == 0),
    }


def configure_tunnel_credentials(home, tunnel_id, api_key, verify=False, base_url=None):
    """Validate format, run offline doctor preflight, optionally verify live metadata, and save to Credential Manager."""
    home = Path(home).resolve()
    tid = validate_tunnel_id(tunnel_id)
    key = validate_runtime_key(api_key)
    doc = run_tunnel_doctor(home, tid, key, explain=True, base_url=base_url)
    check(doc['ok'], 'INVALID_CONFIGURATION')
    meta = None
    if verify:
        meta = inspect_tunnel_metadata(home, tid, key, base_url=base_url)
    credentials.write(home, 'tunnel', id=tid, key=key)
    return {
        'saved': True,
        'tunnel_id': tid,
        'doctor_ok': doc['ok'],
        'metadata': meta,
    }


def parent_pid_of(target_pid):
    snap = kernel.CreateToolhelp32Snapshot(2, 0)
    if snap in (0, None, ctypes.c_void_p(-1).value):
        return None
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = kernel.Process32FirstW(W.HANDLE(snap), ctypes.byref(entry))
        while ok:
            if int(entry.th32ProcessID) == int(target_pid):
                return int(entry.th32ParentProcessID)
            ok = kernel.Process32NextW(W.HANDLE(snap), ctypes.byref(entry))
    finally:
        kernel.CloseHandle(W.HANDLE(snap))
    return None


class TunnelManager:
    """Supervises tunnel-client.exe, enforces duplicate lock, and monitors real component health."""

    def __init__(self, home, jobs, on_update, base_url=None):
        self.home = Path(home).resolve()
        self.jobs = jobs
        self.on_update = on_update
        self.base_url = base_url
        self.lock = threading.RLock()
        self.tunnel_mutex = None
        self.proc = None
        self.health_file = None
        self.running = False
        self.last_snapshot = None
        self.last_error = None
        self._stop_event = threading.Event()
        self._monitor_thread = None

    def owns(self, bridge_pid):
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                return False
            expected_parent = self.proc.pid
        return parent_pid_of(bridge_pid) == expected_parent

    def is_polling(self):
        with self.lock:
            snap = self.last_snapshot or {}
            return snap.get('derived_state') in ('TUNNEL_READY', 'POLLING', 'MCP_DISCOVERED', 'TOOLS_DISCOVERED')

    def snapshot(self):
        with self.lock:
            return dict(self.last_snapshot) if self.last_snapshot else None

    def start(self):
        creds = credentials.read(self.home, 'tunnel')
        tid = validate_tunnel_id(creds['id'])
        key = validate_runtime_key(creds['key'])
        doc = run_tunnel_doctor(self.home, tid, key, base_url=self.base_url)
        check(doc['ok'], 'INVALID_CONFIGURATION')

        t_mutex = acquire_tunnel_lock(tid)
        try:
            with self.lock:
                self.tunnel_mutex = t_mutex
                self.running = True
                self._stop_event.clear()
                self._spawn_locked(tid, key)
                self._monitor_thread = threading.Thread(target=self._monitor_loop, args=(tid,), daemon=True)
                self._monitor_thread.start()
        except BaseException:
            self.running = False
            with self.lock:
                self.tunnel_mutex = None
            t_mutex.Close()
            raise

    def _spawn_locked(self, tid, key):
        if self.health_file is not None:
            self.health_file.unlink(missing_ok=True)
        self.health_file = create_private_health_url_file(self.home)
        argv = build_tunnel_run_argv(self.home, tid, self.health_file)
        if self.base_url:
            argv.extend(['--control-plane.base-url', str(self.base_url)])
        self.proc = self.jobs.start(argv, secret=key, drain=True)
        diagnostics.record('start', b'tunnel', home=self.home)

    def _monitor_loop(self, tid):
        attempt = 0
        url_wait_started = time.monotonic()
        while not self._stop_event.is_set():
            with self.lock:
                if not self.running:
                    return
                proc = self.proc
                hfile = self.health_file

            if proc is None:
                return

            if proc.poll() is not None:
                # Child exited; never restart if permanent auth/config/binary failure occurred
                with self.lock:
                    err = self.last_error
                if err in PERMANENT_TUNNEL_ERRORS or self._stop_event.is_set():
                    self.on_update('ACTION_REQUIRED' if err in ('TUNNEL_UNAUTHORIZED', 'TUNNEL_FORBIDDEN', 'TUNNEL_ASSOCIATION_REQUIRED') else 'ERROR', err or 'NETWORK_OFFLINE')
                    return
                wait_s = delay(attempt)
                attempt += 1
                self.on_update('RECONNECTING', 'NETWORK_OFFLINE')
                if self._stop_event.wait(wait_s):
                    return
                try:
                    creds = credentials.read(self.home, 'tunnel')
                    with self.lock:
                        if not self.running:
                            return
                        self._spawn_locked(tid, creds['key'])
                    url_wait_started = time.monotonic()
                except Fault as exc:
                    self.on_update('ERROR', str(exc))
                    return
                continue

            if hfile is not None and hfile.is_file() and hfile.stat().st_size > 0:
                try:
                    snap = poll_tunnel_health(hfile, proc.pid)
                    attempt = 0
                    with self.lock:
                        self.last_snapshot = snap
                        if snap['error_code']:
                            self.last_error = snap['error_code']
                    self.on_update(snap['derived_state'], snap['error_code'])
                except Fault as exc:
                    code = str(exc)
                    if code == 'POLICY_DENIED':
                        with self.lock:
                            self.last_error = 'POLICY_DENIED'
                        self.jobs.stop(proc)
                        self.on_update('ERROR', 'POLICY_DENIED')
                        return
            elif time.monotonic() - url_wait_started > 20.0:
                self.on_update('CONNECTING', None)

            self._stop_event.wait(1.0)

    def stop(self):
        self._stop_event.set()
        with self.lock:
            self.running = False
            proc = self.proc
            hfile = self.health_file
            t_mutex = self.tunnel_mutex
            self.proc = None
            self.health_file = None
            self.tunnel_mutex = None
        if proc is not None:
            self.jobs.stop(proc)
            diagnostics.record('stop', b'tunnel', home=self.home)
        if hfile is not None:
            hfile.unlink(missing_ok=True)
        if t_mutex is not None:
            try:
                t_mutex.Close()
            except Exception:
                pass


def main(argv=None):
    """CLI entry point used exclusively by start_shamela_tunnel.py."""
    import argparse
    import signal

    parser = argparse.ArgumentParser(allow_abbrev=False, description='Shamela 3.4 Official Secure MCP Tunnel Runner')
    parser.add_argument('--shamela-home', type=Path, default=ROOT)
    parser.add_argument('--doctor-only', action='store_true')
    args = parser.parse_args(argv)
    home = args.shamela_home.resolve()

    if args.doctor_only:
        creds = credentials.read(home, 'tunnel')
        rep = run_tunnel_doctor(home, creds['id'], creds['key'], explain=True)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        raise SystemExit(0 if rep['ok'] else 2)

    from .supervisor import Supervisor

    sup = Supervisor(home)
    done = threading.Event()

    def _handle_sig(*_a):
        done.set()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)
    try:
        sup.handle({'schema_version': 1, 'request_id': 'cli-tunnel', 'action': 'start_tunnel'})
        while not done.wait(1.0):
            st = sup.status()
            if st['state'] in ('ERROR', 'ACTION_REQUIRED') and st['error_code'] in PERMANENT_TUNNEL_ERRORS:
                raise SystemExit(st['error_code'])
    finally:
        sup.close()
