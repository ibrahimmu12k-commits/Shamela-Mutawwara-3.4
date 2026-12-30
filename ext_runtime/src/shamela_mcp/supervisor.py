"""Private GUI management protocol, never exposed as MCP tools."""
import json
import os
import secrets
import sys
import threading
import time

from . import credentials, diagnostics, schemas
from .config import ROOT, atomic, folder, installation, policy_for, set_policy
from .ipc import Endpoint
from .pagination import encode
from .process_manager import Jobs, mutex
from .security import Fault, check

STATES = (
    'DISABLED',
    'CHECKING',
    'RUNTIME_READY',
    'PREPARING_PLUGIN',
    'WAITING_FOR_INSTALL',
    'WAITING_FOR_CLIENT',
    'CONNECTING',
    'TUNNEL_READY',
    'POLLING',
    'MCP_DISCOVERED',
    'TOOLS_DISCOVERED',
    'VERIFIED',
    'DEGRADED',
    'RECONNECTING',
    'ACTION_REQUIRED',
    'ERROR',
    'STOPPING',
)

ACTIONS = set(
    'get_status connect disconnect diagnose prepare_desktop_plugin remove_desktop_plugin '
    'configure_tunnel start_tunnel stop_tunnel start_local_http stop_local_http '
    'rotate_local_token forget_credentials prepare_connection_test export_diagnostics '
    'get_policy set_policy get_preferences set_preferences get_local_token list_selectable_books shutdown'.split()
)


def _prefs_path(home=ROOT):
    return folder(home) / 'preferences.json'


def load_preferences(home=ROOT):
    p = _prefs_path(home)
    defaults = {
        'preferred_mode': 'desktop',
        'auto_connect': False,
        'privacy_notice_ack': False,
        'http_port': 18755,
    }
    if not p.is_file():
        return defaults
    try:
        raw = json.loads(p.read_text('utf8'))
        if isinstance(raw, dict):
            defaults.update({k: raw[k] for k in defaults if k in raw})
    except Exception:
        pass
    return defaults


def save_preferences(home=ROOT, updates=None):
    cur = load_preferences(home)
    for k, v in (updates or {}).items():
        if k == 'preferred_mode':
            check(v in ('desktop', 'tunnel', 'http'))
        elif k in ('auto_connect', 'privacy_notice_ack'):
            check(isinstance(v, bool))
        elif k == 'http_port':
            check(type(v) is int and 1024 <= v <= 65535)
        else:
            continue
        cur[k] = v
    atomic(_prefs_path(home), cur)
    return cur


