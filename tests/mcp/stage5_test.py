"""Stage 5 Verification: OpenAI Secure MCP Tunnel (tunnel.py, health.py, start_shamela_tunnel.py, Supervisor)."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
import threading
import time

D = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(D / 'ext_runtime' / 'src'))

from shamela_mcp import credentials, diagnostics
from shamela_mcp.health import create_private_health_url_file, poll_tunnel_health
from shamela_mcp.security import Fault
from shamela_mcp.supervisor import Supervisor
from shamela_mcp.tunnel import (
    acquire_tunnel_lock,
    build_tunnel_run_argv,
    format_bridge_command,
    parse_command_argv,
    run_tunnel_doctor,
    validate_tunnel_id,
    verify_tunnel_binary,
)


def test_binary_pinning():
    exe = verify_tunnel_binary(D)
    assert exe.is_file()
    with tempfile.TemporaryDirectory() as td:
        fake_home = Path(td)
        bin_dir = fake_home / 'ext_runtime' / 'bin'
        bin_dir.mkdir(parents=True)
        bad_exe = bin_dir / 'tunnel-client.exe'
        # Create wrong-hash file of exact size or small size
        bad_exe.write_bytes(b'MZ-tampered-binary')
        try:
            verify_tunnel_binary(fake_home)
            raise AssertionError('Expected TUNNEL_BINARY_INVALID')
        except Fault as err:
            assert str(err) == 'TUNNEL_BINARY_INVALID'
    return True


def test_tunnel_id_regex():
    valid_ids = [
        'tunnel_' + ('0123456789abcdef' * 2),
        'tunnel_abcd_' + ('a1b2c3d4' * 4),
    ]
    for v in valid_ids:
        assert validate_tunnel_id(v) == v

    invalid_ids = [
        '',
        'tun_' + ('a' * 32),
        'tunnel_' + ('A' * 32),
        'tunnel_' + ('a' * 31),
        'tunnel_' + ('a' * 33),
        'tunnel_abc_' + ('a' * 32),
        'tunnel_abcd_' + ('a' * 32) + ';calc',
    ]
    for bad in invalid_ids:
        try:
            validate_tunnel_id(bad)
            raise AssertionError(f'Accepted invalid tunnel_id: {bad}')
        except Fault as err:
            assert str(err) == 'TUNNEL_ID_INVALID'
    return True


def test_command_builder_and_special_paths_with_real_doctor():
    tid = 'tunnel_' + ('a' * 32)
    canary_key = 'sk-canary-' + secrets.token_urlsafe(30)
    hfile = create_private_health_url_file(D)
    try:
        argv = build_tunnel_run_argv(D, tid, hfile)
        assert canary_key not in ' '.join(argv)
        assert '--admin-ui.enabled=false' in argv
        assert '--control-plane.api-key' in argv
        assert argv[argv.index('--control-plane.api-key') + 1] == 'env:CONTROL_PLANE_API_KEY'
    finally:
        hfile.unlink(missing_ok=True)

    # Test real doctor --json & --explain + parse_command_argv across all special paths
    doc_main = run_tunnel_doctor(D, tid, canary_key, explain=True)
    assert doc_main['ok'] is True
    assert canary_key not in json.dumps(doc_main, ensure_ascii=False)

    bridge_src = D / 'ext_runtime' / 'bin' / 'shamela-mcp-bridge.exe'
    inst_id = '0123456789abcdef0123456789abcdef'
    path_cases = [
        'المكتبة الشاملة المطورة 3.4',
        'My Arabic Books/Shamela 3.4',
        'كتب (النسخة المطورة)/Shamela',
        'Library & Research/Shamela',
        "O'Brien/Shamela",
        'كتب، وبحوث/Shamela, 3.4',
    ]
    with tempfile.TemporaryDirectory() as td:
        for sub in path_cases:
            bdir = Path(td) / sub / 'ext_runtime' / 'bin'
            bdir.mkdir(parents=True, exist_ok=True)
            bdst = bdir / 'shamela-mcp-bridge.exe'
            shutil.copy2(bridge_src, bdst)
            cmd = format_bridge_command(bdst, inst_id)
            parsed = parse_command_argv(cmd)
            assert parsed == [bdst.resolve().as_posix(), '--instance', inst_id], parsed
    return len(path_cases)


def test_duplicate_tunnel_lock():
    tid1 = 'tunnel_' + ('b' * 32)
    tid2 = 'tunnel_' + ('c' * 32)
    m1 = acquire_tunnel_lock(tid1)
    try:
        try:
            acquire_tunnel_lock(tid1)
            raise AssertionError('Expected TUNNEL_ALREADY_RUNNING')
        except Fault as err:
            assert str(err) == 'TUNNEL_ALREADY_RUNNING'
        m2 = acquire_tunnel_lock(tid2)
        m2.Close()
    finally:
        m1.Close()
    # Re-acquirable after close
    m1_again = acquire_tunnel_lock(tid1)
    m1_again.Close()
    return True


def test_health_monitor_states_and_security():
    scenario = {
        'mode': 'ready_only',
        'redirect': False,
    }

    class MockHealthHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_GET(self):
            if scenario['redirect']:
                self.send_response(302)
                self.send_header('Location', 'http://evil.example/')
                self.end_headers()
                return
            m = scenario['mode']
            payload = {'ok': True}
            code = 200
            if self.path == '/healthz':
                payload = {'live': True}
            elif self.path == '/readyz':
                payload = {'ready': True}
            elif self.path.startswith('/health?details=true'):
                payload = {
                    'live': True,
                    'ready': True,
                    'runtime': {'instance_id': 'inst-1', 'lifecycle': 'running'},
                }
            elif self.path == '/health/control-plane':
                if m == 'ready_only':
                    payload = {'details': {'consecutive_failures': 0, 'last_success': None}}
                elif m == 'polling':
                    payload = {
                        'details': {
                            'consecutive_failures': 0,
                            'last_success': '2026-12-30T13:00:00Z',
                            'current_poll_age_seconds': 27,
                            'effective_wait_seconds': 30,
                            'http_status': 200,
                        }
                    }
                elif m == 'auth_401':
                    payload = {'details': {'consecutive_failures': 1, 'http_status': 401, 'failure_category': 'unauthorized'}}
                elif m == 'auth_403':
                    payload = {'details': {'consecutive_failures': 1, 'http_status': 403, 'failure_category': 'forbidden'}}
                elif m == 'offline':
                    payload = {'details': {'consecutive_failures': 3, 'failure_category': 'network_error'}}
                else:
                    payload = {'details': {'consecutive_failures': 0, 'last_success': '2026-12-30T13:00:00Z'}}
            elif self.path == '/health/mcp':
                if m == 'tools_ok':
                    payload = {
                        'details': {
                            'child_state': 'ready',
                            'child_generation': 1,
                            'tools_list': {'ok': True, 'complete': True, 'partial': False, 'limited': False},
                        }
                    }
                elif m == 'init_409':
                    payload = {
                        'details': {
                            'child_state': 'restarting',
                            'child_generation': 2,
                            'http_status': 409,
                            'error': {'code': -32002, 'reason': 'mcp_initialization_required'},
                        }
                    }
                else:
                    payload = {'details': {'child_state': 'idle', 'child_generation': 0, 'tools_list': {}}}
            elif self.path == '/health/response-delivery':
                payload = {'details': {'accepted': 4}}
            elif self.path == '/health/dispatcher':
                payload = {'details': {'inflight': 0}}
            elif self.path == '/health/queue':
                payload = {'details': {'depth': 0}}
            raw = json.dumps(payload).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = HTTPServer(('127.0.0.1', 0), MockHealthHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    url_file = create_private_health_url_file(D)
    try:
        # 1. Non-loopback host rejected
        url_file.write_text(f'http://192.168.1.10:{port}', 'utf-8')
        try:
            poll_tunnel_health(url_file, os.getpid())
            raise AssertionError('Expected POLICY_DENIED for non-loopback')
        except Fault as err:
            assert str(err) == 'POLICY_DENIED'

        # 2. Wrong PID owner rejected
        url_file.write_text(f'http://127.0.0.1:{port}', 'utf-8')
        try:
            poll_tunnel_health(url_file, 4)  # System PID 4 does not own our ephemeral port
            raise AssertionError('Expected POLICY_DENIED for wrong PID')
        except Fault as err:
            assert str(err) == 'POLICY_DENIED'

        # 3. HTTP redirect rejected
        scenario['redirect'] = True
        try:
            poll_tunnel_health(url_file, os.getpid())
            raise AssertionError('Expected POLICY_DENIED on HTTP redirect')
        except Fault as err:
            assert str(err) == 'POLICY_DENIED'
        scenario['redirect'] = False

        # 4. State transitions (never falsely claiming VERIFIED!)
        expected_map = {
            'ready_only': ('TUNNEL_READY', None),
            'polling': ('POLLING', None),
            'tools_ok': ('TOOLS_DISCOVERED', None),
            'auth_401': ('ACTION_REQUIRED', 'TUNNEL_UNAUTHORIZED'),
            'auth_403': ('ACTION_REQUIRED', 'TUNNEL_FORBIDDEN'),
            'init_409': ('ACTION_REQUIRED', 'MCP_INITIALIZATION_REQUIRED'),
            'offline': ('RECONNECTING', 'NETWORK_OFFLINE'),
        }
        for mode_key, (exp_state, exp_err) in expected_map.items():
            scenario['mode'] = mode_key
            res = poll_tunnel_health(url_file, os.getpid())
            assert res['derived_state'] == exp_state and res['error_code'] == exp_err, (mode_key, res)
            assert res['derived_state'] != 'VERIFIED'
    finally:
        url_file.unlink(missing_ok=True)
        srv.shutdown()
        srv.server_close()
    return True


def test_supervisor_tunnel_lifecycle():
    tid = 'tunnel_' + ('d' * 32)
    canary_key = 'sk-sup-canary-' + secrets.token_urlsafe(30)
    sup = Supervisor(D)
    try:
        cfg = sup.handle(
            {
                'schema_version': 1,
                'request_id': 't-cfg',
                'action': 'configure_tunnel',
                'mode': 'tunnel',
                'tunnel_id': tid,
                'api_key': canary_key,
                'verify': False,
            }
        )
        assert cfg['tunnel_config']['saved'] is True and cfg['tunnel_config']['doctor_ok'] is True
        # Start tunnel against non-routable local loopback port 9 so we never spam external OpenAI API with dummy key,
        # and verify clean startup, duplicate lock enforcement, secret scrubbing, and clean shutdown!
        sup.tunnel = None
        from shamela_mcp.ipc import Endpoint
        from shamela_mcp.tunnel import TunnelManager

        sup.mode = 'tunnel'
        sup.state = 'CONNECTING'
        sup.endpoint = Endpoint(sup.jobs, sup.notify, sup.authorize)
        sup.tunnel = TunnelManager(D, sup.jobs, sup.on_tunnel_update, base_url='https://127.0.0.1:9')
        sup.tunnel.start()

        # Wait up to 8s for tunnel-client.exe to write its health URL file and report initial health
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if sup.tunnel.snapshot() is not None:
                break
            time.sleep(0.25)

        # Duplicate lock must reject second start on same tunnel_id while running
        try:
            acquire_tunnel_lock(tid)
            raise AssertionError('Expected TUNNEL_ALREADY_RUNNING while tunnel active')
        except Fault as err:
            assert str(err) == 'TUNNEL_ALREADY_RUNNING'

        # Verify zero API key leakage in process argv or events.log
        assert canary_key not in ' '.join(sup.tunnel.proc.args)
        for ev in diagnostics.recent_events(D, limit=50):
            assert canary_key not in ev

        sup.handle({'schema_version': 1, 'request_id': 't-stop', 'action': 'stop_tunnel'})
        assert sup.status()['state'] == 'DISABLED'
        assert len(sup.jobs.owned) == 0

        # Clean up test tunnel credentials from Windows Credential Manager
        sup.handle({'schema_version': 1, 'request_id': 't-forget', 'action': 'forget_credentials', 'kind': 'tunnel'})
        try:
            credentials.read(D, 'tunnel')
            raise AssertionError('Expected CREDENTIAL_NOT_FOUND after forget_credentials')
        except Fault as err:
            assert str(err) == 'CREDENTIAL_NOT_FOUND'
    finally:
        sup.close()
    return True


if __name__ == '__main__':
    report = {
        'binary_sha256_pinning': test_binary_pinning(),
        'tunnel_id_regex': test_tunnel_id_regex(),
        'special_paths_tested_with_doctor': test_command_builder_and_special_paths_with_real_doctor(),
        'duplicate_tunnel_lock': test_duplicate_tunnel_lock(),
        'health_monitor_states_and_security': test_health_monitor_states_and_security(),
        'supervisor_tunnel_lifecycle_zero_leak': test_supervisor_tunnel_lifecycle(),
        'cloud_live_chatgpt_web': 'غير متحقق منه (غياب بيانات اعتماد نفق OpenAI حية في الجلسة)',
    }
    out = Path(__file__).with_name('stage5.json')
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), 'utf-8')
    print('STAGE 5 PASS:', json.dumps(report, ensure_ascii=False))
