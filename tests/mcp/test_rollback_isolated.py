"""Stage 8 Isolated Rollback Verification (Section 21).

Creates an isolated clone of all modified/added MCP files, backups, and core protected markers
plus a mock USERPROFILE containing pre-existing and post-install user plugins, executes
Rollback-MCP-3.4.ps1 against the clone ONLY, and verifies 100% restoration and selective cleanup.
"""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

D = Path(__file__).resolve().parents[2]


def sha256(p):
    with p.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def build_and_save_manifest():
    backup = json.loads((D / 'mcp-baseline' / 'backup.json').read_text('utf-8'))
    import sys

    sys.path.insert(0, str(D / 'ext_runtime' / 'src'))
    from shamela_mcp.config import installation

    inst_id = installation(D)
    added_files = [
        'app/win/64/112/lib/shamela_ext/mcp_controller.py',
        'app/win/64/112/lib/shamela_ext/mcp_status_model.py',
        'ext_runtime/bin/licenses/tunnel-client/LICENSE',
        'ext_runtime/bin/licenses/tunnel-client/NOTICE',
        'ext_runtime/bin/shamela-mcp-bridge.exe',
        'ext_runtime/src/shamela_mcp/__init__.py',
        'ext_runtime/src/shamela_mcp/access_policy.py',
        'ext_runtime/src/shamela_mcp/citations.py',
        'ext_runtime/src/shamela_mcp/config.py',
        'ext_runtime/src/shamela_mcp/credentials.py',
        'ext_runtime/src/shamela_mcp/desktop_plugin.py',
        'ext_runtime/src/shamela_mcp/diagnostics.py',
        'ext_runtime/src/shamela_mcp/engine.py',
        'ext_runtime/src/shamela_mcp/health.py',
        'ext_runtime/src/shamela_mcp/http_transport.py',
        'ext_runtime/src/shamela_mcp/ipc.py',
        'ext_runtime/src/shamela_mcp/metadata.py',
        'ext_runtime/src/shamela_mcp/pagination.py',
        'ext_runtime/src/shamela_mcp/process_manager.py',
        'ext_runtime/src/shamela_mcp/readiness.py',
        'ext_runtime/src/shamela_mcp/schemas.py',
        'ext_runtime/src/shamela_mcp/search.py',
        'ext_runtime/src/shamela_mcp/security.py',
        'ext_runtime/src/shamela_mcp/semantic_adapter.py',
        'ext_runtime/src/shamela_mcp/supervisor.py',
        'ext_runtime/src/shamela_mcp/tools.py',
        'ext_runtime/src/shamela_mcp/tunnel.py',
        'integrations/chatgpt/assets/icon.png',
        'integrations/chatgpt/bridge-src/bridge.cpp',
        'integrations/chatgpt/bridge-src/bridge.sha256',
        'integrations/chatgpt/mcp.json',
        'integrations/chatgpt/plugin.json',
        'docs/MCP_ARCHITECTURE_3_4_AR.md',
        'docs/MCP_SECURITY_3_4_AR.md',
        'docs/MCP_ACCEPTANCE_3_4_AR.md',
    ]
    manifest = {
        'schema_version': 1,
        'project': 'المكتبة الشاملة المطورة 3.4',
        'plugin_name': 'shamela-library',
        'plugin_version': '3.4.0',
        'installation_id': inst_id,
        'marketplace_relative_path': '.agents/plugins/marketplace.json',
        'plugin_relative_path': '.codex/plugins/shamela-library',
        'credential_targets': [
            f'ShamelaMutawwara:MCP:{inst_id}:local',
            f'ShamelaMutawwara:MCP:{inst_id}:tunnel',
        ],
        'legacy_preserved_targets': [
            'ShamelaOriginalMCP:local:bearer_token',
            'ShamelaOriginalMCP:openai:tunnel_id',
            'ShamelaOriginalMCP:openai:control_plane_api_key',
        ],
        'modified_original_files': backup,
        'added_files': added_files,
    }
    manifest_path = D / 'mcp-baseline' / 'mcp-install-manifest-3.4.json'
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), 'utf-8')
    return manifest


