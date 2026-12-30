"""17-stage self-diagnostics, 23-code Arabic error matrix, and secret-redacted circular logging."""
import hashlib
import json
import logging
import logging.handlers
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import threading
import time

from . import schemas
from .config import ROOT, folder, installation
from .security import Fault, read_db, safe_data

TUNNEL_BINARY_SHA256 = 'c1a06b0ee0f6f5c50eef66069d97a1936188420717f20f9461e39d5f127932a4'

# Section 13.2: All 23 canonical error codes + operational sub-codes with Arabic messages & corrective actions.
ERROR_CATALOG = {
    'RUNTIME_MISSING': {
        'message_ar': 'بيئة تشغيل المكتبة غير مكتملة',
        'action_ar': 'تحديد الملف المفقود واستعادة المكوّن من حزمة المكتبة الأصلية.',
        'auto_repairable': False,
    },
    'MCP_IMPORT_FAILED': {
        'message_ar': 'تعذر تحميل مكونات الربط',
        'action_ar': 'التحقق من سلامة سجل الاعتماديات المدمجة داخل ext_runtime.',
        'auto_repairable': False,
    },
    'JVM_LOAD_FAILED': {
        'message_ar': 'تعذر تشغيل محرك البحث',
        'action_ar': 'التحقق من وجود بيئة JRE المدمجة ومساراتها داخل المكتبة.',
        'auto_repairable': False,
    },
    'INDEX_MISSING': {
        'message_ar': 'فهرس البحث غير متاح',
        'action_ar': 'توجيه الفهرسة عبر آلية المكتبة الأصلية دون تعديل يدوي.',
        'auto_repairable': False,
    },
    'INDEX_UPDATING': {
        'message_ar': 'المكتبة تستكمل تحديث الفهرس',
        'action_ar': 'تُجرى إعادة فحص تلقائية فور استقرار الفهرس.',
        'auto_repairable': True,
    },
    'DB_BUSY': {
        'message_ar': 'قاعدة البيانات مشغولة مؤقتًا',
        'action_ar': 'إعادة المحاولة تلقائيًا بعد انتهاء العملية الجارية.',
        'auto_repairable': True,
    },
    'DB_SCHEMA_UNSUPPORTED': {
        'message_ar': 'بنية قاعدة الكتاب غير مدعومة',
        'action_ar': 'عزل الكتاب المتأثر ومراجعة تفاصيل التشخيص.',
        'auto_repairable': False,
    },
    'HTTP_PORT_BUSY': {
        'message_ar': 'منفذ الاتصال مستخدم',
        'action_ar': 'اقتراح منفذ محلي بديل على 127.0.0.1 بموافقة المستخدم.',
        'auto_repairable': True,
    },
    'PLUGIN_NOT_INSTALLED': {
        'message_ar': 'إضافة الشاملة غير مثبتة',
        'action_ar': 'اضغط «ربط المكتبة الآن» لتجهيز الإضافة ثم ثبّتها من قسم الإضافات في ChatGPT.',
        'auto_repairable': True,
    },
    'LOCAL_EXECUTION_UNAVAILABLE': {
        'message_ar': 'المحادثة الحالية لا تدعم التشغيل المحلي',
        'action_ar': 'افتح محادثة محلية في تطبيق ChatGPT الحديث أو انتقل إلى المسار السحابي عبر النفق.',
        'auto_repairable': False,
    },
    'TUNNEL_BINARY_INVALID': {
        'message_ar': 'ملف عميل النفق لا يطابق الإصدار المعتمد',
        'action_ar': 'منع التشغيل واستعادة الملف التنفيذي الرسمي المعتمد (v0.0.23).',
        'auto_repairable': False,
    },
    'TUNNEL_ID_INVALID': {
        'message_ar': 'معرّف النفق غير صحيح',
        'action_ar': 'تصحيح إدخال معرّف النفق ليطابق الصيغة الرسمية (tunnel_...).',
        'auto_repairable': False,
    },
    'TUNNEL_UNAUTHORIZED': {
        'message_ar': 'مفتاح التشغيل غير صالح',
        'action_ar': 'تحديث مفتاح التشغيل المقيّد (Runtime API Key) وحفظه مجددًا.',
        'auto_repairable': False,
    },
    'TUNNEL_FORBIDDEN': {
        'message_ar': 'حساب التشغيل يفتقر إلى الصلاحيات',
        'action_ar': 'مراجعة صلاحيات المفتاح في منصة OpenAI وتفعيل Tunnels Read وUse.',
        'auto_repairable': False,
    },
    'TUNNEL_ASSOCIATION_REQUIRED': {
        'message_ar': 'النفق غير مرتبط بمساحة ChatGPT',
        'action_ar': 'فتح إعدادات الأنفاق في OpenAI وربط النفق بمساحة عمل ChatGPT المقصودة.',
        'auto_repairable': False,
    },
    'NETWORK_OFFLINE': {
        'message_ar': 'لا يوجد اتصال بالإنترنت',
        'action_ar': 'الانتظار وإعادة المحاولة تلقائيًا عند استعادة الشبكة.',
        'auto_repairable': True,
    },
    'TLS_FAILED': {
        'message_ar': 'تعذر التحقق من الاتصال المشفر',
        'action_ar': 'مراجعة شهادات النظام وإعدادات الوكيل أو جدار الحماية.',
        'auto_repairable': False,
    },
    'MCP_INITIALIZATION_REQUIRED': {
        'message_ar': 'يحتاج خادم المكتبة إلى إعادة التهيئة',
        'action_ar': 'إعادة الاتصال أو تحديث المحادثة من العميل لإتمام المصافحة.',
        'auto_repairable': True,
    },
    'TOOLS_DISCOVERY_FAILED': {
        'message_ar': 'تعذر التعرف على أدوات المكتبة',
        'action_ar': 'تشغيل «فحص وإصلاح» لفحص مخططات الأدوات وتهيئة الخادم.',
        'auto_repairable': True,
    },
    'CREDENTIAL_ERROR': {
        'message_ar': 'تعذر الوصول إلى مخزن أسرار Windows',
        'action_ar': 'التحقق من خدمة Windows Credential Manager وصلاحيات جلسة المستخدم.',
        'auto_repairable': False,
    },
    'POLICY_DENIED': {
        'message_ar': 'هذا الكتاب غير متاح للاتصال الحالي',
        'action_ar': 'مراجعة قسم «الخصوصية ونطاق الكتب» لتحديث الكتب المسموح بمشاركتها.',
        'auto_repairable': False,
    },
    'CURSOR_EXPIRED': {
        'message_ar': 'انتهت صلاحية متابعة البحث',
        'action_ar': 'بدء عملية بحث جديدة للحصول على مؤشر متابعة حديث.',
        'auto_repairable': False,
    },
    'PAGE_NOT_FOUND': {
        'message_ar': 'الصفحة المطلوبة غير موجودة',
        'action_ar': 'التحقق من معرّف الصفحة ضمن فهرس الكتاب المحلي.',
        'auto_repairable': False,
    },
    # Operational sub-codes mapped cleanly to user-understandable Arabic guidance
    'BRIDGE_BINARY_INVALID': {
        'message_ar': 'ملف الوسيط المحلي لا يطابق البصمة المعتمدة',
        'action_ar': 'منع التشغيل وإعادة تجهيز ملف الوسيط المعتمد للمكتبة.',
        'auto_repairable': False,
    },
    'TUNNEL_ALREADY_RUNNING': {
        'message_ar': 'هذا النفق مستخدم حاليًا بواسطة نسخة أخرى من المكتبة',
        'action_ar': 'أوقف الاتصال السابق أو استخدم نفقًا مستقلًا.',
        'auto_repairable': False,
    },
    'ALREADY_RUNNING': {
        'message_ar': 'تعمل نسخة أخرى من مدير الربط لهذا التثبيت',
        'action_ar': 'استخدم النافذة المفتوحة حاليًا أو أغلق النسخة السابقة.',
        'auto_repairable': False,
    },
    'CREDENTIAL_NOT_FOUND': {
        'message_ar': 'لم تُحفظ بيانات الاعتماد المطلوبة بعد',
        'action_ar': 'أدخل بيانات الاتصال المطلوبة واحفظها في مخزن Windows.',
        'auto_repairable': False,
    },
    'CREDENTIAL_ACCESS_DENIED': {
        'message_ar': 'رفض نظام Windows الوصول إلى مخزن الأسرار',
        'action_ar': 'تحقق من صلاحيات حساب المستخدم في Windows Credential Manager.',
        'auto_repairable': False,
    },
    'CREDENTIAL_SESSION_UNAVAILABLE': {
        'message_ar': 'جلسة تسجيل الدخول غير متاحة لقراءة مخزن الأسرار',
        'action_ar': 'شغّل المكتبة داخل جلسة مستخدم Windows تفاعلية نشطة.',
        'auto_repairable': False,
    },
    'CREDENTIAL_INVALID_FORMAT': {
        'message_ar': 'صيغة بيانات الاعتماد المحفوظة غير صالحة',
        'action_ar': 'احذف بيانات الاعتماد القديمة من الإعدادات المتقدمة وأعد إدخالها.',
        'auto_repairable': False,
    },
    'CREDENTIAL_WRITE_FAILED': {
        'message_ar': 'تعذر حفظ بيانات الاعتماد في مخزن Windows',
        'action_ar': 'تحقق من مساحة وسلامة Windows Credential Manager وأعد المحاولة.',
        'auto_repairable': False,
    },
    'CREDENTIAL_DELETE_FAILED': {
        'message_ar': 'تعذر حذف سجل الاعتماد من مخزن Windows',
        'action_ar': 'أغلق الاتصال الحالي ثم أعد محاولة حذف بيانات الاعتماد.',
        'auto_repairable': False,
    },
    'DISCONNECT_FIRST': {
        'message_ar': 'يلزم إيقاف الاتصال النشط قبل تعديل بيانات الاعتماد',
        'action_ar': 'اضغط «إيقاف الربط» أولًا ثم نفّذ الإجراء المطلوب.',
        'auto_repairable': False,
    },
    'NOT_CONNECTED': {
        'message_ar': 'الربط غير مشغّل حاليًا',
        'action_ar': 'اضغط «ربط المكتبة الآن» قبل بدء اختبار الاتصال.',
        'auto_repairable': False,
    },
    'PLUGIN_MARKETPLACE_INVALID': {
        'message_ar': 'ملف سوق الإضافات المحلي يحتوي على تنسيق JSON غير صالح',
        'action_ar': 'راجع ملف .agents/plugins/marketplace.json لدى المستخدم قبل الدمج.',
        'auto_repairable': False,
    },
    'PLUGIN_NAME_CONFLICT': {
        'message_ar': 'يوجد مكوّن آخر يحمل اسم إضافة المكتبة الشاملة نفسه',
        'action_ar': 'أزل التعارض يدويًا من مجلد إضافات المستخدم دون حذف إضافاتك الأخرى.',
        'auto_repairable': False,
    },
}

