"""Local loopback health monitor for OpenAI Secure MCP Tunnel (v0.0.23)."""
import ctypes
from ctypes import wintypes as W
import http.client
import json
from pathlib import Path
import secrets
import socket
import struct
import time
from urllib.parse import urlparse

from .config import ROOT, folder
from .diagnostics import redact_text
from .security import Fault, check, safe_data

HEALTH_ENDPOINTS = (
    '/healthz',
    '/readyz',
    '/health?details=true',
    '/health/mcp',
    '/health/control-plane',
    '/health/response-delivery',
    '/health/dispatcher',
    '/health/queue',
)

MAX_HEALTH_BODY_BYTES = 262144
_iphlpapi = ctypes.WinDLL('iphlpapi', use_last_error=True)


class _MIB_TCPROW_OWNER_PID(ctypes.Structure):
    _fields_ = [
        ('dwState', W.DWORD),
        ('dwLocalAddr', W.DWORD),
        ('dwLocalPort', W.DWORD),
        ('dwRemoteAddr', W.DWORD),
        ('dwRemotePort', W.DWORD),
        ('dwOwningPid', W.DWORD),
    ]


def create_private_health_url_file(home=ROOT):
    runtime_dir = folder(home) / 'runtime'
    runtime_dir.mkdir(parents=True, exist_ok=True)
    path = runtime_dir / ('health-' + secrets.token_hex(12) + '.url')
    path.unlink(missing_ok=True)
    return path


def tcp_listener_owner_pid(port, host='127.0.0.1'):
    """Return the PID owning the IPv4 TCP listener on host:port via Win32 GetExtendedTcpTable."""
    AF_INET = 2
    TCP_TABLE_OWNER_PID_LISTENER = 3
    size = W.DWORD(0)
    _iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0)
    if size.value == 0:
        return None
    buf = (ctypes.c_ubyte * (size.value + 512))()
    size.value = len(buf)
    rc = _iphlpapi.GetExtendedTcpTable(buf, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0)
    if rc != 0:
        return None
    num_entries = struct.unpack_from('<I', bytes(buf[:4]))[0]
    row_size = ctypes.sizeof(_MIB_TCPROW_OWNER_PID)
    target_addr = struct.unpack('<I', socket.inet_aton(host))[0]
    wildcard_addr = 0
    for i in range(num_entries):
        off = 4 + i * row_size
        if off + row_size > size.value:
            break
        row = _MIB_TCPROW_OWNER_PID.from_buffer_copy(bytes(buf[off:off + row_size]))
        local_port = socket.ntohs(row.dwLocalPort & 0xFFFF)
        if local_port == port and row.dwLocalAddr in (target_addr, wildcard_addr):
            return int(row.dwOwningPid)
    return None


def parse_and_verify_health_url(url_file, expected_pid):
    """Validate that the health URL points strictly to 127.0.0.1 and is owned by expected_pid."""
    check(Path(url_file).is_file(), 'HEALTH_URL_MISSING')
    raw = Path(url_file).read_text('utf-8', 'replace').strip()
    check(bool(raw) and len(raw) <= 256, 'HEALTH_URL_INVALID')
    parsed = urlparse(raw)
    check(
        parsed.scheme == 'http'
        and parsed.hostname == '127.0.0.1'
        and parsed.port is not None
        and 1 <= parsed.port <= 65535
        and parsed.username is None
        and parsed.password is None,
        'POLICY_DENIED',
    )
    owner = tcp_listener_owner_pid(parsed.port, '127.0.0.1')
    check(owner == int(expected_pid), 'POLICY_DENIED')
    return '127.0.0.1', int(parsed.port)


def fetch_loopback_endpoint(host, port, path, timeout=3.0):
    """Fetch a single loopback health endpoint without ever following HTTP redirects."""
    check(host == '127.0.0.1' and 1 <= int(port) <= 65535, 'POLICY_DENIED')
    conn = http.client.HTTPConnection('127.0.0.1', int(port), timeout=timeout)
    try:
        conn.putrequest('GET', path, skip_host=True, skip_accept_encoding=True)
        conn.putheader('Host', f'127.0.0.1:{int(port)}')
        conn.putheader('Accept', 'application/json, text/plain')
        conn.putheader('Connection', 'close')
        conn.endheaders()
        resp = conn.getresponse()
        # Reject all HTTP redirects or Location headers
        if 300 <= resp.status < 400 or resp.getheader('Location') is not None:
            raise Fault('POLICY_DENIED')
        body = resp.read(MAX_HEALTH_BODY_BYTES + 1)
        check(len(body) <= MAX_HEALTH_BODY_BYTES, 'RESPONSE_TOO_LARGE')
        text = body.decode('utf-8', 'replace')
        data = None
        try:
            data = json.loads(text) if text.strip().startswith(('{', '[')) else None
        except ValueError:
            data = None
        return {
            'status_code': resp.status,
            'json': safe_data(data) if data is not None else None,
            'text': redact_text(text[:512]) if data is None else None,
        }
    finally:
        conn.close()


def _dig(obj, *keys, default=None):
    cur = obj
    for k in keys:
        if not isinstance(cur, dict) or k not in cur:
            return default
        cur = cur[k]
    return cur


def _extract_details(endpoint_payload):
    if not isinstance(endpoint_payload, dict):
        return {}
    js = endpoint_payload.get('json')
    if not isinstance(js, dict):
        return {}
    if isinstance(js.get('details'), dict):
        return js['details']
    return js


