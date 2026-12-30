# -*- coding: utf-8 -*-
"""Arabic status & error translation model for Shamela 3.4 MCP UI (Python 3.7.9 compatible)."""
from __future__ import print_function

# Section 12.3: All 17 connection states -> (arabic_label, badge_tone, explanation_ar)
STATE_TRANSLATIONS = {
    "DISABLED": (
        "الربط غير مفعّل",
        "neutral",
        "اختر مسار الاتصال ثم اضغط «ربط المكتبة الآن» للبدء.",
    ),
    "CHECKING": (
        "جارٍ فحص المكتبة",
        "progress",
        "يتحقق البرنامج من سلامة بيئة التشغيل وقواعد البيانات والفهارس.",
    ),
    "RUNTIME_READY": (
        "بيئة التشغيل جاهزة",
        "ready",
        "اجتازت مكونات البحث والقراءة الفحص الأولي وهي جاهزة للتشغيل.",
    ),
    "PREPARING_PLUGIN": (
        "جارٍ تجهيز الإضافة",
        "progress",
        "تُجهّز الآن حزمة «المكتبة الشاملة» المحلية لتطبيق ChatGPT على جهازك.",
    ),
    "WAITING_FOR_INSTALL": (
        "بانتظار تثبيت الإضافة في ChatGPT",
        "warning",
        "افتح تطبيق ChatGPT الحديث وثبّت إضافة «المكتبة الشاملة» من المصدر المحلي.",
    ),
    "WAITING_FOR_CLIENT": (
        "جاهز، بانتظار اتصال ChatGPT",
        "ready",
        "خادم القراءة المحلي في وضع الاستعداد؛ افتح محادثة في ChatGPT واستدعِ الإضافة.",
    ),
    "CONNECTING": (
        "جارٍ إنشاء الاتصال",
        "progress",
        "تُنشأ الآن قناة الاتصال المحلية المحمية مع خادم المكتبة.",
    ),
    "TUNNEL_READY": (
        "النفق جاهز",
        "ready",
        "تم تشغيل عميل النفق الرسمي محليًا، وبانتظار اكتمال الاتصال بخدمة OpenAI.",
    ),
    "POLLING": (
        "الاتصال بخدمة OpenAI يعمل",
        "ready",
        "النفق متصل بخدمة OpenAI وبانتظار استدعاء أدوات المكتبة من ChatGPT.",
    ),
    "MCP_DISCOVERED": (
        "تم اكتشاف خادم المكتبة",
        "ready",
        "نجحت مصافحة البروتوكول بين العميل وخادم المكتبة المحلي.",
    ),
    "TOOLS_DISCOVERED": (
        "تم التعرف على أدوات البحث",
        "ready",
        "اكتشف العميل أدوات البحث والقراءة والتوثيق بنجاح. نفّذ «اختبار الربط مع ChatGPT» للتأكيد النهائي.",
    ),
    "VERIFIED": (
        "نجح اختبار الربط مع ChatGPT",
        "verified",
        "تأكد وصول استدعاء فعلي من العميل إلى خادم المكتبة في الجلسة الحالية.",
    ),
    "DEGRADED": (
        "الاتصال يعمل جزئيًا",
        "warning",
        "الاتصال قائم مع غياب مكوّن اختياري أو محدودية في قائمة الأدوات؛ راجع تفاصيل التشخيص.",
    ),
    "RECONNECTING": (
        "جارٍ استعادة الاتصال",
        "progress",
        "انقطع الاتصال مؤقتًا؛ يجري الآن استعادته تلقائيًا دون تدخل منك.",
    ),
    "ACTION_REQUIRED": (
        "يحتاج الربط إلى إجراء منك",
        "warning",
        "راجع التوجيه الظاهر أدناه لاستكمال الإعداد أو تحديث الصلاحيات.",
    ),
    "ERROR": (
        "تعذر تشغيل الربط",
        "error",
        "توقف التشغيل بسبب خلل يتطلب الفحص؛ اضغط «فحص وإصلاح» لعرض السبب والعلاج.",
    ),
    "STOPPING": (
        "جارٍ إيقاف الاتصال",
        "progress",
        "يُغلق الآن الاتصال وتُحرَّر جميع العمليات التابعة بأمان.",
    ),
}