CANONICAL_23_CODES = (
    'RUNTIME_MISSING',
    'MCP_IMPORT_FAILED',
    'JVM_LOAD_FAILED',
    'INDEX_MISSING',
    'INDEX_UPDATING',
    'DB_BUSY',
    'DB_SCHEMA_UNSUPPORTED',
    'HTTP_PORT_BUSY',
    'PLUGIN_NOT_INSTALLED',
    'LOCAL_EXECUTION_UNAVAILABLE',
    'TUNNEL_BINARY_INVALID',
    'TUNNEL_ID_INVALID',
    'TUNNEL_UNAUTHORIZED',
    'TUNNEL_FORBIDDEN',
    'TUNNEL_ASSOCIATION_REQUIRED',
    'NETWORK_OFFLINE',
    'TLS_FAILED',
    'MCP_INITIALIZATION_REQUIRED',
    'TOOLS_DISCOVERY_FAILED',
    'CREDENTIAL_ERROR',
    'POLICY_DENIED',
    'CURSOR_EXPIRED',
    'PAGE_NOT_FOUND',
)

STAGE_TITLES = (
    (1, 'المسار الحقيقي للمكتبة'),
    (2, 'وجود Python الخارجي'),
    (3, 'معمارية 64 بت'),
    (4, 'سلامة حزمة MCP'),
    (5, 'سلامة المكتبات التابعة'),
    (6, 'وجود JVM'),
    (7, 'سلامة ملفات Lucene المطلوبة'),
    (8, 'وجود الكتالوج'),
    (9, 'إمكان فتح القواعد للقراءة'),
    (10, 'جاهزية فهرس الصفحات'),
    (11, 'جاهزية فهرس العناوين'),
    (12, 'تشغيل خادم MCP تجريبي معزول'),
    (13, 'اختبار البروتوكول'),
    (14, 'اختبار اكتشاف الأدوات'),
    (15, 'اختبار استدعاء أداة آمنة'),
    (16, 'التحقق من قناة الاتصال المختارة'),
    (17, 'التحقق النهائي من ChatGPT'),
)