def test_rollback_on_isolated_clone():
    import tempfile

    manifest = build_and_save_manifest()
    backup = manifest['modified_original_files']
    prot_full = json.loads((D / 'mcp-baseline' / 'protected-before.json').read_text('utf-8'))

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        clone = base / 'Shamela-Clone-3.4'
        user_root = base / 'User-Profile'
        clone.mkdir(parents=True)
        user_root.mkdir(parents=True)

        # Copy Rollback script, baseline backups, and core protected markers
        shutil.copy2(D / 'Rollback-MCP-3.4.ps1', clone / 'Rollback-MCP-3.4.ps1')
        shutil.copytree(D / 'mcp-baseline' / 'original', clone / 'mcp-baseline' / 'original')
        shutil.copy2(D / 'mcp-baseline' / 'backup.json', clone / 'mcp-baseline' / 'backup.json')

        # Override manifest installation_id in clone so rollback never touches real 3.4 credentials!
        clone_manifest = dict(manifest, installation_id='f' * 32)
        (clone / 'mcp-baseline' / 'mcp-install-manifest-3.4.json').write_text(
            json.dumps(clone_manifest, ensure_ascii=False, indent=2), 'utf-8'
        )

        # Copy core protected files to verify step 9 & 10 integrity check
        subset_prot = {}
        for rel in ('shamela.exe', 'app/win/64/112/lib/library.zip', 'database/master.db'):
            dst = clone / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(D / rel, dst)
            subset_prot[rel] = prot_full[rel]
        (clone / 'mcp-baseline' / 'protected-before.json').write_text(json.dumps(subset_prot, indent=2), 'utf-8')

        # Copy current 3.4 modified files & added files into clone
        for rel in backup:
            src = D / rel
            dst = clone / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        for rel in manifest['added_files']:
            src = D / rel
            dst = clone / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.is_file():
                shutil.copy2(src, dst)
            else:
                dst.write_text('# doc placeholder for rollback test\n', 'utf-8')

        # Prepare desktop plugin inside isolated user_root with pre-existing & post-install user plugins
        import sys

        sys.path.insert(0, str(D / 'ext_runtime' / 'src'))
        from shamela_mcp.desktop_plugin import prepare_desktop_plugin

        mkt_dir = user_root / '.agents' / 'plugins'
        mkt_dir.mkdir(parents=True)
        (mkt_dir / 'marketplace.json').write_text(
            json.dumps(
                {
                    'name': 'researcher-personal-market',
                    'plugins': [
                        {'name': 'pre-existing-plugin', 'source': {'source': 'local', 'path': './.codex/plugins/pre'}},
                    ],
                }
            ),
            'utf-8',
        )
        prepare_desktop_plugin(D, user_root=user_root)
        # Simulate user adding another plugin AFTER Shamela was installed
        mkt_now = json.loads((mkt_dir / 'marketplace.json').read_text('utf-8'))
        mkt_now['plugins'].append(
            {'name': 'added-after-shamela', 'source': {'source': 'local', 'path': './.codex/plugins/post'}}
        )
        (mkt_dir / 'marketplace.json').write_text(json.dumps(mkt_now), 'utf-8')

        # Execute Rollback-MCP-3.4.ps1 against the isolated clone!
        res = subprocess.run(
            [
                'powershell',
                '-NoProfile',
                '-ExecutionPolicy',
                'Bypass',
                '-File',
                str(clone / 'Rollback-MCP-3.4.ps1'),
                '-ShamelaHome',
                str(clone),
                '-UserProfileRoot',
                str(user_root),
                '-RemoveCredentials',
                '-SkipLaunchVerify',
            ],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        assert res.returncode == 0, f'Rollback failed: {res.stdout}\n{res.stderr}'

        # Verify all 11 original files match backup.json SHA-256 100%
        for rel, expected_sha in backup.items():
            actual_sha = sha256(clone / rel)
            assert actual_sha == expected_sha, f'Hash mismatch on {rel}: {actual_sha} != {expected_sha}'

        # Verify all newly added MCP files were removed from clone
        for rel in manifest['added_files']:
            assert not (clone / rel).exists(), f'Added file still exists after rollback: {rel}'

        # Verify database/master.db and library.zip untouched
        for rel, expected_sha in subset_prot.items():
            assert sha256(clone / rel) == expected_sha

        # Verify selective marketplace removal preserved BOTH pre-existing AND post-install user plugins!
        mkt_after = json.loads((mkt_dir / 'marketplace.json').read_text('utf-8'))
        assert mkt_after['name'] == 'researcher-personal-market'
        assert [p['name'] for p in mkt_after['plugins']] == ['pre-existing-plugin', 'added-after-shamela']
        assert not (user_root / '.codex' / 'plugins' / 'shamela-library').exists()

    return {
        'restored_original_files_verified': len(backup),
        'removed_added_files_verified': len(manifest['added_files']),
        'selective_marketplace_preserved_user_plugins': True,
        'protected_core_and_db_untouched': True,
    }


if __name__ == '__main__':
    out_res = test_rollback_on_isolated_clone()
    (Path(__file__).with_name('rollback_test.json')).write_text(
        json.dumps(out_res, indent=2, ensure_ascii=False), 'utf-8'
    )
    print('ROLLBACK TEST PASS:', json.dumps(out_res, ensure_ascii=False))