class Supervisor:
    def __init__(self, home=ROOT, emit=None):
        self.home = home.resolve()
        self.emit = emit
        self.mutex = mutex('Supervisor.' + installation(self.home))
        prefs = load_preferences(self.home)
        self.mode = prefs.get('preferred_mode', 'desktop')
        self.http_port = prefs.get('http_port', 18755)
        self.state = 'DISABLED'
        self.error = None
        self.jobs = Jobs()
        self.endpoint = None
        self.http = None
        self.tunnel = None
        self.verified = 0
        self.until = 0
        self.generation = None
        self.tools = False
        self.recoveries = 0
        self.last_diagnostics = None
        self.runtime_ready = True
        self.catalog_ready = True
        self.index_ready = True
        self.plugin_installed = False
        self.lock = threading.RLock()

    def _push_status(self):
        if self.emit is not None:
            try:
                self.emit(self.status())
            except Exception:
                pass

    def authorize(self, pid):
        if self.mode == 'desktop':
            return 'local'
        if self.mode == 'tunnel' and self.tunnel and self.tunnel.owns(pid):
            return 'tunnel'
        raise Fault('POLICY_DENIED')

    def notify(self, event, p):
        push = False
        code = None
        with self.lock:
            if self.state in ('DISABLED', 'STOPPING'):
                return None
            if event == 'CONNECTING':
                self.generation = p
                self.verified = 0
                self.tools = False
                self.error = None
                self.state = 'CONNECTING'
                push = True
            elif p != self.generation and event not in ('TUNNEL_STATE', 'ERROR'):
                return None
            elif event == 'CHILD_CRASHED':
                self.verified = 0
                self.until = 0
                self.tools = False
                self.generation = None
                self.recoveries += 1
                self.error = 'MCP_INITIALIZATION_REQUIRED'
                self.state = 'RECONNECTING'
                push = True
                if self.endpoint and self.endpoint.alive:
                    self.state = 'WAITING_FOR_CLIENT'
            elif event == 'CLIENT_CLOSED':
                self.verified = 0
                self.tools = False
                self.generation = None
                if self.mode == 'tunnel' and self.tunnel and self.tunnel.is_polling():
                    self.state = 'POLLING'
                else:
                    self.state = 'WAITING_FOR_CLIENT'
                push = True
            elif event == 'HEALTH':
                if self.tools and self.until > time.monotonic():
                    self.until = 0
                    self.verified = time.time()
                    self.state = 'VERIFIED'
                    self.error = None
                    code = secrets.token_hex(4).upper()
                    push = True
            elif event == 'ERROR':
                self.verified = 0
                self.state = 'ERROR'
                push = True
            else:
                if event == 'TOOLS_DISCOVERED':
                    self.tools = True
                if not self.verified and event in STATES:
                    self.state = event
                    push = True
        if push:
            self._push_status()
        return code

    def on_tunnel_update(self, new_state, error_code=None):
        with self.lock:
            if self.state in ('DISABLED', 'STOPPING'):
                return
            if error_code:
                self.error = error_code
                self.verified = 0
            if new_state in STATES:
                # Do not downgrade active MCP_DISCOVERED / TOOLS_DISCOVERED / VERIFIED back to POLLING unless error/reconnecting
                if new_state in ('TUNNEL_READY', 'POLLING') and self.state in ('MCP_DISCOVERED', 'TOOLS_DISCOVERED', 'VERIFIED') and not error_code:
                    pass
                else:
                    if new_state in ('RECONNECTING', 'ERROR', 'ACTION_REQUIRED'):
                        self.verified = 0
                    self.state = new_state
        self._push_status()

    def status(self):
        with self.lock:
            if self.http and self.http.poll() is not None and self.state not in ('DISABLED', 'STOPPING'):
                self.error = 'HTTP_PORT_BUSY'
                self.state = 'ERROR'
                self.verified = 0
            err_info = diagnostics.describe_error(self.error)
            tun_snap = self.tunnel.snapshot() if self.tunnel is not None else None
            return dict(
                schema_version=1,
                event='status',
                installation_id=installation(self.home),
                state=self.state,
                mode=self.mode,
                http_port=self.http_port,
                runtime_ready=self.runtime_ready,
                catalog_ready=self.catalog_ready,
                index_ready=self.index_ready,
                plugin_installed=self.plugin_installed,
                tools_expected=len(schemas.TOOLS),
                tools_discovered=self.tools,
                client_verified=bool(self.verified),
                verified_at=self.verified or None,
                recoveries=self.recoveries,
                error_code=self.error,
                error_detail=err_info,
                tunnel_health=tun_snap,
            )

    def stop(self):
        with self.lock:
            self.state = 'STOPPING'
            self.until = 0
            self.verified = 0
            self.generation = None
            self.tools = False
            ep, tun, hp = self.endpoint, self.tunnel, self.http
            self.endpoint = self.tunnel = self.http = None
        if tun is not None:
            tun.stop()
        if ep is not None:
            ep.close()
        if hp is not None:
            self.jobs.stop(hp)
        for p in list(self.jobs.owned):
            self.jobs.stop(p)
        with self.lock:
            self.state = 'DISABLED'

    def _start_tunnel_internal(self):
        try:
            from .tunnel import TunnelManager
        except ImportError:
            raise Fault('COMPONENT_UNAVAILABLE') from None
        self.tunnel = TunnelManager(self.home, self.jobs, self.on_tunnel_update)
        self.tunnel.start()

    def handle(self, m):
        check(m.get('schema_version') == 1 and isinstance(m.get('request_id'), str) and len(m['request_id']) < 100)
        a = m['action']
        check(a in ACTIONS, 'UNKNOWN_ACTION')
        mode = m.get('mode', self.mode)
        check(mode in ('desktop', 'tunnel', 'http'))
        if a == 'get_status':
            return {}
        if a == 'get_policy':
            ch = m.get('channel') or ('tunnel' if mode == 'tunnel' else 'local')
            check(ch in ('local', 'tunnel'))
            return {'channel': ch, 'policy': policy_for(self.home, ch).model_dump()}
        if a == 'set_policy':
            ch = m.get('channel') or ('tunnel' if mode == 'tunnel' else 'local')
            check(ch in ('local', 'tunnel') and isinstance(m.get('policy'), dict))
            set_policy(self.home, ch, m['policy'])
            return {'channel': ch, 'policy': policy_for(self.home, ch).model_dump()}
        if a == 'get_preferences':
            return {'preferences': load_preferences(self.home)}
        if a == 'set_preferences':
            check(isinstance(m.get('preferences'), dict))
            return {'preferences': save_preferences(self.home, m['preferences'])}
        if a == 'get_local_token':
            return {'token': credentials.local_token(self.home, False)}
        if a == 'list_selectable_books':
            from .security import read_db

            items = []
            master_db = self.home / 'database' / 'master.db'
            ext_db = self.home / 'database' / 'user' / 'custom_books_ext.db'
            custom_ids = set()
            if ext_db.is_file():
                try:
                    with read_db(self.home, ext_db, 'layer1_sources', 'book_uid shamela_book_id sync_state') as c:
                        custom_ids = {
                            int(r[0])
                            for r in c.execute('SELECT shamela_book_id FROM layer1_sources WHERE shamela_book_id IS NOT NULL')
                        }
                except Exception:
                    custom_ids = set()
            if master_db.is_file():
                with read_db(self.home, master_db, 'book', 'book_id book_name major_ondisk meta_data') as c:
                    rows = c.execute(
                        'SELECT book_id, book_name, major_ondisk, meta_data FROM book WHERE (major_ondisk > 0 OR book_id >= 500000) ORDER BY book_id LIMIT 500'
                    ).fetchall()
                for r in rows:
                    bid = int(r['book_id'])
                    meta_raw = r['meta_data'] or '{}'
                    is_pers = (bid in custom_ids) or ('custom_ext' in meta_raw) or ('book_uid' in meta_raw)
                    if r['major_ondisk'] and int(r['major_ondisk']) > 0 or is_pers:
                        items.append({'book_id': bid, 'book_name': str(r['book_name'] or ''), 'is_personal': bool(is_pers)})
            return {'books': items}

        self.error = None
        if a in ('disconnect', 'stop_tunnel', 'stop_local_http', 'shutdown'):
            self.stop()
        elif a == 'diagnose':
            level = m.get('level', 'full')
            check(level in ('quick', 'full'))
            prev_state = self.state
            if prev_state == 'DISABLED':
                self.state = 'CHECKING'
            rep = diagnostics.run_diagnostics(self.home, level=level, mode=mode, supervisor_status=self.status())
            with self.lock:
                self.last_diagnostics = rep
                st_map = {x['stage']: x['status'] for x in rep['stages']}
                self.runtime_ready = all(st_map.get(i) == 'passed' for i in range(1, 8))
                self.catalog_ready = st_map.get(8) == 'passed' and st_map.get(9) == 'passed'
                self.index_ready = st_map.get(10) == 'passed'
                self.plugin_installed = st_map.get(16) == 'passed' and mode == 'desktop'
                if self.state == 'CHECKING':
                    if rep['ok']:
                        self.state = 'RUNTIME_READY'
                    else:
                        self.error = rep['error_code']
                        self.state = 'ERROR'
            return {'diagnostics': rep}
        elif a == 'prepare_desktop_plugin':
            try:
                from .desktop_plugin import prepare_desktop_plugin
            except ImportError:
                raise Fault('COMPONENT_UNAVAILABLE') from None
            with self.lock:
                if self.state in ('DISABLED', 'RUNTIME_READY', 'ACTION_REQUIRED', 'ERROR'):
                    self.state = 'PREPARING_PLUGIN'
            info = prepare_desktop_plugin(self.home)
            with self.lock:
                self.plugin_installed = True
                if self.endpoint is None:
                    self.state = 'WAITING_FOR_INSTALL'
            return {'plugin': info}
        elif a == 'remove_desktop_plugin':
            try:
                from .desktop_plugin import remove_desktop_plugin
            except ImportError:
                raise Fault('COMPONENT_UNAVAILABLE') from None
            if self.mode == 'desktop' and self.state != 'DISABLED':
                self.stop()
            info = remove_desktop_plugin(self.home)
            with self.lock:
                self.plugin_installed = False
            return {'plugin': info}
        elif a == 'configure_tunnel':
            try:
                from .tunnel import configure_tunnel_credentials
            except ImportError:
                raise Fault('COMPONENT_UNAVAILABLE') from None
            check(self.state == 'DISABLED' or self.tunnel is None, 'DISCONNECT_FIRST')
            res = configure_tunnel_credentials(
                self.home,
                m.get('tunnel_id', ''),
                m.get('api_key', ''),
                verify=bool(m.get('verify', False)),
            )
            return {'tunnel_config': res}
        elif a == 'prepare_connection_test':
            check(self.endpoint is not None or self.http is not None, 'NOT_CONNECTED')
            with self.lock:
                self.until = time.monotonic() + 120
                self.verified = 0
                if self.endpoint is not None and not self.tools:
                    self.state = 'POLLING' if (self.mode == 'tunnel' and self.tunnel) else 'WAITING_FOR_CLIENT'
                elif self.tools:
                    self.state = 'TOOLS_DISCOVERED'
            return dict(
                expires_in=120,
                prompt_ar='استخدم إضافة المكتبة الشاملة وحدها، واستدعِ أداة health_check، ثم أخبرني بحالة خادم المكتبة وعدد الكتب المتاحة ورمز اختبار الاتصال إن وجد.',
            )
        elif a in ('rotate_local_token', 'forget_credentials'):
            check(self.state == 'DISABLED', 'DISCONNECT_FIRST')
            if a == 'rotate_local_token':
                credentials.local_token(self.home, True)
            else:
                kind = m.get('kind', 'tunnel')
                if kind == 'all':
                    for k in ('local', 'tunnel'):
                        try:
                            credentials.forget(self.home, k)
                        except Fault as err:
                            if str(err) != 'CREDENTIAL_NOT_FOUND':
                                raise
                else:
                    credentials.forget(self.home, kind)
        elif a == 'export_diagnostics':
            rep = self.last_diagnostics or diagnostics.run_diagnostics(
                self.home, level='quick', mode=self.mode, supervisor_status=self.status()
            )
            payload = {
                'exported_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                'status': diagnostics.safe_data(self.status()),
                'diagnostics': diagnostics.safe_data(rep),
                'recent_events': diagnostics.recent_events(self.home),
            }
            out_path = folder(self.home) / 'diagnostics-report.json'
            atomic(out_path, payload)
            return {'exported': True, 'report_name': out_path.name}
        elif a in ('connect', 'start_local_http', 'start_tunnel'):
            self.stop()
            self.mode = {'start_local_http': 'http', 'start_tunnel': 'tunnel'}.get(a, mode)
            save_preferences(self.home, {'preferred_mode': self.mode})
            if 'policy' in m:
                set_policy(self.home, 'tunnel' if self.mode == 'tunnel' else 'local', m['policy'])
            self.state = 'CONNECTING'
            if self.mode == 'http':
                import socket

                port = m.get('port', self.http_port)
                check(type(port) is int and 1024 <= port <= 65535)
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                    try:
                        probe.bind(('127.0.0.1', port))
                    except OSError:
                        raise Fault('HTTP_PORT_BUSY') from None
                self.http_port = port
                save_preferences(self.home, {'http_port': port})
                credentials.local_token(self.home, False)
                self.http = self.jobs.server('local', ['--transport', 'http', '--port', str(port)], True)
                time.sleep(0.35)
                if self.http.poll() is not None:
                    self.http = None
                    raise Fault('HTTP_PORT_BUSY')
                self.state = 'WAITING_FOR_CLIENT'
            elif self.mode == 'desktop':
                if m.get('auto_prepare_plugin', True):
                    try:
                        from .desktop_plugin import is_desktop_plugin_installed, prepare_desktop_plugin

                        if not is_desktop_plugin_installed(self.home):
                            self.state = 'PREPARING_PLUGIN'
                            prepare_desktop_plugin(self.home)
                        self.plugin_installed = True
                    except ImportError:
                        pass
                self.endpoint = Endpoint(self.jobs, self.notify, self.authorize)
                self.state = 'WAITING_FOR_CLIENT'
            else:
                self.endpoint = Endpoint(self.jobs, self.notify, self.authorize)
                try:
                    self._start_tunnel_internal()
                except BaseException:
                    self.endpoint.close()
                    self.endpoint = None
                    raise
        else:
            raise Fault('COMPONENT_UNAVAILABLE')
        return {}

    def close(self):
        try:
            self.stop()
        finally:
            self.jobs.close()
            self.mutex.Close()


