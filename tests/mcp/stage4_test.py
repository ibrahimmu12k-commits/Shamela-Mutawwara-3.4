"""Stage 4 Verification: Isolated Marketplace Merge/Removal + Real OpenAI.Codex Engine E2E Plugin Roundtrip."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

D = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(D / 'ext_runtime' / 'src'))

from wire import Client
from shamela_mcp import schemas
from shamela_mcp.desktop_plugin import (
    PLUGIN_NAME,
    is_desktop_plugin_installed,
    prepare_desktop_plugin,
    remove_desktop_plugin,
    verify_desktop_plugin,
)
from shamela_mcp.security import Fault
from shamela_mcp.supervisor import Supervisor


def find_codex_cli():
    import subprocess
    r = subprocess.run(
        ['powershell', '-NoProfile', '-Command', '(Get-AppxPackage OpenAI.Codex | Select-Object -Last 1).InstallLocation'],
        capture_output=True,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    loc = (r.stdout or '').strip()
    if loc:
        candidate = Path(loc) / 'app' / 'resources' / 'codex.exe'
        if candidate.is_file():
            return candidate
    return None


def test_selective_marketplace_merge_and_removal():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        mkt_dir = root / '.agents' / 'plugins'
        mkt_dir.mkdir(parents=True)
        mkt_file = mkt_dir / 'marketplace.json'

        # 1. Malformed JSON must be rejected without overwriting
        mkt_file.write_text('{bad json', 'utf-8')
        try:
            prepare_desktop_plugin(D, user_root=root)
            raise AssertionError('Expected PLUGIN_MARKETPLACE_INVALID')
        except Fault as err:
            assert str(err) == 'PLUGIN_MARKETPLACE_INVALID'
        assert mkt_file.read_text('utf-8') == '{bad json'

        # 2. Existing user marketplace with custom name & 2 user plugins
        original_mkt = {
            'name': 'ibrahim-custom-store',
            'interface': {'displayName': 'متجر المستخدم الخاص'},
            'custom_flag': True,
            'plugins': [
                {
                    'name': 'user-plugin-one',
                    'source': {'source': 'local', 'path': './.codex/plugins/user-plugin-one'},
                    'category': 'Developer',
                },
                {
                    'name': 'user-plugin-two',
                    'source': {'source': 'local', 'path': './.codex/plugins/user-plugin-two'},
                    'category': 'Research',
                },
            ],
        }
        mkt_file.write_text(json.dumps(original_mkt, ensure_ascii=False, indent=2), 'utf-8')

        info = prepare_desktop_plugin(D, user_root=root)
        assert info['verified'] is True
        assert info['marketplace_name'] == 'ibrahim-custom-store'
        assert info['other_plugins_count'] == 2
        # Idempotent second call
        info2 = prepare_desktop_plugin(D, user_root=root)
        assert info2['other_plugins_count'] == 2

        merged = json.loads(mkt_file.read_text('utf-8'))
        assert merged['name'] == 'ibrahim-custom-store'
        assert merged['custom_flag'] is True
        assert [p['name'] for p in merged['plugins']] == [
            'user-plugin-one',
            'user-plugin-two',
            'shamela-library',
        ]
        assert (mkt_dir / 'marketplace.json.shamela-backup').is_file()

        # 3. Conflict check if foreign shamela-library exists
        conflict_mkt = dict(merged)
        conflict_mkt['plugins'] = [
            {'name': 'shamela-library', 'source': {'source': 'local', 'path': './other/path'}}
        ]
        mkt_file.write_text(json.dumps(conflict_mkt), 'utf-8')
        try:
            prepare_desktop_plugin(D, user_root=root)
            raise AssertionError('Expected PLUGIN_NAME_CONFLICT')
        except Fault as err:
            assert str(err) == 'PLUGIN_NAME_CONFLICT'

        # Restore merged and test selective removal preserving user plugins & any post-install user plugin!
        merged['plugins'].append(
            {
                'name': 'user-plugin-added-later',
                'source': {'source': 'local', 'path': './.codex/plugins/user-plugin-added-later'},
                'category': 'Notes',
            }
        )
        mkt_file.write_text(json.dumps(merged, ensure_ascii=False, indent=2), 'utf-8')

        rem = remove_desktop_plugin(D, user_root=root)
        assert rem['removed'] is True and rem['removed_from_marketplace'] is True
        after_rem = json.loads(mkt_file.read_text('utf-8'))
        assert after_rem['name'] == 'ibrahim-custom-store'
        assert [p['name'] for p in after_rem['plugins']] == [
            'user-plugin-one',
            'user-plugin-two',
            'user-plugin-added-later',
        ]
        assert not (root / '.codex' / 'plugins' / PLUGIN_NAME).exists()
        assert not is_desktop_plugin_installed(D, user_root=root)
    return True


def test_codex_engine_e2e_plugin_roundtrip(codex_cli):
    """Run OpenAI.Codex app-server against the materialized shamela-library plugin while Supervisor listens."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        sandbox_user = Path(td)
        prep = prepare_desktop_plugin(D, user_root=sandbox_user)
        assert prep['verified'] is True

        codex_home = sandbox_user / '.codex'
        mkt_path = sandbox_user / '.agents' / 'plugins' / 'marketplace.json'

        env = os.environ.copy()
        env['CODEX_HOME'] = str(codex_home)
        env['USERPROFILE'] = str(sandbox_user)

        sup = Supervisor(D)
        try:
            sup.handle({'schema_version': 1, 'request_id': 's4-con', 'action': 'connect', 'mode': 'desktop', 'auto_prepare_plugin': False})
            sup.handle({'schema_version': 1, 'request_id': 's4-tst', 'action': 'prepare_connection_test'})

            # Session 1: Discover in local marketplace and run real plugin/install RPC
            with Client(sandbox_user, [str(codex_cli), 'app-server', '--stdio'], env=env) as c0:
                def ask0(method, **params):
                    resp = c0.request(method, params)
                    if 'error' in resp:
                        raise RuntimeError(f'{method} failed: {resp["error"]}')
                    return resp['result']

                ask0('initialize', clientInfo={'name': 'shamela_stage4_install', 'version': '3.4.0'}, capabilities={'experimentalApi': True})
                c0.request('initialized', notify=True)
                ask0('plugin/install', marketplacePath=str(mkt_path), pluginName='shamela-library')

            # Session 2: Verify persistence across engine restart + full MCP tool execution
            with Client(sandbox_user, [str(codex_cli), 'app-server', '--stdio'], env=env) as c:
                def ask(method, **params):
                    resp = c.request(method, params)
                    if 'error' in resp:
                        raise RuntimeError(f'{method} failed: {resp["error"]}')
                    return resp['result']

                ask('initialize', clientInfo={'name': 'shamela_stage4_verify', 'version': '3.4.0'}, capabilities={'experimentalApi': True})
                c.request('initialized', notify=True)

                # Verify plugin metadata parsed and marked installed by OpenAI.Codex
                plist = ask('plugin/list', cwds=[str(sandbox_user)])
                all_plugins = [
                    p
                    for m in plist.get('marketplaces', [])
                    for p in m.get('plugins', [])
                ]
                shamela_entry = next((p for p in all_plugins if p.get('name') == 'shamela-library'), None)
                assert shamela_entry is not None and shamela_entry.get('installed') is True, f'shamela-library not installed: {shamela_entry}'
                assert shamela_entry['interface']['displayName'] == 'المكتبة الشاملة'

                # Start ephemeral read-only thread to spin up plugin MCP server via shamela-mcp-bridge.exe
                th_id = ask(
                    'thread/start',
                    cwd=str(sandbox_user),
                    ephemeral=True,
                    approvalPolicy='never',
                    sandbox='read-only',
                )['thread']['id']

                statuses = ask('mcpServerStatus/list', threadId=th_id)['data']
                srv = next(
                    (s for s in statuses if 'health_check' in (s.get('tools') or {})),
                    None,
                )
                assert srv is not None, f'Shamela MCP server not active in Codex thread: {statuses}'
                srv_name = srv['name']
                env_id = srv.get('environmentId')
                discovered_tools = list((srv.get('tools') or {}).keys())
                assert len(discovered_tools) == len(schemas.TOOLS), discovered_tools

                def call_mcp(tool_name, arguments):
                    kw = dict(threadId=th_id, server=srv_name, tool=tool_name, arguments=arguments)
                    if env_id is not None:
                        kw['environmentId'] = env_id
                    return ask('mcpServer/tool/call', **kw)

                # 1. health_check -> completes connection test & sets Supervisor state == VERIFIED
                hc = call_mcp('health_check', {})
                hc_sc = hc.get('structuredContent') or json.loads(hc['content'][0]['text'])
                assert hc_sc['status'] == 'ready' and hc_sc.get('test_code'), hc_sc
                assert sup.status()['state'] == 'VERIFIED' and sup.status()['client_verified'] is True

                # 2. search_exact -> real Arabic heritage search
                sr = call_mcp('search_exact', {'phrase': 'الصلاة', 'book_ids': [103249], 'limit': 3})
                sr_sc = (sr.get('structuredContent') or json.loads(sr['content'][0]['text']))['data']
                assert len(sr_sc['results']) >= 1, sr_sc

                # 3. get_page -> retrieve page 49 of book 103249
                pg = call_mcp('get_page', {'book_id': 103249, 'page_id': 49})
                pg_sc = (pg.get('structuredContent') or json.loads(pg['content'][0]['text']))['data']
                assert pg_sc['body'] and pg_sc['citation']['pdf_page'] == 49 and pg_sc['citation']['printed_page'] == 1

                # 4. get_citation -> verified local citation without fabricated shamela.ws URL
                ct = call_mcp('get_citation', {'book_id': 103249, 'page_id': 49})
                ct_sc = (ct.get('structuredContent') or json.loads(ct['content'][0]['text']))['data']
                assert ct_sc['citation_status'] == 'local_verified'
                assert 'shamela.ws' not in json.dumps(ct_sc)

            sup.handle({'schema_version': 1, 'request_id': 's4-dis', 'action': 'disconnect'})
            assert len(sup.jobs.owned) == 0
            return {
                'codex_cli': str(codex_cli),
                'codex_server_name': srv_name,
                'tools_count': len(discovered_tools),
                'supervisor_verified': True,
                'search_hits_returned': len(sr_sc['results']),
                'citation_pdf_page': ct_sc['pdf_page'],
                'gui_full_restart_verified': False,
                'gui_full_restart_note': 'غير متحقق منه (نافذة تطبيق ChatGPT الرسومية للمستخدم مفتوحة؛ يُمنع إغلاقها قسراً وفق الضوابط الهندسية)',
            }
        finally:
            sup.close()


