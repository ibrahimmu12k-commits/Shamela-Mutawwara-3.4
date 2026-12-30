"""ChatGPT Desktop local plugin packager, selective marketplace merger, and clean uninstaller."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import time

from .config import ROOT, atomic, folder, installation
from .ipc import expected as expected_bridge_sha256
from .security import Fault, check

PLUGIN_NAME = 'shamela-library'
PLUGIN_VERSION = '3.4.0'
PLUGIN_REL_PATH = './.codex/plugins/shamela-library'
OWNED_REL_FILES = (
    'plugin.json',
    'mcp.json',
    'bin/shamela-mcp-bridge.exe',
    'assets/icon.png',
    '.shamela-owner.json',
)
FORBIDDEN_SUFFIXES = {'.db', '.sqlite', '.pdf', '.jar', '.gguf', '.onnx', '.wal', '.shm'}


def _sha256(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def _resolve_user_root(user_root=None):
    base = Path(user_root) if user_root is not None else Path(os.environ.get('USERPROFILE') or str(Path.home()))
    resolved = base.resolve()
    check(resolved.is_dir() and not base.is_symlink(), 'RUNTIME_MISSING')
    return resolved


def _paths(user_root=None):
    uroot = _resolve_user_root(user_root)
    plugin_dir = uroot / '.codex' / 'plugins' / PLUGIN_NAME
    marketplace_file = uroot / '.agents' / 'plugins' / 'marketplace.json'
    return uroot, plugin_dir, marketplace_file


def _state_file(home=ROOT):
    return folder(home) / 'desktop-plugin-state.json'


def _marketplace_entry():
    return {
        'name': PLUGIN_NAME,
        'source': {
            'source': 'local',
            'path': PLUGIN_REL_PATH,
        },
        'policy': {
            'installation': 'AVAILABLE',
            'authentication': 'ON_INSTALL',
        },
        'category': 'Productivity',
    }


def _load_and_validate_marketplace(marketplace_file):
    try:
        data = json.loads(marketplace_file.read_text('utf-8'))
    except Exception:
        raise Fault('PLUGIN_MARKETPLACE_INVALID') from None
    check(
        isinstance(data, dict)
        and isinstance(data.get('name'), str)
        and bool(data['name'].strip())
        and isinstance(data.get('plugins'), list),
        'PLUGIN_MARKETPLACE_INVALID',
    )
    return data


def is_desktop_plugin_installed(home=ROOT, user_root=None):
    try:
        info = verify_desktop_plugin(home, user_root)
        return bool(info.get('verified'))
    except Exception:
        return False


def verify_desktop_plugin(home=ROOT, user_root=None):
    home = Path(home).resolve()
    inst_id = installation(home)
    _uroot, plugin_dir, marketplace_file = _paths(user_root)
    check(plugin_dir.is_dir(), 'PLUGIN_NOT_INSTALLED')

    owner_file = plugin_dir / '.shamela-owner.json'
    check(owner_file.is_file(), 'PLUGIN_NOT_INSTALLED')
    owner = json.loads(owner_file.read_text('utf-8'))
    check(owner.get('owner') == 'ShamelaMutawwara', 'POLICY_DENIED')

    p_json = json.loads((plugin_dir / 'plugin.json').read_text('utf-8'))
    check(p_json.get('name') == PLUGIN_NAME and p_json.get('version') == PLUGIN_VERSION, 'PLUGIN_NOT_INSTALLED')

    m_json = json.loads((plugin_dir / 'mcp.json').read_text('utf-8'))
    srv = (m_json.get('mcpServers') or {}).get('shamela') or {}
    check(
        srv.get('type') == 'stdio'
        and srv.get('command') == './bin/shamela-mcp-bridge.exe'
        and srv.get('args') == ['--instance', inst_id]
        and srv.get('cwd') == '${PLUGIN_ROOT}',
        'PLUGIN_NOT_INSTALLED',
    )

    bridge_dst = plugin_dir / 'bin' / 'shamela-mcp-bridge.exe'
    check(bridge_dst.is_file(), 'PLUGIN_NOT_INSTALLED')
    bridge_expected = (home / 'integrations' / 'chatgpt' / 'bridge-src' / 'bridge.sha256').read_text('ascii').strip()
    check(_sha256(bridge_dst) == bridge_expected, 'BRIDGE_BINARY_INVALID')

    icon_dst = plugin_dir / 'assets' / 'icon.png'
    check(icon_dst.is_file() and icon_dst.read_bytes()[:8] == b'\x89PNG\r\n\x1a\n', 'PLUGIN_NOT_INSTALLED')

    # Strictly ensure zero books, databases, JARs, or secrets exist inside the plugin package
    for item in plugin_dir.rglob('*'):
        if item.is_file():
            check(item.suffix.lower() not in FORBIDDEN_SUFFIXES, 'POLICY_DENIED')

    check(marketplace_file.is_file(), 'PLUGIN_NOT_INSTALLED')
    mkt = _load_and_validate_marketplace(marketplace_file)
    matches = [
        e
        for e in mkt['plugins']
        if isinstance(e, dict)
        and e.get('name') == PLUGIN_NAME
        and isinstance(e.get('source'), dict)
        and e['source'].get('path') == PLUGIN_REL_PATH
    ]
    check(len(matches) == 1, 'PLUGIN_NOT_INSTALLED')
    return {
        'verified': True,
        'plugin_name': PLUGIN_NAME,
        'plugin_version': PLUGIN_VERSION,
        'marketplace_name': mkt['name'],
        'other_plugins_count': len(mkt['plugins']) - 1,
    }


def prepare_desktop_plugin(home=ROOT, user_root=None):
    """Materialize shamela-library into .codex/plugins and selectively merge into .agents/plugins/marketplace.json."""
    home = Path(home).resolve()
    inst_id = installation(home)
    _uroot, plugin_dir, marketplace_file = _paths(user_root)

    tpl_dir = home / 'integrations' / 'chatgpt'
    tpl_plugin = tpl_dir / 'plugin.json'
    tpl_mcp = tpl_dir / 'mcp.json'
    tpl_icon = tpl_dir / 'assets' / 'icon.png'
    bridge_src = home / 'ext_runtime' / 'bin' / 'shamela-mcp-bridge.exe'
    bridge_sha_file = tpl_dir / 'bridge-src' / 'bridge.sha256'

    check(
        tpl_plugin.is_file() and tpl_mcp.is_file() and tpl_icon.is_file() and bridge_src.is_file() and bridge_sha_file.is_file(),
        'RUNTIME_MISSING',
    )
    bridge_expected = bridge_sha_file.read_text('ascii').strip()
    check(_sha256(bridge_src) == bridge_expected, 'BRIDGE_BINARY_INVALID')

    # Check target plugin directory ownership if it already exists
    owner_file = plugin_dir / '.shamela-owner.json'
    if plugin_dir.exists():
        check(not plugin_dir.is_symlink() and not plugin_dir.is_junction(), 'POLICY_DENIED')
        if any(plugin_dir.iterdir()):
            check(owner_file.is_file(), 'PLUGIN_NAME_CONFLICT')
            existing_owner = json.loads(owner_file.read_text('utf-8'))
            check(existing_owner.get('owner') == 'ShamelaMutawwara', 'PLUGIN_NAME_CONFLICT')

    # Validate existing marketplace BEFORE modifying any file on disk
    created_marketplace = not marketplace_file.exists()
    backup_path = None
    if not created_marketplace:
        check(not marketplace_file.is_symlink(), 'POLICY_DENIED')
        mkt_data = _load_and_validate_marketplace(marketplace_file)
        for entry in mkt_data['plugins']:
            if isinstance(entry, dict) and entry.get('name') == PLUGIN_NAME:
                src_info = entry.get('source') or {}
                check(
                    isinstance(src_info, dict)
                    and src_info.get('source') == 'local'
                    and src_info.get('path') == PLUGIN_REL_PATH,
                    'PLUGIN_NAME_CONFLICT',
                )
        backup_path = marketplace_file.with_name('marketplace.json.shamela-backup')
        shutil.copy2(marketplace_file, backup_path)
    else:
        mkt_data = {
            'name': 'local-personal-plugins',
            'interface': {
                'displayName': 'الإضافات المحلية',
            },
            'plugins': [],
        }

    # Build plugin package files
    (plugin_dir / 'bin').mkdir(parents=True, exist_ok=True)
    (plugin_dir / 'assets').mkdir(parents=True, exist_ok=True)

    plugin_manifest = json.loads(tpl_plugin.read_text('utf-8'))
    atomic(plugin_dir / 'plugin.json', plugin_manifest)

    mcp_text = tpl_mcp.read_text('utf-8').replace('<INSTALLATION_ID>', inst_id)
    atomic(plugin_dir / 'mcp.json', json.loads(mcp_text))

    bridge_dst = plugin_dir / 'bin' / 'shamela-mcp-bridge.exe'
    shutil.copy2(bridge_src, bridge_dst)
    check(_sha256(bridge_dst) == bridge_expected, 'BRIDGE_BINARY_INVALID')

    icon_dst = plugin_dir / 'assets' / 'icon.png'
    shutil.copy2(tpl_icon, icon_dst)

    owned_hashes = {
        rel: _sha256(plugin_dir / rel)
        for rel in ('plugin.json', 'mcp.json', 'bin/shamela-mcp-bridge.exe', 'assets/icon.png')
    }
    owner_payload = {
        'owner': 'ShamelaMutawwara',
        'version': PLUGIN_VERSION,
        'installation_id': inst_id,
        'prepared_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'files': owned_hashes,
    }
    atomic(owner_file, owner_payload)

    # Selectively merge shamela-library entry into marketplace.json
    new_entry = _marketplace_entry()
    updated_list = []
    replaced = False
    for entry in mkt_data['plugins']:
        if isinstance(entry, dict) and entry.get('name') == PLUGIN_NAME:
            if not replaced:
                updated_list.append(new_entry)
                replaced = True
        else:
            updated_list.append(entry)
    if not replaced:
        updated_list.append(new_entry)
    mkt_data['plugins'] = updated_list
    atomic(marketplace_file, mkt_data)

    # Persist rollback metadata in user appdata folder (only for real USERPROFILE installs)
    if user_root is None:
        prev_state = {}
        sf = _state_file(home)
        if sf.is_file():
            try:
                prev_state = json.loads(sf.read_text('utf-8'))
            except Exception:
                prev_state = {}
        atomic(
            sf,
            {
                'plugin_name': PLUGIN_NAME,
                'plugin_version': PLUGIN_VERSION,
                'installation_id': inst_id,
                'created_marketplace': prev_state.get('created_marketplace', created_marketplace),
                'has_backup': backup_path is not None,
                'prepared_at': owner_payload['prepared_at'],
            },
        )

    return verify_desktop_plugin(home, user_root)


def remove_desktop_plugin(home=ROOT, user_root=None):
    """Selectively remove ONLY the Shamela entry from marketplace.json and ONLY owned files from shamela-library."""
    home = Path(home).resolve()
    _uroot, plugin_dir, marketplace_file = _paths(user_root)
    sf = _state_file(home)
    saved_state = {}
    if user_root is None and sf.is_file():
        try:
            saved_state = json.loads(sf.read_text('utf-8'))
        except Exception:
            saved_state = {}

    removed_from_marketplace = False
    if marketplace_file.is_file():
        check(not marketplace_file.is_symlink(), 'POLICY_DENIED')
        mkt_data = _load_and_validate_marketplace(marketplace_file)
        before_len = len(mkt_data['plugins'])
        mkt_data['plugins'] = [
            e
            for e in mkt_data['plugins']
            if not (
                isinstance(e, dict)
                and e.get('name') == PLUGIN_NAME
                and isinstance(e.get('source'), dict)
                and e['source'].get('path') == PLUGIN_REL_PATH
            )
        ]
        removed_from_marketplace = len(mkt_data['plugins']) < before_len
        created_by_us = bool(saved_state.get('created_marketplace'))
        if (
            not mkt_data['plugins']
            and created_by_us
            and mkt_data.get('name') == 'local-personal-plugins'
        ):
            marketplace_file.unlink(missing_ok=True)
        else:
            atomic(marketplace_file, mkt_data)
        backup_file = marketplace_file.with_name('marketplace.json.shamela-backup')
        if backup_file.is_file() and user_root is None:
            backup_file.unlink(missing_ok=True)

    removed_files = []
    if plugin_dir.exists():
        check(not plugin_dir.is_symlink() and not plugin_dir.is_junction(), 'POLICY_DENIED')
        owner_file = plugin_dir / '.shamela-owner.json'
        check(owner_file.is_file(), 'POLICY_DENIED')
        owner_data = json.loads(owner_file.read_text('utf-8'))
        check(owner_data.get('owner') == 'ShamelaMutawwara', 'POLICY_DENIED')
        for rel in OWNED_REL_FILES:
            target = plugin_dir / rel
            if target.is_file() and not target.is_symlink():
                target.unlink()
                removed_files.append(rel)
        for sub in ('bin', 'assets'):
            sub_dir = plugin_dir / sub
            if sub_dir.is_dir() and not any(sub_dir.iterdir()):
                sub_dir.rmdir()
        if plugin_dir.is_dir() and not any(plugin_dir.iterdir()):
            plugin_dir.rmdir()

    if user_root is None and sf.is_file():
        sf.unlink(missing_ok=True)

    return {
        'removed': True,
        'removed_from_marketplace': removed_from_marketplace,
        'removed_files_count': len(removed_files),
    }