def main():
    out_lock = threading.Lock()

    def send_line(obj):
        with out_lock:
            sys.stdout.buffer.write(encode(obj) + b'\n')
            sys.stdout.buffer.flush()

    s = Supervisor(emit=send_line)
    try:
        while line := sys.stdin.buffer.readline(65537):
            if len(line) > 65536 or not line.endswith(b'\n'):
                break
            request = {}
            extra = {}
            try:
                request = json.loads(line)
                check(isinstance(request, dict))
                extra = s.handle(request)
            except Exception as err:
                code = str(err) if isinstance(err, Fault) else 'MANAGEMENT_ERROR'
                s.error = code
                s.verified = 0
                s.state = 'ERROR' if code in ('RUNTIME_MISSING', 'JVM_LOAD_FAILED', 'TUNNEL_BINARY_INVALID', 'BRIDGE_BINARY_INVALID') else 'ACTION_REQUIRED'
                diagnostics.record('error', code.encode('ascii', 'ignore'), home=s.home)
            result = dict(s.status(), **extra)
            if isinstance(request, dict):
                result['request_id'] = request.get('request_id')
            send_line(result)
            if isinstance(request, dict) and request.get('action') == 'shutdown':
                break
    finally:
        s.close()


if __name__ == '__main__':
    main()
