"""Preliminary Checkpoint Verification (Stages 2 & 3 Gap Closure + Live Shamela Concurrency + Crash Recovery)."""
import ast
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time
import win32con
import win32file

import importlib.util

D = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(D / 'ext_runtime' / 'src'))

from wire import CASES, Client, PAGE
from shamela_mcp import diagnostics, schemas
from shamela_mcp.ipc import BRIDGE, installation
from shamela_mcp.supervisor import STATES, Supervisor

_spec = importlib.util.spec_from_file_location(
    'ext_mcp_cred_store', D / 'app' / 'win' / '64' / '112' / 'lib' / 'shamela_ext' / 'mcp_cred_store.py'
)
ext_cred = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ext_cred)


def check_py37_syntax():
    ext_dir = D / 'app' / 'win' / '64' / '112' / 'lib' / 'shamela_ext'
    count = 0
    for p in ext_dir.rglob('*.py'):
        ast.parse(p.read_bytes(), filename=str(p), feature_version=(3, 7))
        count += 1
    return count


def test_ext_cred_store_isolation():
    tmp_home = D / 'tests' / 'mcp' / ('cred-tmp-' + secrets.token_hex(6))
    tmp_home.mkdir(parents=True, exist_ok=True)
    try:
        t_local = ext_cred.target_name_for('local', str(tmp_home))
        t_tunnel = ext_cred.target_name_for('tunnel', str(tmp_home))
        assert t_local.startswith('ShamelaMutawwara:MCP:') and 'ShamelaOriginalMCP' not in t_local
        assert t_tunnel.startswith('ShamelaMutawwara:MCP:') and 'ShamelaOriginalMCP' not in t_tunnel
        tok = ext_cred.ensure_local_bearer_token(False, str(tmp_home))
        assert len(tok) >= 40
        assert ext_cred.ensure_local_bearer_token(False, str(tmp_home)) == tok
        tid = 'tunnel_' + ('a' * 32)
        key = 'sk-test-' + secrets.token_urlsafe(24)
        ext_cred.save_tunnel_credentials(tid, key, str(tmp_home))
        assert ext_cred.get_tunnel_credentials(str(tmp_home)) == (tid, key)
        assert key not in ext_cred.redact_secrets('Authorization: Bearer ' + key)
        ext_cred.delete_tunnel_credentials(str(tmp_home))
        ext_cred._delete_entry('local', str(tmp_home))
        try:
            ext_cred.get_tunnel_credentials(str(tmp_home))
            raise AssertionError('Expected CREDENTIAL_NOT_FOUND')
        except ext_cred.CredentialStoreError as err:
            assert err.code == 'CREDENTIAL_NOT_FOUND'
    finally:
        try:
            tmp_home.rmdir()
        except OSError:
            pass


def test_diagnostics_17_and_23():
    assert len(STATES) == 17
    assert len(diagnostics.CANONICAL_23_CODES) == 23
    for code in diagnostics.CANONICAL_23_CODES:
        info = diagnostics.describe_error(code)
        assert info and info['message_ar'] and info['action_ar']
    quick = diagnostics.run_diagnostics(D, level='quick', mode='desktop')
    assert len(quick['stages']) == 17 and quick['ok'], quick
    full = diagnostics.run_diagnostics(D, level='full', mode='desktop')
    assert len(full['stages']) == 17 and full['ok'], full
    assert full['stages'][16]['status'] == 'pending'  # Stage 17 honest: unverified until external ChatGPT call
    return {'quick_ms': quick['elapsed_ms'], 'full_ms': full['elapsed_ms']}