# Section 13.2: All 23 canonical error codes + operational codes
ERROR_TRANSLATIONS = {
    "RUNTIME_MISSING": (
        "بيئة تشغيل المكتبة غير مكتملة",
        "تحقق من سلامة ملفات المكتبة واستعد المكوّن المفقود.",
    ),
    "MCP_IMPORT_FAILED": (
        "تعذر تحميل مكونات الربط",
        "تحقق من سلامة حزم Python المدمجة في ext_runtime.",
    ),
    "JVM_LOAD_FAILED": (
        "تعذر تشغيل محرك البحث",
        "تحقق من وجود مجلد Java المدمج (JRE) داخل المكتبة.",
    ),
    "INDEX_MISSING": (
        "فهرس البحث غير متاح",
        "استكمل فهرسة الكتب من واجهة المكتبة الأصلية أولًا.",
    ),
    "INDEX_UPDATING": (
        "المكتبة تستكمل تحديث الفهرس",
        "انتظر لحظات حتى تكتمل المزامنة ثم أعد الفحص.",
    ),
    "DB_BUSY": (
        "قاعدة البيانات مشغولة مؤقتًا",
        "انتظر انتهاء العملية الجارية في المكتبة ثم أعد المحاولة.",
    ),
    "DB_SCHEMA_UNSUPPORTED": (
        "بنية قاعدة الكتاب غير مدعومة",
        "راجع تفاصيل التشخيص لمعرفة الكتاب المتأثر واستبعاده عند الحاجة.",
    ),
    "HTTP_PORT_BUSY": (
        "منفذ الاتصال مستخدم",
        "اختر منفذًا محليًا بديلًا في قسم «الإعدادات المتقدمة» ثم أعد التشغيل.",
    ),
    "PLUGIN_NOT_INSTALLED": (
        "إضافة الشاملة غير مثبتة",
        "اضغط «ربط المكتبة الآن» لتجهيز الإضافة ثم ثبّتها من قسم Plugins في تطبيق ChatGPT.",
    ),
    "LOCAL_EXECUTION_UNAVAILABLE": (
        "المحادثة الحالية لا تدعم التشغيل المحلي",
        "افتح محادثة محلية في تطبيق ChatGPT الحديث أو استخدم خيار «ChatGPT عبر الإنترنت».",
    ),
    "TUNNEL_BINARY_INVALID": (
        "ملف عميل النفق لا يطابق الإصدار المعتمد",
        "تم منع التشغيل حمايةً لجهازك؛ استعد ملف tunnel-client.exe الأصلي المعتمد.",
    ),
    "TUNNEL_ID_INVALID": (
        "معرّف النفق غير صحيح",
        "أدخل معرّف نفق صحيحًا يبدأ بـ tunnel_ وفق الصيغة الرسمية.",
    ),
    "TUNNEL_UNAUTHORIZED": (
        "مفتاح التشغيل غير صالح",
        "حدّث مفتاح التشغيل المقيّد في إعدادات النفق واحفظه مجددًا.",
    ),
    "TUNNEL_FORBIDDEN": (
        "حساب التشغيل يفتقر إلى الصلاحيات",
        "تأكد من منح المفتاح صلاحيتَي Tunnels Read وUse في منصة OpenAI.",
    ),
    "TUNNEL_ASSOCIATION_REQUIRED": (
        "النفق غير مرتبط بمساحة ChatGPT",
        "افتح إعدادات الأنفاق في OpenAI واربط النفق بمساحة عمل ChatGPT المقصودة.",
    ),
    "NETWORK_OFFLINE": (
        "لا يوجد اتصال بالإنترنت",
        "تحقق من اتصال الشبكة؛ سيُستأنف الاتصال تلقائيًا عند عودته.",
    ),
    "TLS_FAILED": (
        "تعذر التحقق من الاتصال المشفر",
        "راجع شهادات النظام أو إعدادات الوكيل وجدار الحماية.",
    ),
    "MCP_INITIALIZATION_REQUIRED": (
        "يحتاج خادم المكتبة إلى إعادة التهيئة",
        "أعد إرسال الطلب أو افتح محادثة جديدة في ChatGPT لإتمام المصافحة.",
    ),
    "TOOLS_DISCOVERY_FAILED": (
        "تعذر التعرف على أدوات المكتبة",
        "اضغط «فحص وإصلاح» للتحقق من جاهزية الأدوات ومحرك البحث.",
    ),
    "CREDENTIAL_ERROR": (
        "تعذر الوصول إلى مخزن أسرار Windows",
        "تحقق من خدمة Windows Credential Manager وصلاحيات حساب المستخدم.",
    ),
    "POLICY_DENIED": (
        "هذا الكتاب غير متاح للاتصال الحالي",
        "راجع قسم «الخصوصية ونطاق الكتب» لتعديل صلاحيات الكتب المسموح بها.",
    ),
    "CURSOR_EXPIRED": (
        "انتهت صلاحية متابعة البحث",
        "ابدأ عملية بحث جديدة في ChatGPT.",
    ),
    "PAGE_NOT_FOUND": (
        "الصفحة المطلوبة غير موجودة",
        "تحقق من رقم الصفحة ضمن فهرس الكتاب المحلي.",
    ),
    "TUNNEL_ALREADY_RUNNING": (
        "هذا النفق مستخدم حاليًا بواسطة نسخة أخرى من المكتبة",
        "أوقف الاتصال السابق أو استخدم نفقًا مستقلًا.",
    ),
    "BRIDGE_BINARY_INVALID": (
        "ملف الوسيط المحلي لا يطابق البصمة المعتمدة",
        "تم منع التشغيل؛ استعد ملف الوسيط المعتمد للمكتبة.",
    ),
    "CREDENTIAL_NOT_FOUND": (
        "لم تُحفظ بيانات اعتماد النفق بعد",
        "أدخل معرّف النفق ومفتاح التشغيل المقيّد في الخطوة الثانية ثم اضغط «حفظ وفحص».",
    ),
    "DISCONNECT_FIRST": (
        "يلزم إيقاف الربط النشط أولًا",
        "اضغط «إيقاف الربط» قبل تعديل بيانات الاعتماد أو تدوير الرمز.",
    ),
    "NOT_CONNECTED": (
        "الربط غير مشغّل حاليًا",
        "اضغط «ربط المكتبة الآن» أولًا قبل بدء اختبار الاتصال.",
    ),
    "PLUGIN_MARKETPLACE_INVALID": (
        "تعذر قراءة ملف سوق الإضافات المحلي",
        "تحقق من سلامة ملف .agents/plugins/marketplace.json في مجلد المستخدم.",
    ),
    "PLUGIN_NAME_CONFLICT": (
        "يوجد تعارض في اسم إضافة المكتبة الشاملة",
        "توجد إضافة أخرى بالاسم نفسه؛ أزل التعارض يدويًا دون مساس بإضافاتك الأخرى.",
    ),
}