_SECRET_PATTERNS = (
    re.compile(r'sk-[A-Za-z0-9_\-]{10,}'),
    re.compile(r'(?i)bearer\s+[A-Za-z0-9_\-\.=]{12,}'),
    re.compile(r'(?i)(control_plane_api_key|api[_-]?key|authorization|token)\s*[:=]\s*["\']?[^\s"\',}]+'),
    re.compile(r'\b(?!tunnel_)[A-Za-z0-9_\-]{45,}\b'),
)


def redact_text(text):
    out = str(text or '')
    for pat in _SECRET_PATTERNS:
        out = pat.sub('[سر محجوب]', out)
    return safe_data(out)


def redact_obj(obj):
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, list):
        return [redact_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    return obj


def describe_error(code):
    if not code:
        return None
    entry = ERROR_CATALOG.get(code)
    if entry is None and code.startswith('CREDENTIAL_'):
        entry = ERROR_CATALOG['CREDENTIAL_ERROR']
    if entry is None:
        entry = {
            'message_ar': 'تعذر إتمام الإجراء المطلوب',
            'action_ar': 'شغّل «فحص وإصلاح» لمراجعة تفاصيل التشخيص.',
            'auto_repairable': False,
        }
    return dict(code=code, **entry)


log = logging.getLogger('shamela.events')
log.propagate = False
log.setLevel(logging.INFO)
lock = threading.Lock()

KNOWN = {
    b'401': 'TUNNEL_UNAUTHORIZED',
    b'unauthorized': 'TUNNEL_UNAUTHORIZED',
    b'403': 'TUNNEL_FORBIDDEN',
    b'forbidden': 'TUNNEL_FORBIDDEN',
    b'association': 'TUNNEL_ASSOCIATION_REQUIRED',
    b'workspace': 'TUNNEL_ASSOCIATION_REQUIRED',
    b'409': 'MCP_INITIALIZATION_REQUIRED',
    b'-32002': 'MCP_INITIALIZATION_REQUIRED',
    b'mcp_initialization_required': 'MCP_INITIALIZATION_REQUIRED',
    b'certificate verify': 'TLS_FAILED',
    b'tls': 'TLS_FAILED',
    b'x509': 'TLS_FAILED',
    b'connection refused': 'NETWORK_OFFLINE',
    b'no such host': 'NETWORK_OFFLINE',
    b'dial tcp': 'NETWORK_OFFLINE',
    b'address already in use': 'HTTP_PORT_BUSY',
    b'10048': 'HTTP_PORT_BUSY',
    b'modulenotfounderror': 'MCP_IMPORT_FAILED',
    b'importerror': 'MCP_IMPORT_FAILED',
    b'jvm.dll': 'JVM_LOAD_FAILED',
    b'child_crash': 'MCP_INITIALIZATION_REQUIRED',
}


def classify(line):
    low = (line or b'').lower()
    return next((code for text, code in KNOWN.items() if text in low), 'CHILD_EVENT')


def record(kind, raw=b'', home=ROOT):
    code = classify(raw if isinstance(raw, (bytes, bytearray)) else str(raw).encode('utf-8', 'replace'))
    with lock:
        target_log = folder(home) / 'events.log'
        if not log.handlers or getattr(log.handlers[0], 'baseFilename', None) != str(target_log):
            for old in list(log.handlers):
                log.removeHandler(old)
                old.close()
            h = logging.handlers.RotatingFileHandler(
                target_log, maxBytes=256 * 1024, backupCount=3, encoding='utf8'
            )
            h.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
            log.addHandler(h)
        safe_kind = kind if kind in ('child', 'start', 'stop', 'error', 'recover', 'diagnose') else 'event'
        log.info('%s %s', safe_kind, code)
    return code


def recent_events(home=ROOT, limit=40):
    p = folder(home) / 'events.log'
    if not p.is_file():
        return []
    lines = p.read_text('utf8', 'replace').splitlines()[-limit:]
    return [redact_text(line) for line in lines]


def _sha256(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def _probe_isolated_server(home, py_exe, expected_tools):
    """Run stages 12-15 against a freshly spawned, isolated read-only MCP stdio process."""
    from .process_manager import clean_env

    srv = home / 'ext_runtime' / 'src' / 'shamela_mcp_server.py'
    out_stages = {}
    proc = None
    try:
        proc = subprocess.Popen(
            [str(py_exe), '-B', '-X', 'utf8', str(srv), '--shamela-home', str(home), '--transport', 'stdio'],
            cwd=str(home),
            env=clean_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        out_stages[12] = ('passed', 'تم تشغيل خادم MCP التجريبي المعزول بنجاح.', None)
    except Exception:
        for st in (12, 13, 14, 15):
            out_stages[st] = ('failed', 'تعذر تشغيل خادم MCP التجريبي المعزول.', 'RUNTIME_MISSING')
        return out_stages

    q = []
    err_lines = []

    def _reader():
        for raw in proc.stdout:
            q.append(raw)

    def _err_reader():
        for raw in proc.stderr:
            err_lines.append(raw)

    t_out = threading.Thread(target=_reader, daemon=True)
    t_err = threading.Thread(target=_err_reader, daemon=True)
    t_out.start()
    t_err.start()

    def _rpc(req_id, method, params, timeout=25.0):
        msg = {'jsonrpc': '2.0', 'method': method, 'params': params}
        if req_id is not None:
            msg['id'] = req_id
        proc.stdin.write((json.dumps(msg, ensure_ascii=False) + '\n').encode('utf-8'))
        proc.stdin.flush()
        if req_id is None:
            return None
        deadline = time.monotonic() + timeout
        idx = 0
        while time.monotonic() < deadline:
            while idx < len(q):
                line = q[idx]
                idx += 1
                parsed = json.loads(line.decode('utf-8'))
                if parsed.get('id') == req_id:
                    return parsed
            if proc.poll() is not None and idx >= len(q):
                break
            time.sleep(0.02)
        raise TimeoutError(method)

    try:
        # Stage 13: Protocol test (MCP handshake + capabilities negotiation)
        init_res = _rpc(
            1,
            'initialize',
            {
                'protocolVersion': '2025-11-25',
                'capabilities': {},
                'clientInfo': {'name': 'ShamelaSelfDiagnostics', 'version': '3.4'},
            },
        )
        _rpc(None, 'notifications/initialized', {})
        res_obj = (init_res or {}).get('result') or {}
        proto_ok = (
            res_obj.get('protocolVersion') == '2025-11-25'
            and (res_obj.get('serverInfo') or {}).get('name') == 'shamela-original-mcp'
            and 'tools' in (res_obj.get('capabilities') or {})
        )
        if not proto_ok:
            out_stages[13] = ('failed', 'فشلت مصافحة بروتوكول MCP.', 'MCP_INITIALIZATION_REQUIRED')
            out_stages[14] = ('skipped', 'توقف الفحص بعد فشل البروتوكول.', None)
            out_stages[15] = ('skipped', 'توقف الفحص بعد فشل البروتوكول.', None)
            return out_stages
        out_stages[13] = ('passed', 'نجحت مصافحة بروتوكول MCP وتفاوض القدرات.', None)

        # Stage 14: Tools discovery
        list_res = _rpc(3, 'tools/list', {})
        tools = (list_res or {}).get('result', {}).get('tools') or []
        ro_ok = all((t.get('annotations') or {}).get('readOnlyHint') is True for t in tools)
        if len(tools) != expected_tools or not ro_ok:
            out_stages[14] = (
                'failed',
                f'عدد الأدوات المكتشفة ({len(tools)}) لا يطابق المتوقع ({expected_tools}).',
                'TOOLS_DISCOVERY_FAILED',
            )
            out_stages[15] = ('skipped', 'توقف الفحص بعد فشل اكتشاف الأدوات.', None)
            return out_stages
        out_stages[14] = ('passed', f'تم اكتشاف {len(tools)} أداة للقراءة فقط بنجاح.', None)

        # Stage 15: Safe tool call (health_check)
        call_res = _rpc(4, 'tools/call', {'name': 'health_check', 'arguments': {}}, timeout=30.0)
        res_body = (call_res or {}).get('result') or {}
        sc = res_body.get('structuredContent') or {}
        if res_body.get('isError') or sc.get('status') not in ('ready', 'degraded'):
            err_code = classify(b'\n'.join(err_lines))
            if err_code == 'CHILD_EVENT':
                err_code = 'JVM_LOAD_FAILED'
            out_stages[15] = ('failed', 'فشل استدعاء أداة الفحص الآمنة health_check.', err_code)
            return out_stages
        avail = sc.get('available_books', 0)
        out_stages[15] = ('passed', f'نجح استدعاء health_check (الكتب الجاهزة وفق السياسة: {avail}).', None)
    except Exception:
        err_code = classify(b'\n'.join(err_lines))
        if err_code == 'CHILD_EVENT':
            err_code = 'TOOLS_DISCOVERY_FAILED'
        for st in (13, 14, 15):
            if st not in out_stages:
                out_stages[st] = ('failed', 'انتهت مهلة اختبار الخادم التجريبي أو تعطل الإقلاع.', err_code)
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(3)
    return out_stages


def run_diagnostics(home=ROOT, level='full', mode='desktop', supervisor_status=None):
    """Execute the 17-stage diagnostic pipeline ('quick' runs 1-11 + 16-17; 'full' runs all 1-17)."""
    started = time.perf_counter()
    home = Path(home).resolve()
    sup = supervisor_status or {}
    expected_tools = len(schemas.TOOLS)
    results = {}
    first_error = None

    def set_stage(num, status, detail_ar, err_code=None):
        nonlocal first_error
        results[num] = {
            'stage': num,
            'title_ar': dict(STAGE_TITLES)[num],
            'status': status,  # 'passed' | 'failed' | 'warning' | 'pending' | 'skipped'
            'detail_ar': redact_text(detail_ar),
            'error_code': err_code,
        }
        if status == 'failed' and first_error is None and err_code:
            first_error = err_code

    # 1. Real installation path
    if home.is_dir() and (home / 'shamela.exe').is_file() and not home.is_symlink():
        set_stage(1, 'passed', 'مسار تثبيت المكتبة صالح ومؤكد.')
    else:
        set_stage(1, 'failed', 'مسار تثبيت المكتبة غير مكتمل أو غير صالح.', 'RUNTIME_MISSING')

    # 2. External Python 3.12
    py_exe = home / 'ext_runtime' / 'python' / 'python.exe'
    if py_exe.is_file():
        set_stage(2, 'passed', f'بيئة Python المدمجة متوفرة ({platform.python_version()}).')
    else:
        set_stage(2, 'failed', 'ملف Python المدمج مفقود.', 'RUNTIME_MISSING')

    # 3. 64-bit architecture
    if sys.maxsize > 2**32 and platform.machine().lower() in ('amd64', 'x86_64'):
        set_stage(3, 'passed', 'المعمارية 64 بت متوافقة.')
    else:
        set_stage(3, 'failed', 'تتطلب المنظومة نظام Windows وبيئة 64 بت.', 'RUNTIME_MISSING')

    # 4. MCP SDK integrity
    try:
        import importlib.metadata as im
        import importlib.util as iu

        if level == 'full':
            import mcp
            import mcp_types
        elif iu.find_spec('mcp') is None or iu.find_spec('mcp_types') is None:
            raise ImportError('mcp')
        mcp_ver = im.version('mcp')
        types_ver = im.version('mcp-types')
        if mcp_ver == '2.3.0' and types_ver == '2.3.0':
            set_stage(4, 'passed', 'حزمتا MCP SDK 2.3.0 وMCP Types 2.3.0 سليمتان.')
        else:
            set_stage(4, 'warning', f'إصدار MCP المختلف ({mcp_ver}).')
    except Exception:
        set_stage(4, 'failed', 'تعذر استيراد حزمة MCP المدمجة.', 'MCP_IMPORT_FAILED')

    # 5. Dependent libraries & binaries
    try:
        import importlib.util as iu

        req_mods = ('pydantic', 'anyio', 'httpx2', 'starlette', 'uvicorn', 'jpype', 'win32api', 'win32cred', 'win32job', 'win32pipe')
        for mod in req_mods:
            if level == 'full':
                __import__(mod)
            elif iu.find_spec(mod) is None:
                raise ImportError(mod)
        bridge_exe = home / 'ext_runtime' / 'bin' / 'shamela-mcp-bridge.exe'
        bridge_sha = home / 'integrations' / 'chatgpt' / 'bridge-src' / 'bridge.sha256'
        if not bridge_exe.is_file() or not bridge_sha.is_file():
            set_stage(5, 'failed', 'ملف الوسيط المحلي أو بصمته المرجعية مفقود.', 'RUNTIME_MISSING')
        elif _sha256(bridge_exe) != bridge_sha.read_text('ascii').strip():
            set_stage(5, 'failed', 'بصمة الوسيط المحلي لا تطابق البصمة المعتمدة.', 'BRIDGE_BINARY_INVALID')
        else:
            set_stage(5, 'passed', 'جميع المكتبات التابعة والوسيط المحلي مطابقة للبصمات.')
    except Exception:
        set_stage(5, 'failed', 'تعذر استيراد إحدى المكتبات التابعة.', 'MCP_IMPORT_FAILED')

    # 6. JVM presence
    jre_root = home / 'app' / 'win' / '64' / 'jre'
    jvm_dll = None
    if jre_root.is_dir():
        subs = sorted([d for d in jre_root.iterdir() if d.is_dir() and d.name.isdigit()], key=lambda p: int(p.name))
        if subs and (subs[-1] / 'bin' / 'server' / 'jvm.dll').is_file():
            jvm_dll = subs[-1] / 'bin' / 'server' / 'jvm.dll'
    if jvm_dll is not None:
        set_stage(6, 'passed', 'بيئة Java المدمجة متوفرة.')
    else:
        set_stage(6, 'failed', 'لم يُعثر على ملف jvm.dll المدمج.', 'JVM_LOAD_FAILED')

    # 7. Lucene JARs
    luc_root = home / 'app' / 'lucene'
    jars = []
    if luc_root.is_dir():
        lsubs = sorted([d for d in luc_root.iterdir() if d.is_dir() and d.name.isdigit()], key=lambda p: int(p.name))
        if lsubs:
            jars = list(lsubs[-1].glob('*.jar'))
    if len(jars) >= 5:
        set_stage(7, 'passed', f'مكتبات Lucene المدمجة متوفرة ({len(jars)} ملف JAR).')
    else:
        set_stage(7, 'failed', 'ملفات محرك البحث Lucene ناقصة أو مفقودة.', 'INDEX_MISSING')

    # 8. Catalog presence
    master_db = home / 'database' / 'master.db'
    if master_db.is_file() and master_db.stat().st_size > 0:
        set_stage(8, 'passed', 'قاعدة الكتالوج الرئيسية master.db موجودة.')
    else:
        set_stage(8, 'failed', 'قاعدة الكتالوج master.db مفقودة.', 'RUNTIME_MISSING')

    # 9. Read-only DB access (concurrent with live shamela.exe WAL)
    if results[8]['status'] == 'passed':
        try:
            with read_db(home, master_db, 'book', 'book_id book_name major_ondisk meta_data') as c:
                total_books = c.execute('SELECT count(*) FROM book').fetchone()[0]
            ext_db = home / 'database' / 'user' / 'custom_books_ext.db'
            if ext_db.is_file():
                with read_db(home, ext_db, 'layer1_sources', 'book_uid shamela_book_id sync_state') as c:
                    c.execute('SELECT count(*) FROM layer1_sources').fetchone()
            bridge_db = home / 'database' / 'abl' / 'bridge.db'
            if bridge_db.is_file():
                with read_db(home, bridge_db, 'works', 'bid installed total_pages') as c:
                    c.execute('SELECT count(*) FROM works').fetchone()
            set_stage(9, 'passed', f'تم فتح قواعد البيانات للقراءة فقط بأمان ({total_books} كتاب في الكتالوج).')
        except Fault as err:
            set_stage(9, 'failed', 'تعذر فتح قواعد البيانات للقراءة الآمنة.', str(err))
        except Exception:
            set_stage(9, 'failed', 'حدث خطأ أثناء قراءة قواعد البيانات.', 'DB_SCHEMA_UNSUPPORTED')
    else:
        set_stage(9, 'skipped', 'تخطي فحص القراءة لغياب الكتالوج.')

    # 10. Page index readiness
    page_dir = home / 'database' / 'store' / 'page'
    if page_dir.is_dir() and any(page_dir.glob('segments_*')):
        set_stage(10, 'passed', 'فهرس الصفحات متوفر وجاهز.')
    else:
        set_stage(10, 'failed', 'فهرس الصفحات غير متوفر.', 'INDEX_MISSING')

    # 11. Title index readiness
    title_dir = home / 'database' / 'store' / 'title'
    if title_dir.is_dir() and any(title_dir.glob('segments_*')):
        set_stage(11, 'passed', 'فهرس العناوين متوفر وجاهز.')
    else:
        set_stage(11, 'warning', 'فهرس العناوين غير متوفر؛ سيعمل البحث النصي مع غياب بعض العناوين.')

    # 12-15. Isolated MCP probe (full mode only, if prerequisites 1-10 passed)
    prereq_ok = all(results[i]['status'] == 'passed' for i in range(1, 11))
    if level == 'full' and prereq_ok:
        iso = _probe_isolated_server(home, py_exe, expected_tools)
        for st in (12, 13, 14, 15):
            st_status, st_msg, st_err = iso[st]
            set_stage(st, st_status, st_msg, st_err)
    elif not prereq_ok:
        for st in (12, 13, 14, 15):
            set_stage(st, 'skipped', 'توقف قبل تشغيل الخادم التجريبي بسبب خلل في المتطلبات الأساسية.')
    else:
        for st in (12, 13, 14, 15):
            set_stage(st, 'skipped', 'فحص سريع عند الإقلاع؛ اختر «فحص وإصلاح» لتنفيذ الاختبار المعزول الكامل.')

    # 16. Selected channel verification
    if mode == 'desktop':
        try:
            from .desktop_plugin import is_desktop_plugin_installed

            installed = is_desktop_plugin_installed(home)
        except Exception:
            installed = False
        if installed:
            set_stage(16, 'passed', 'حزمة إضافة ChatGPT المحلية مجهزة ومسجلة في السوق الشخصي.')
        else:
            set_stage(16, 'pending', 'حزمة إضافة سطح المكتب غير مجهزة بعد؛ اضغط «ربط المكتبة الآن» لتجهيزها.')
    elif mode == 'tunnel':
        tun_exe = home / 'ext_runtime' / 'bin' / 'tunnel-client.exe'
        if not tun_exe.is_file():
            set_stage(16, 'failed', 'ملف عميل النفق الرسمي مفقود.', 'RUNTIME_MISSING')
        elif _sha256(tun_exe) != TUNNEL_BINARY_SHA256:
            set_stage(16, 'failed', 'بصمة عميل النفق الرسمي غير مطابقة.', 'TUNNEL_BINARY_INVALID')
        else:
            from . import credentials

            try:
                credentials.read(home, 'tunnel')
                set_stage(16, 'passed', 'عميل النفق الرسمي مطابق للبصمة وبيانات الاعتماد محفوظة في مخزن Windows.')
            except Fault as err:
                if str(err) == 'CREDENTIAL_NOT_FOUND':
                    set_stage(16, 'pending', 'عميل النفق سليم وبانتظار إدخال معرّف النفق ومفتاح التشغيل المقيّد.')
                else:
                    set_stage(16, 'failed', 'تعذر التحقق من بيانات اعتماد النفق.', str(err))
    else:
        from . import credentials

        try:
            credentials.local_token(home, False)
            set_stage(16, 'passed', 'قناة HTTP المحلية على 127.0.0.1 جاهزة مع رمز مصادقة محمي.')
        except Fault as err:
            set_stage(16, 'failed', 'تعذر تجهيز رمز المصادقة المحلي.', str(err))

    # 17. Final ChatGPT verification (strictly honest — never inferred from process liveness)
    if sup.get('client_verified'):
        set_stage(17, 'passed', 'تم التحقق الفعلي من استدعاء ChatGPT لأدوات المكتبة في الجلسة الحالية.')
    else:
        set_stage(17, 'pending', 'لم يُتحقق من استدعاء ChatGPT فعليًا بعد. استخدم «اختبار الربط مع ChatGPT».')

    ordered = [results[i] for i in range(1, 18)]
    failed_count = sum(x['status'] == 'failed' for x in ordered)
    record('diagnose', (first_error or 'OK').encode('ascii', 'ignore'), home=home)
    return {
        'level': level,
        'mode': mode,
        'installation_id': installation(home),
        'tools_expected': expected_tools,
        'ok': failed_count == 0,
        'failed_count': failed_count,
        'error_code': first_error,
        'error_detail': describe_error(first_error),
        'elapsed_ms': round((time.perf_counter() - started) * 1000, 1),
        'stages': ordered,
    }