def test_crash_recovery_and_concurrent_live_reads():
    writes = []

    def monitor():
        h = win32file.CreateFile(
            str(D / 'database'), 1, 7, None, 3, win32con.FILE_FLAG_BACKUP_SEMANTICS, None
        )
        while True:
            for ev in win32file.ReadDirectoryChangesW(h, 65536, True, 1 | 2 | 8 | 16, None, None):
                # Ignore shamela.exe's own background updates.lock / data.db if any; verify zero MCP book/store/ext writes
                rel = ev[1].replace('\\', '/')
                if not rel.startswith(('update/', 'jvm/')) and rel != 'user/data.db':
                    writes.append(rel)

    threading.Thread(target=monitor, daemon=True).start()

    s = Supervisor(D)
    try:
        def act(a, **kw):
            return s.handle(dict(action=a, request_id='chk', schema_version=1, **kw))

        diag = act('diagnose', level='quick')['diagnostics']
        assert diag['ok']
        act('connect', mode='desktop', auto_prepare_plugin=False)
        act('prepare_connection_test')
        # 1. Connect via native C++ bridge, verify tools & health_check while shamela.exe runs concurrently
        c1 = Client(cmd=[str(BRIDGE), '--instance', installation(D)])
        tools = c1.hello()
        assert len(tools) == len(schemas.TOOLS)
        h1 = c1.call('health_check', {})['result']
        assert not h1['isError'] and h1['structuredContent']['test_code']
        assert s.status()['state'] == 'VERIFIED' and s.status()['client_verified'] is True

        # Also read book page & search concurrently while shamela.exe holds WAL handles
        p1 = c1.call('get_page', PAGE)['result']
        assert not p1['isError'] and p1['structuredContent']['data']['citation']['pdf_page'] == 49
        s1 = c1.call('search_exact', {'phrase': 'الصلاة', 'book_ids': [103249], 'limit': 5})['result']
        assert not s1['isError'] and len(s1['structuredContent']['data']['results']) == 5

        # 2. Simulate abrupt crash of child MCP server process!
        child_proc = s.generation
        assert child_proc is not None and child_proc.poll() is None
        child_pid = child_proc.pid
        child_proc.kill()
        child_proc.wait(5)
        # Bridge must terminate cleanly after pipe drop (no orphan bridge!)
        c1.proc.wait(5)
        try:
            c1.proc.stdin.close()
        except OSError:
            pass
        time.sleep(0.25)

        st_after_crash = s.status()
        assert st_after_crash['client_verified'] is False, st_after_crash
        assert st_after_crash['recoveries'] == 1, st_after_crash
        assert st_after_crash['error_code'] == 'MCP_INITIALIZATION_REQUIRED', st_after_crash
        assert st_after_crash['state'] == 'WAITING_FOR_CLIENT', st_after_crash

        # 3. Immediate fresh client connection recovers seamlessly with a brand-new server child!
        with Client(cmd=[str(BRIDGE), '--instance', installation(D)]) as c2:
            tools2 = c2.hello()
            assert len(tools2) == len(schemas.TOOLS)
            assert s.generation is not None and s.generation.pid != child_pid
            p2 = c2.call('get_page', PAGE)['result']
            assert not p2['isError'] and p2['structuredContent']['data']['citation']['printed_page'] == 1
        second_child = s.generation
        act('disconnect')
        if second_child is not None:
            assert second_child.wait(5) is not None
        assert len(s.jobs.owned) == 0
    finally:
        s.close()

    assert not writes, f'Unexpected database writes: {writes}'
    return {'recoveries_verified': 1, 'database_write_events': writes}


if __name__ == '__main__':
    py37_files = check_py37_syntax()
    test_ext_cred_store_isolation()
    diag_stats = test_diagnostics_17_and_23()
    rec_stats = test_crash_recovery_and_concurrent_live_reads()
    summary = {
        'py37_checked_files': py37_files,
        'cred_store_isolated': True,
        'diagnostics': diag_stats,
        'crash_recovery_and_live_wal': rec_stats,
    }
    out_file = Path(__file__).with_name('prelim_checkpoint.json')
    out_file.write_text(json.dumps(summary, indent=2, ensure_ascii=False), 'utf-8')
    print('PRELIM CHECKPOINT PASS:', json.dumps(summary, ensure_ascii=False))