def poll_tunnel_health(url_file, expected_pid):
    """Poll all documented OpenAI Tunnel Client v0.0.23 health endpoints and compute true operational state."""
    host, port = parse_and_verify_health_url(url_file, expected_pid)
    raw_endpoints = {}
    for ep in HEALTH_ENDPOINTS:
        try:
            raw_endpoints[ep] = fetch_loopback_endpoint(host, port, ep)
        except Fault:
            raise
        except OSError:
            raw_endpoints[ep] = {'status_code': 0, 'json': None, 'text': None}

    hz = raw_endpoints['/healthz']
    rz = raw_endpoints['/readyz']
    h_all = raw_endpoints['/health?details=true'].get('json') or {}
    cp = _extract_details(raw_endpoints['/health/control-plane'])
    mcp = _extract_details(raw_endpoints['/health/mcp'])
    rd = _extract_details(raw_endpoints['/health/response-delivery'])
    disp = _extract_details(raw_endpoints['/health/dispatcher'])
    que = _extract_details(raw_endpoints['/health/queue'])

    # Fall back to nested components inside /health?details=true if dedicated component payload uses wrapper
    comp = h_all.get('components') or h_all.get('details') or {}
    if not cp and isinstance(comp.get('control_plane') or comp.get('control-plane'), dict):
        cp = _extract_details({'json': comp.get('control_plane') or comp.get('control-plane')})
    if not mcp and isinstance(comp.get('mcp'), dict):
        mcp = _extract_details({'json': comp.get('mcp')})
    if not rd and isinstance(comp.get('response_delivery') or comp.get('response-delivery'), dict):
        rd = _extract_details({'json': comp.get('response_delivery') or comp.get('response-delivery')})

    live = bool(_dig(h_all, 'live', default=(hz['status_code'] == 200)))
    ready = bool(_dig(h_all, 'ready', default=(rz['status_code'] == 200)))
    runtime_info = h_all.get('runtime') if isinstance(h_all.get('runtime'), dict) else {}
    tools_info = mcp.get('tools_list') if isinstance(mcp.get('tools_list'), dict) else {}

    fields = {
        'live': live,
        'ready': ready,
        'runtime_instance_id': runtime_info.get('instance_id'),
        'runtime_lifecycle': runtime_info.get('lifecycle'),
        'last_success': cp.get('last_success'),
        'consecutive_failures': int(cp.get('consecutive_failures') or 0),
        'current_poll_age_seconds': cp.get('current_poll_age_seconds'),
        'effective_wait_seconds': cp.get('effective_wait_seconds'),
        'failure_category': cp.get('failure_category'),
        'http_status': cp.get('http_status'),
        'child_state': mcp.get('child_state'),
        'child_generation': mcp.get('child_generation'),
        'tools_list_ok': tools_info.get('ok'),
        'tools_list_complete': tools_info.get('complete'),
        'tools_list_partial': tools_info.get('partial'),
        'tools_list_limited': tools_info.get('limited'),
        'accepted': rd.get('accepted'),
        'dispatcher_inflight': disp.get('inflight') if isinstance(disp, dict) else None,
        'queue_depth': que.get('depth') if isinstance(que, dict) else None,
    }

    # Detect Section 14.3 stdio re-initialization guard (HTTP 409 / -32002 / mcp_initialization_required)
    mcp_dump = json.dumps(mcp, ensure_ascii=False).lower()
    disp_dump = json.dumps(disp, ensure_ascii=False).lower()
    init_guard = (
        'mcp_initialization_required' in mcp_dump
        or 'mcp_initialization_required' in disp_dump
        or '-32002' in mcp_dump
        or '-32002' in disp_dump
        or mcp.get('http_status') == 409
        or disp.get('http_status') == 409
    )
    fields['stdio_initialization_required'] = init_guard

    error_code = None
    derived_state = 'CONNECTING'
    http_st = fields['http_status']
    fail_cat = str(fields['failure_category'] or '').lower()

    if http_st == 401 or 'unauth' in fail_cat:
        error_code = 'TUNNEL_UNAUTHORIZED'
        derived_state = 'ACTION_REQUIRED'
    elif http_st == 403 or 'forbid' in fail_cat or 'permission' in fail_cat:
        error_code = 'TUNNEL_FORBIDDEN'
        derived_state = 'ACTION_REQUIRED'
    elif 'tls' in fail_cat or 'cert' in fail_cat or 'x509' in fail_cat:
        error_code = 'TLS_FAILED'
        derived_state = 'ERROR'
    elif init_guard:
        error_code = 'MCP_INITIALIZATION_REQUIRED'
        derived_state = 'ACTION_REQUIRED'
    elif fields['consecutive_failures'] >= 2 or 'network' in fail_cat or 'dial' in fail_cat or 'offline' in fail_cat:
        error_code = 'NETWORK_OFFLINE'
        derived_state = 'RECONNECTING'
    elif not live:
        derived_state = 'CONNECTING'
    elif ready:
        # Note: readyz=200 alone does NOT mean MCP handshake or OpenAI polling succeeded!
        derived_state = 'TUNNEL_READY'
        poll_active = bool(fields['last_success']) or (
            fields['current_poll_age_seconds'] is not None and fields['consecutive_failures'] == 0
        )
        if poll_active:
            derived_state = 'POLLING'
        if fields['tools_list_partial'] or fields['tools_list_limited']:
            derived_state = 'DEGRADED'
        elif fields['tools_list_ok'] is True and fields['tools_list_complete'] is True:
            derived_state = 'TOOLS_DISCOVERED'
        elif fields['child_state'] in ('ready', 'connected', 'initialized'):
            derived_state = 'MCP_DISCOVERED'

    return {
        'port': port,
        'derived_state': derived_state,
        'error_code': error_code,
        'fields': fields,
    }