STAGE_STATUS_ICONS = {
    "passed": "✓",
    "failed": "✗",
    "warning": "!",
    "pending": "◌",
    "skipped": "—",
}


def translate_state(state_code):
    return STATE_TRANSLATIONS.get(
        str(state_code or "DISABLED"),
        ("حالة غير معروفة", "neutral", "اضغط «فحص وإصلاح» لتحديث حالة الربط."),
    )


def translate_error(error_code, error_detail=None):
    if not error_code:
        return None
    if isinstance(error_detail, dict) and error_detail.get("message_ar"):
        return (
            str(error_detail.get("message_ar")),
            str(error_detail.get("action_ar") or ""),
        )
    if error_code in ERROR_TRANSLATIONS:
        return ERROR_TRANSLATIONS[error_code]
    if str(error_code).startswith("CREDENTIAL_"):
        return ERROR_TRANSLATIONS["CREDENTIAL_ERROR"]
    return ("حدث خطأ أثناء إدارة الربط", "اضغط «فحص وإصلاح» لمراجعة التفاصيل.")


def build_status_checklist(status_dict):
    st = status_dict or {}
    state = st.get("state") or "DISABLED"
    mode = st.get("mode") or "desktop"
    runtime_ok = bool(st.get("runtime_ready", True))
    catalog_ok = bool(st.get("catalog_ready", True))
    index_ok = bool(st.get("index_ready", True))
    verified = bool(st.get("client_verified", False))
    tools_disc = bool(st.get("tools_discovered", False))
    tools_exp = st.get("tools_expected") or 17

    items = [
        ("✓" if runtime_ok else "✗", "بيئة التشغيل جاهزة" if runtime_ok else "بيئة التشغيل تحتاج إلى فحص"),
        ("✓" if catalog_ok else "✗", "قواعد البيانات متاحة للقراءة الآمنة" if catalog_ok else "تعذر قراءة قواعد البيانات"),
        ("✓" if index_ok else "✗", "محرك البحث جاهز" if index_ok else "فهرس البحث غير متاح"),
    ]

    if mode == "desktop":
        plug_ok = bool(st.get("plugin_installed"))
        items.append((
            "✓" if plug_ok else "◌",
            "الإضافة المحلية مجهزة لتطبيق ChatGPT" if plug_ok else "الإضافة المحلية ستُجهز عند الضغط على «ربط المكتبة الآن»",
        ))
    elif mode == "tunnel":
        tun_active = state in ("TUNNEL_READY", "POLLING", "MCP_DISCOVERED", "TOOLS_DISCOVERED", "VERIFIED")
        items.append((
            "✓" if tun_active else "◌",
            "النفق الرسمي نشط ومتصل" if tun_active else "النفق الرسمي غير نشط حاليًا",
        ))
    else:
        http_active = state in ("WAITING_FOR_CLIENT", "MCP_DISCOVERED", "TOOLS_DISCOVERED", "VERIFIED")
        port = st.get("http_port") or 18755
        items.append((
            "✓" if http_active else "◌",
            "خادم HTTP المحلي يستمع على 127.0.0.1:{}".format(port) if http_active else "خادم HTTP المحلي متوقف",
        ))

    if verified:
        items.append(("✓", "نجح اختبار الربط الفعلي مع ChatGPT في هذه الجلسة"))
    elif tools_disc:
        items.append(("✓", "تم التعرف على {} أداة بحث وقراءة (بانتظار اختبار التحقق)".format(tools_exp)))
    elif state in ("WAITING_FOR_CLIENT", "POLLING", "TUNNEL_READY", "MCP_DISCOVERED"):
        items.append(("◌", "بانتظار أول اتصال فعلي من ChatGPT"))
    else:
        items.append(("◌", "الاتصال غير مفعّل حاليًا"))

    return items


def format_diagnostics_lines(diag_report):
    if not isinstance(diag_report, dict):
        return "لم يُنفّذ الفحص الذاتي بعد."
    lines = []
    for item in diag_report.get("stages") or []:
        icon = STAGE_STATUS_ICONS.get(item.get("status"), "•")
        num = item.get("stage")
        title = item.get("title_ar") or ""
        detail = item.get("detail_ar") or ""
        lines.append("[{}] {}. {} — {}".format(icon, num, title, detail))
    elapsed = diag_report.get("elapsed_ms")
    if elapsed is not None:
        lines.append("")
        lines.append("اكتمل الفحص ({}) في {} مللي ثانية.".format(diag_report.get("level", "full"), elapsed))
    return "\n".join(lines)