def test_supervisor_plugin_actions_on_real_profile():
    """Verify Supervisor prepare_desktop_plugin and remove_desktop_plugin cleanly without leaving unwanted changes if none existed, OR leaving plugin prepared if desired.
    Wait: let's test prepare + verify + remove + re-prepare so the user's 3.4 installation has the desktop plugin ready!
    """
    sup = Supervisor(D)
    try:
        r1 = sup.handle({'schema_version': 1, 'request_id': 'p1', 'action': 'prepare_desktop_plugin'})
        assert r1['plugin']['verified'] is True
        assert is_desktop_plugin_installed(D) is True
        r2 = sup.handle({'schema_version': 1, 'request_id': 'p2', 'action': 'remove_desktop_plugin'})
        assert r2['plugin']['removed'] is True
        assert is_desktop_plugin_installed(D) is False
        # Re-prepare so the 3.4 installation leaves the desktop plugin ready for the user!
        r3 = sup.handle({'schema_version': 1, 'request_id': 'p3', 'action': 'prepare_desktop_plugin'})
        assert r3['plugin']['verified'] is True
        return r3['plugin']
    finally:
        sup.close()


if __name__ == '__main__':
    merge_ok = test_selective_marketplace_merge_and_removal()
    cli = find_codex_cli()
    assert cli is not None, 'OpenAI.Codex CLI not found'
    e2e = test_codex_engine_e2e_plugin_roundtrip(cli)
    real_prof = test_supervisor_plugin_actions_on_real_profile()
    report = {
        'selective_merge_and_removal': merge_ok,
        'codex_e2e': e2e,
        'user_profile_plugin_prepared': real_prof,
    }
    out = Path(__file__).with_name('stage4.json')
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), 'utf-8')
    print('STAGE 4 PASS:', json.dumps(report, ensure_ascii=False))
