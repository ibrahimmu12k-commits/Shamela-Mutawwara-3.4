# -*- coding: utf-8 -*-
"""Shamela 3.4 Intelligence ('الذكاء — ChatGPT') Dialog (Python 3.7.9 + PySide2 / Qt 5.15.2).

Implements Section 12 of ENGINEERING_PLAN_AR.md:
  - Arabic RTL simplified layout matching Shamela's visual identity.
  - Primary paths: 'تطبيق ChatGPT على هذا الجهاز (موصى به)' & 'ChatGPT عبر الإنترنت' (4-step wizard).
  - Single primary button: 'ربط المكتبة الآن', honest live 17-state checklist, 'اختبار الربط مع ChatGPT',
    'فحص وإصلاح' (17-stage diagnostics), and 'إيقاف الربط'.
  - Collapsible sections: 'الخصوصية ونطاق الكتب', 'الإعدادات المتقدمة' (Codex TOML + HTTP + Bearer rotation
    with warning & 30s conditional clipboard clear), and 'تفاصيل التشخيص'.
"""
from __future__ import print_function

import os
import subprocess

from qtpy.QtCore import Qt, QTimer, QUrl
from qtpy.QtGui import QDesktopServices
from qtpy.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
import customs

from shamela_ext import shamela_sync
from shamela_ext.mcp_controller import get_mcp_controller, maybe_autostart_mcp, shutdown_mcp_supervisor
from shamela_ext.mcp_status_model import (
    build_status_checklist,
    format_diagnostics_lines,
    translate_error,
    translate_state,
)


def stop_local_mcp_http():
    """Shutdown hook called by bootstrap.py when Shamela exits."""
    shutdown_mcp_supervisor()


def autostart_mcp_if_enabled():
    """Optional startup hook called by bootstrap.py after main window settles."""
    maybe_autostart_mcp()


def _parse_int_list(text):
    out = []
    for part in str(text or "").replace("،", ",").split(","):
        s = part.strip()
        if s.isdigit():
            val = int(s)
            if val > 0 and val not in out:
                out.append(val)
    return out


class _CollapsibleSection(QWidget):
    def __init__(self, title, parent=None):
        super(_CollapsibleSection, self).__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(4)
        self._title = title
        self.toggle_btn = QPushButton("▸  " + title)
        self.toggle_btn.setCheckable(True)
        self.toggle_btn.setChecked(False)
        try:
            from shamela_ext import ui_design_tokens
            if ui_design_tokens.is_design_layer_enabled():
                ui_design_tokens.style_push_button(self.toggle_btn, variant="collapsible")
            else:
                self.toggle_btn.setStyleSheet("text-align: right; font-weight: bold; padding: 6px 10px;")
        except Exception:
            self.toggle_btn.setStyleSheet("text-align: right; font-weight: bold; padding: 6px 10px;")
        self.toggle_btn.toggled.connect(self._on_toggled)
        lay.addWidget(self.toggle_btn)

        self.content = QFrame(self)
        self.content.setFrameShape(QFrame.StyledPanel)
        self.content.setVisible(False)
        self.body_layout = QVBoxLayout(self.content)
        self.body_layout.setContentsMargins(12, 10, 12, 10)
        self.body_layout.setSpacing(8)
        lay.addWidget(self.content)

    def _on_toggled(self, checked):
        self.toggle_btn.setText(("▾  " if checked else "▸  ") + self._title)
        self.content.setVisible(bool(checked))

    def set_expanded(self, expanded):
        self.toggle_btn.setChecked(bool(expanded))


class McpIntelligenceDialog(customs.CustomDialog):
    def __init__(self, parent=None):
        super(McpIntelligenceDialog, self).__init__(
            parent, fixed=False, geometry_name="shamela_mcp_34_dialog", icon=":/icons/ai.png"
        )
        self.setWindowTitle("الذكاء — ChatGPT")
        self.setLayoutDirection(Qt.RightToLeft)
        self.resize(680, 660)

        self.home = os.path.abspath(shamela_sync.get_shamela_home())
        self.ctrl = get_mcp_controller()
        self._prefs = {
            "preferred_mode": "desktop",
            "auto_connect": False,
            "privacy_notice_ack": False,
            "http_port": 18755,
        }
        self._clipboard_secret = None
        self._clipboard_timer = QTimer(self)
        self._clipboard_timer.setSingleShot(True)
        self._clipboard_timer.timeout.connect(self._clear_secret_clipboard_if_unchanged)
        self._loading_policy_ui = False

        self._build_ui()
        self._wire_signals()

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        outer.addWidget(scroll, 1)

        container = QWidget()
        container.setLayoutDirection(Qt.RightToLeft)
        root = QVBoxLayout(container)
        root.setContentsMargins(12, 8, 12, 12)
        root.setSpacing(12)
        scroll.setWidget(container)

        # 1. Header & Mode Selection Card
        hero = QGroupBox("الذكاء — ChatGPT")
        hero_lay = QVBoxLayout(hero)
        hero_lay.setSpacing(8)

        lbl_head = QLabel("<span style='font-size:15pt; font-weight:bold;'>اربط مكتبتك مع ChatGPT</span>")
        lbl_sub = QLabel("ابحث في كتبك واسترجع النصوص مع توثيق مصادرها العلمية دون رفع قاعدة المكتبة.")
        lbl_sub.setWordWrap(True)
        hero_lay.addWidget(lbl_head)
        hero_lay.addWidget(lbl_sub)

        self.rb_desktop = QRadioButton("تطبيق ChatGPT على هذا الجهاز (موصى به — بدون مفتاح API أو نفق)")
        self.rb_tunnel = QRadioButton("ChatGPT عبر الإنترنت (للمتصفح والمحادثات السحابية عبر النفق الرسمي)")
        self.rb_desktop.setChecked(True)
        hero_lay.addWidget(self.rb_desktop)
        hero_lay.addWidget(self.rb_tunnel)

        # Desktop quick guide box
        self.desktop_guide_box = QFrame()
        self.desktop_guide_box.setFrameShape(QFrame.StyledPanel)
        dg_lay = QVBoxLayout(self.desktop_guide_box)
        dg_lay.setContentsMargins(10, 8, 10, 8)
        self.lbl_desktop_steps = QLabel(
            "<b>خطوات الإعداد لأول مرة:</b><br>"
            "١. اضغط «ربط المكتبة الآن» لتجهيز الإضافة وتشغيل قناة القراءة.<br>"
            "٢. افتح تطبيق ChatGPT الحديث على Windows وانتقل إلى قسم الإضافات (Plugins).<br>"
            "٣. اختر المصدر المحلي وثبّت إضافة <b>«المكتبة الشاملة»</b>، ثم افتح محادثة محلية جديدة."
        )
        self.lbl_desktop_steps.setWordWrap(True)
        dg_lay.addWidget(self.lbl_desktop_steps)
        hero_lay.addWidget(self.desktop_guide_box)

        # 4-Step Tunnel Wizard Box (hidden unless rb_tunnel checked)
        self.tunnel_wizard_box = QFrame()
        self.tunnel_wizard_box.setFrameShape(QFrame.StyledPanel)
        self.tunnel_wizard_box.setVisible(False)
        tw_lay = QVBoxLayout(self.tunnel_wizard_box)
        tw_lay.setContentsMargins(10, 8, 10, 8)
        tw_lay.setSpacing(6)

        lbl_w1 = QLabel(
            "<b>المرحلة ١ — التحقق من الحساب:</b> يتطلب إضافة خادم مخصص عبر الويب حسابًا أو مساحة عمل "
            "تتيح الإضافات المخصصة في ChatGPT وصلاحيتَي القراءة والاستخدام للنفق."
        )
        lbl_w1.setWordWrap(True)
        tw_lay.addWidget(lbl_w1)

        lbl_w2 = QLabel("<b>المرحلة ٢ — إعداد النفق ومفتاح التشغيل المقيّد:</b>")
        tw_lay.addWidget(lbl_w2)

        links_row = QHBoxLayout()
        btn_open_tunnels = QPushButton("فتح إدارة الأنفاق")
        btn_open_tunnels.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl("https://platform.openai.com/settings/organization/tunnels"))
        )
        btn_open_keys = QPushButton("فتح مفاتيح التشغيل")
        btn_open_keys.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl("https://platform.openai.com/settings/organization/api-keys"))
        )
        btn_open_plugins = QPushButton("فتح إضافات ChatGPT")
        btn_open_plugins.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://chatgpt.com/plugins")))
        links_row.addWidget(btn_open_tunnels)
        links_row.addWidget(btn_open_keys)
        links_row.addWidget(btn_open_plugins)
        tw_lay.addLayout(links_row)

        self.ed_tunnel_id = QLineEdit()
        self.ed_tunnel_id.setLayoutDirection(Qt.LeftToRight)
        self.ed_tunnel_id.setPlaceholderText("معرّف النفق (مثال: tunnel_0123456789abcdef0123456789abcdef)")
        tw_lay.addWidget(self.ed_tunnel_id)

        self.ed_tunnel_key = QLineEdit()
        self.ed_tunnel_key.setLayoutDirection(Qt.LeftToRight)
        self.ed_tunnel_key.setEchoMode(QLineEdit.Password)
        self.ed_tunnel_key.setPlaceholderText("مفتاح التشغيل المقيّد (Runtime API Key — يُحفظ في مخزن Windows فقط)")
        tw_lay.addWidget(self.ed_tunnel_key)

        save_tun_row = QHBoxLayout()
        self.btn_save_tunnel = QPushButton("المرحلة ٣ — حفظ وفحص إعداد النفق")
        self.lbl_tunnel_cfg_note = QLabel("")
        self.lbl_tunnel_cfg_note.setWordWrap(True)
        save_tun_row.addWidget(self.btn_save_tunnel)
        save_tun_row.addWidget(self.lbl_tunnel_cfg_note, 1)
        tw_lay.addLayout(save_tun_row)

        lbl_w4 = QLabel(
            "<b>المرحلة ٤ — الإضافة داخل ChatGPT Web:</b> افتح Plugins ← (+) ← Add custom MCP server "
            "← اختر Connection: Tunnel وحدد النفق ← راجع التنبيه وثبّت الإضافة."
        )
        lbl_w4.setWordWrap(True)
        tw_lay.addWidget(lbl_w4)
        hero_lay.addWidget(self.tunnel_wizard_box)

        # Single Primary Button: «ربط المكتبة الآن»
        self.btn_connect = QPushButton("ربط المكتبة الآن")
        self.btn_connect.setMinimumHeight(38)
        try:
            from shamela_ext import ui_design_tokens
            if ui_design_tokens.is_design_layer_enabled():
                ui_design_tokens.style_push_button(self.btn_connect, variant="primary")
            else:
                self.btn_connect.setStyleSheet("font-size: 11pt; font-weight: bold; padding: 6px 18px;")
        except Exception:
            self.btn_connect.setStyleSheet("font-size: 11pt; font-weight: bold; padding: 6px 18px;")
        hero_lay.addWidget(self.btn_connect)
        root.addWidget(hero)

        # 2. Live Connection Status Card
        status_grp = QGroupBox("حالة الاتصال")
        st_lay = QVBoxLayout(status_grp)
        st_lay.setSpacing(6)

        self.lbl_state_badge = QLabel("<b>الربط غير مفعّل</b>")
        self.lbl_state_desc = QLabel("اختر مسار الاتصال ثم اضغط «ربط المكتبة الآن» للبدء.")
        self.lbl_state_desc.setWordWrap(True)
        st_lay.addWidget(self.lbl_state_badge)
        st_lay.addWidget(self.lbl_state_desc)

        self.lbl_error_box = QLabel("")
        self.lbl_error_box.setWordWrap(True)
        self.lbl_error_box.setVisible(False)
        try:
            from shamela_ext import ui_design_tokens
            if ui_design_tokens.is_design_layer_enabled():
                ui_design_tokens.style_status_banner(self.lbl_error_box, kind="warning")
            else:
                self.lbl_error_box.setStyleSheet(
                    "background-color: #fff4e5; color: #663c00; border: 1px solid #e6b800; border-radius: 4px; padding: 8px;"
                )
        except Exception:
            self.lbl_error_box.setStyleSheet(
                "background-color: #fff4e5; color: #663c00; border: 1px solid #e6b800; border-radius: 4px; padding: 8px;"
            )
        st_lay.addWidget(self.lbl_error_box)

        self.lbl_checklist = QLabel("")
        self.lbl_checklist.setWordWrap(True)
        st_lay.addWidget(self.lbl_checklist)

        # Connection test prompt helper box (shown when user clicks «اختبار الربط مع ChatGPT»)
        self.test_prompt_frame = QFrame()
        self.test_prompt_frame.setFrameShape(QFrame.StyledPanel)
        self.test_prompt_frame.setVisible(False)
        tp_lay = QVBoxLayout(self.test_prompt_frame)
        tp_lay.setContentsMargins(8, 8, 8, 8)
        lbl_tp_hint = QLabel("<b>اختبار الربط الحقيقي:</b> انسخ الطلب التالي وأرسله في محادثة ChatGPT للتحقق الفعلي:")
        lbl_tp_hint.setWordWrap(True)
        tp_lay.addWidget(lbl_tp_hint)
        self.ed_test_prompt = QPlainTextEdit()
        self.ed_test_prompt.setReadOnly(True)
        self.ed_test_prompt.setMaximumHeight(64)
        self.ed_test_prompt.setPlainText(
            "استخدم إضافة المكتبة الشاملة وحدها، واستدعِ أداة health_check، ثم أخبرني بحالة خادم المكتبة وعدد الكتب المتاحة ورمز اختبار الاتصال إن وجد."
        )
        tp_lay.addWidget(self.ed_test_prompt)
        btn_copy_tp = QPushButton("نسخ نص الاختبار إلى الحافظة")
        btn_copy_tp.clicked.connect(lambda: QApplication.clipboard().setText(self.ed_test_prompt.toPlainText()))
        tp_lay.addWidget(btn_copy_tp)
        st_lay.addWidget(self.test_prompt_frame)

        act_row = QHBoxLayout()
        self.btn_test_conn = QPushButton("اختبار الربط مع ChatGPT")
        self.btn_diagnose = QPushButton("فحص وإصلاح")
        self.btn_disconnect = QPushButton("إيقاف الربط")
        act_row.addWidget(self.btn_test_conn)
        act_row.addWidget(self.btn_diagnose)
        act_row.addWidget(self.btn_disconnect)
        st_lay.addLayout(act_row)
        root.addWidget(status_grp)

        # 3. Collapsible Section A: Privacy & Book Scope (Section 12.5)
        self.sec_privacy = _CollapsibleSection("الخصوصية ونطاق الكتب", self)
        pv_lay = self.sec_privacy.body_layout

        lbl_pv_note = QLabel(
            "تُفرض هذه السياسات داخل خادم القراءة نفسه على جميع الأدوات، وتُفصل بين الربط المحلي وربط النفق السحابي."
        )
        lbl_pv_note.setWordWrap(True)
        pv_lay.addWidget(lbl_pv_note)

        ch_row = QHBoxLayout()
        ch_row.addWidget(QLabel("نطاق السياسة المعروضة:"))
        self.cmb_policy_channel = QComboBox()
        self.cmb_policy_channel.addItem("الاتصال المحلي (تطبيق هذا الجهاز / Codex / HTTP)", "local")
        self.cmb_policy_channel.addItem("الاتصال السحابي (النفق الرسمي لـ ChatGPT Web)", "tunnel")
        ch_row.addWidget(self.cmb_policy_channel, 1)
        pv_lay.addLayout(ch_row)

        self.chk_public = QCheckBox("السماح بالبحث في الكتب العامة المثبتة")
        self.chk_public.setChecked(True)
        self.chk_personal = QCheckBox("السماح بالبحث في الكتب الشخصية المضافة (محجوب افتراضيًا)")
        self.chk_raw = QCheckBox("السماح باسترجاع النص الخام قبل التصحيح")
        self.chk_history = QCheckBox("السماح باسترجاع سجل التصحيحات")
        self.chk_chunks = QCheckBox("السماح بقراءة الكتاب على دفعات متتابعة")
        self.chk_autoconnect = QCheckBox("تشغيل الربط تلقائيًا مع فتح المكتبة")
        for chk in (
            self.chk_public,
            self.chk_personal,
            self.chk_raw,
            self.chk_history,
            self.chk_chunks,
            self.chk_autoconnect,
        ):
            pv_lay.addWidget(chk)

        pv_lay.addWidget(QLabel("استبعاد كتب محددة من المشاركة (حدد من القائمة أو اكتب المعرّفات مفصولة بفواصل):"))
        self.lst_books_exclude = QListWidget()
        self.lst_books_exclude.setMaximumHeight(110)
        pv_lay.addWidget(self.lst_books_exclude)

        inc_row = QHBoxLayout()
        inc_row.addWidget(QLabel("حصر الوصول بمعرّفات كتب محددة فقط (اختياري):"))
        self.ed_include_ids = QLineEdit()
        self.ed_include_ids.setPlaceholderText("اتركه فارغًا لإتاحة جميع الكتب المسموحة أعلاه")
        inc_row.addWidget(self.ed_include_ids, 1)
        pv_lay.addLayout(inc_row)

        exc_row = QHBoxLayout()
        exc_row.addWidget(QLabel("معرّفات مستبعدة إضافية:"))
        self.ed_exclude_ids = QLineEdit()
        self.ed_exclude_ids.setPlaceholderText("مثال: 500001, 500002")
        exc_row.addWidget(self.ed_exclude_ids, 1)
        pv_lay.addLayout(exc_row)

        self.btn_save_policy = QPushButton("حفظ سياسة الخصوصية")
        pv_lay.addWidget(self.btn_save_policy)
        root.addWidget(self.sec_privacy)

        # 4. Collapsible Section B: Advanced Settings (Sections 4.3, 6.5, 16.3)
        self.sec_advanced = _CollapsibleSection("الإعدادات المتقدمة", self)
        adv_lay = self.sec_advanced.body_layout

        adv_lay.addWidget(QLabel("<b>إعداد عميل محلي مباشر (Codex / STDIO):</b>"))
        self.ed_codex_toml = QPlainTextEdit()
        self.ed_codex_toml.setReadOnly(True)
        self.ed_codex_toml.setLayoutDirection(Qt.LeftToRight)
        self.ed_codex_toml.setMaximumHeight(130)
        self.ed_codex_toml.setPlainText(self._build_codex_toml())
        adv_lay.addWidget(self.ed_codex_toml)

        toml_btns = QHBoxLayout()
        btn_copy_toml = QPushButton("نسخ إعداد TOML لـ Codex")
        btn_copy_toml.clicked.connect(lambda: QApplication.clipboard().setText(self.ed_codex_toml.toPlainText()))
        btn_copy_stdio = QPushButton("نسخ أمر STDIO المباشر")
        btn_copy_stdio.clicked.connect(lambda: QApplication.clipboard().setText(self._build_stdio_cmdline()))
        self.btn_remove_plugin = QPushButton("إزالة إضافة سطح المكتب المحلية")
        toml_btns.addWidget(btn_copy_toml)
        toml_btns.addWidget(btn_copy_stdio)
        toml_btns.addWidget(self.btn_remove_plugin)
        adv_lay.addLayout(toml_btns)

        adv_lay.addWidget(QLabel("<b>خادم Streamable HTTP المحلي (127.0.0.1 فقط):</b>"))
        http_row = QHBoxLayout()
        http_row.addWidget(QLabel("المنفذ المحلي:"))
        self.spn_http_port = QSpinBox()
        self.spn_http_port.setRange(1024, 65535)
        self.spn_http_port.setValue(18755)
        http_row.addWidget(self.spn_http_port)
        self.btn_start_http = QPushButton("تشغيل HTTP المحلي")
        self.btn_copy_bearer = QPushButton("نسخ رمز المصادقة (Bearer)")
        self.btn_rotate_bearer = QPushButton("تدوير رمز المصادقة")
        http_row.addWidget(self.btn_start_http)
        http_row.addWidget(self.btn_copy_bearer)
        http_row.addWidget(self.btn_rotate_bearer)
        adv_lay.addLayout(http_row)

        cred_row = QHBoxLayout()
        self.btn_forget_tunnel = QPushButton("نسيان بيانات اعتماد النفق")
        self.btn_forget_all = QPushButton("مسح جميع بيانات اعتماد MCP")
        cred_row.addWidget(self.btn_forget_tunnel)
        cred_row.addWidget(self.btn_forget_all)
        adv_lay.addLayout(cred_row)
        root.addWidget(self.sec_advanced)

        # 5. Collapsible Section C: Diagnostics Details (Section 13.1)
        self.sec_diag = _CollapsibleSection("تفاصيل التشخيص (١٧ مرحلة)", self)
        dg_sec_lay = self.sec_diag.body_layout

        self.ed_diag_report = QPlainTextEdit()
        self.ed_diag_report.setReadOnly(True)
        self.ed_diag_report.setMinimumHeight(170)
        self.ed_diag_report.setPlainText("اضغط «فحص وإصلاح» لتشغيل الفحص الذاتي الكامل المكوّن من ١٧ مرحلة.")
        dg_sec_lay.addWidget(self.ed_diag_report)

        self.btn_export_diag = QPushButton("تصدير تقرير تشخيص منقّى من الأسرار")
        dg_sec_lay.addWidget(self.btn_export_diag)
        root.addWidget(self.sec_diag)
        root.addStretch(1)

        self._render_status(self.ctrl.last_status)

        try:
            from shamela_ext import ui_design_tokens
            ui_design_tokens.style_dialog_surface(self, role="mcp_dialog")
            for b in (
                self.btn_test_conn, self.btn_diagnose, self.btn_save_tunnel,
                self.btn_save_policy, self.btn_start_http, self.btn_copy_bearer,
                self.btn_rotate_bearer, self.btn_export_diag,
            ):
                ui_design_tokens.style_push_button(b, variant="secondary")
            for b in (self.btn_disconnect, self.btn_remove_plugin, self.btn_forget_tunnel, self.btn_forget_all):
                ui_design_tokens.style_push_button(b, variant="danger")
        except Exception:
            pass

    def _wire_signals(self):
        self.rb_desktop.toggled.connect(self._on_mode_radio_changed)
        self.rb_tunnel.toggled.connect(self._on_mode_radio_changed)
        self.btn_connect.clicked.connect(self._on_connect_clicked)
        self.btn_disconnect.clicked.connect(lambda: self.ctrl.send_action("disconnect"))
        self.btn_diagnose.clicked.connect(self._on_diagnose_clicked)
        self.btn_test_conn.clicked.connect(self._on_test_connection_clicked)
        self.btn_save_tunnel.clicked.connect(self._on_save_tunnel_clicked)
        self.cmb_policy_channel.currentIndexChanged.connect(self._load_selected_channel_policy)
        self.btn_save_policy.clicked.connect(self._on_save_policy_clicked)
        self.chk_autoconnect.toggled.connect(self._on_autoconnect_toggled)
        self.btn_remove_plugin.clicked.connect(self._on_remove_plugin_clicked)
        self.btn_start_http.clicked.connect(self._on_start_http_clicked)
        self.btn_copy_bearer.clicked.connect(self._on_copy_bearer_clicked)
        self.btn_rotate_bearer.clicked.connect(self._on_rotate_bearer_clicked)
        self.btn_forget_tunnel.clicked.connect(lambda: self._on_forget_credentials("tunnel"))
        self.btn_forget_all.clicked.connect(lambda: self._on_forget_credentials("all"))
        self.btn_export_diag.clicked.connect(self._on_export_diag_clicked)

        self.ctrl.status_updated.connect(self._render_status)
        self.ctrl.diagnostics_ready.connect(self._render_diagnostics)

    def _build_stdio_cmdline(self):
        exe = os.path.join(self.home, "ext_runtime", "python", "python.exe")
        srv = os.path.join(self.home, "ext_runtime", "src", "shamela_mcp_server.py")
        return subprocess.list2cmdline([exe, "-B", "-X", "utf8", srv, "--shamela-home", self.home, "--transport", "stdio"])

    def _build_codex_toml(self):
        exe = os.path.join(self.home, "ext_runtime", "python", "python.exe")
        srv = os.path.join(self.home, "ext_runtime", "src", "shamela_mcp_server.py")
        return (
            "[mcp_servers.shamela]\n"
            "command = '{}'\n"
            "args = [\n"
            "    '-B',\n"
            "    '-X',\n"
            "    'utf8',\n"
            "    '{}',\n"
            "    '--shamela-home',\n"
            "    '{}',\n"
            "    '--transport',\n"
            "    'stdio'\n"
            "]\n"
            "startup_timeout_sec = 45\n"
            "tool_timeout_sec = 60\n"
            "enabled = true"
        ).format(exe, srv, self.home)

    def _selected_primary_mode(self):
        return "tunnel" if self.rb_tunnel.isChecked() else "desktop"

    def _on_mode_radio_changed(self):
        is_tun = self.rb_tunnel.isChecked()
        self.tunnel_wizard_box.setVisible(is_tun)
        self.desktop_guide_box.setVisible(not is_tun)

    def refresh_status(self):
        """Called non-blockingly when opening or focusing the dialog."""
        self.ctrl.send_action("get_preferences", callback=self._on_preferences_loaded)
        self.ctrl.send_action("get_status")
        if self.ctrl.last_diagnostics is None:
            self.ctrl.send_action("diagnose", {"level": "quick", "mode": self._selected_primary_mode()})
        self._load_selectable_books()
        self._load_selected_channel_policy()

    def _on_preferences_loaded(self, msg):
        prefs = msg.get("preferences")
        if not isinstance(prefs, dict):
            return
        self._prefs.update(prefs)
        if prefs.get("preferred_mode") == "tunnel":
            self.rb_tunnel.setChecked(True)
        elif prefs.get("preferred_mode") == "desktop":
            self.rb_desktop.setChecked(True)
        self._loading_policy_ui = True
        try:
            self.chk_autoconnect.setChecked(bool(prefs.get("auto_connect", False)))
            if prefs.get("http_port"):
                self.spn_http_port.setValue(int(prefs["http_port"]))
        finally:
            self._loading_policy_ui = False

    def _confirm_privacy_notice_if_needed(self):
        if self._prefs.get("privacy_notice_ack"):
            return True
        box = QMessageBox(self)
        box.setWindowTitle("تنبيه الخصوصية وحدود التشغيل المحلي")
        box.setIcon(QMessageBox.Information)
        box.setText(
            "تبقى جميع الكتب وقواعد البيانات وفهارس البحث وملفات PDF الأصلية داخل جهازك فقط، "
            "ولا ترفع المكتبة الشاملة أي قاعدة بيانات إلى خادم خارجي.\n\n"
            "مع ذلك، فإن استخدام ChatGPT نفسه يتطلب اتصالًا بالإنترنت، وتنتقل المقاطع النصية المسترجعة "
            "التي يطلبها النموذج للإجابة عن أسئلتك إلى خدمات OpenAI وتخضع لإعدادات حسابك هناك.\n"
            "الكتب الشخصية محجوبة افتراضيًا حتى تفعّل مشاركتها بنفسك من قسم الخصوصية.\n\n"
            "هل توافق على متابعة تفعيل الربط؟"
        )
        btn_yes = box.addButton("موافق ومتابعة الربط", QMessageBox.AcceptRole)
        box.addButton("إلغاء", QMessageBox.RejectRole)
        box.exec_()
        if box.clickedButton() != btn_yes:
            return False
        self._prefs["privacy_notice_ack"] = True
        self.ctrl.send_action("set_preferences", {"preferences": {"privacy_notice_ack": True}})
        return True

    def _on_connect_clicked(self):
        if not self._confirm_privacy_notice_if_needed():
            return
        mode = self._selected_primary_mode()
        if mode == "tunnel":
            tid = self.ed_tunnel_id.text().strip()
            key = self.ed_tunnel_key.text().strip()
            if tid and key:
                def _after_cfg(res):
                    if not res.get("error_code"):
                        self.ed_tunnel_key.clear()
                        self.ctrl.send_action("start_tunnel", {"mode": "tunnel"})

                self.ctrl.send_action(
                    "configure_tunnel",
                    {"mode": "tunnel", "tunnel_id": tid, "api_key": key, "verify": False},
                    callback=_after_cfg,
                )
                return
            self.ctrl.send_action("start_tunnel", {"mode": "tunnel"})
        else:
            self.ctrl.send_action("connect", {"mode": "desktop", "auto_prepare_plugin": True})

    def _on_save_tunnel_clicked(self):
        tid = self.ed_tunnel_id.text().strip()
        key = self.ed_tunnel_key.text().strip()
        self.lbl_tunnel_cfg_note.setText("جارٍ التحقق من الصيغة وتشغيل الفحص المسبق…")

        def _done(res):
            if res.get("error_code"):
                msg_pair = translate_error(res.get("error_code"), res.get("error_detail"))
                self.lbl_tunnel_cfg_note.setText(msg_pair[0] if msg_pair else "تعذر حفظ بيانات النفق.")
            else:
                self.ed_tunnel_key.clear()
                self.lbl_tunnel_cfg_note.setText("تم التحقق وحفظ البيانات في مخزن أسرار Windows بنجاح.")

        self.ctrl.send_action(
            "configure_tunnel",
            {"mode": "tunnel", "tunnel_id": tid, "api_key": key, "verify": False},
            callback=_done,
        )

    def _on_test_connection_clicked(self):
        def _ready(res):
            if not res.get("error_code"):
                prompt = res.get("prompt_ar")
                if prompt:
                    self.ed_test_prompt.setPlainText(prompt)
                self.test_prompt_frame.setVisible(True)

        self.ctrl.send_action("prepare_connection_test", callback=_ready)

    def _on_diagnose_clicked(self):
        self.sec_diag.set_expanded(True)
        self.ed_diag_report.setPlainText("جارٍ تنفيذ الفحص الذاتي الكامل المكوّن من ١٧ مرحلة…")
        mode = self.ctrl.last_status.get("mode") or self._selected_primary_mode()

        def _after_diag(res):
            diag = res.get("diagnostics") or {}
            # Safe automatic repair: if desktop plugin is missing while in desktop mode, prepare owned files
            if mode == "desktop" and diag.get("ok"):
                st16 = next((x for x in (diag.get("stages") or []) if x.get("stage") == 16), None)
                if st16 and st16.get("status") == "pending":
                    self.ctrl.send_action("prepare_desktop_plugin")

        self.ctrl.send_action("diagnose", {"level": "full", "mode": mode}, callback=_after_diag)

    def _load_selectable_books(self):
        def _fill(res):
            books = res.get("books")
            if not isinstance(books, list):
                return
            self.lst_books_exclude.clear()
            for b in books:
                bid = b.get("book_id")
                tag = " [كتاب شخصي]" if b.get("is_personal") else ""
                item = QListWidgetItem("{} — {}{}".format(bid, b.get("book_name") or "", tag))
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Unchecked)
                item.setData(Qt.UserRole, int(bid))
                self.lst_books_exclude.addItem(item)
            self._load_selected_channel_policy()

        self.ctrl.send_action("list_selectable_books", callback=_fill)

    def _load_selected_channel_policy(self, *_args):
        ch = self.cmb_policy_channel.currentData() or "local"

        def _apply(res):
            pol = res.get("policy")
            if not isinstance(pol, dict):
                return
            self._loading_policy_ui = True
            try:
                self.chk_public.setChecked(bool(pol.get("public", True)))
                self.chk_personal.setChecked(bool(pol.get("personal", False)))
                self.chk_raw.setChecked(bool(pol.get("raw", False)))
                self.chk_history.setChecked(bool(pol.get("history", False)))
                self.chk_chunks.setChecked(bool(pol.get("chunks", False)))
                inc = pol.get("include") or []
                exc = set(pol.get("exclude") or [])
                self.ed_include_ids.setText(", ".join(str(x) for x in inc))
                listed_ids = set()
                for i in range(self.lst_books_exclude.count()):
                    it = self.lst_books_exclude.item(i)
                    bid = int(it.data(Qt.UserRole))
                    listed_ids.add(bid)
                    it.setCheckState(Qt.Checked if bid in exc else Qt.Unchecked)
                extra_exc = [x for x in sorted(exc) if x not in listed_ids]
                self.ed_exclude_ids.setText(", ".join(str(x) for x in extra_exc))
            finally:
                self._loading_policy_ui = False

        self.ctrl.send_action("get_policy", {"channel": ch}, callback=_apply)

    def _on_save_policy_clicked(self):
        ch = self.cmb_policy_channel.currentData() or "local"
        checked_exc = []
        for i in range(self.lst_books_exclude.count()):
            it = self.lst_books_exclude.item(i)
            if it.checkState() == Qt.Checked:
                checked_exc.append(int(it.data(Qt.UserRole)))
        for extra_id in _parse_int_list(self.ed_exclude_ids.text()):
            if extra_id not in checked_exc:
                checked_exc.append(extra_id)
        policy_payload = {
            "public": bool(self.chk_public.isChecked()),
            "personal": bool(self.chk_personal.isChecked()),
            "raw": bool(self.chk_raw.isChecked()),
            "history": bool(self.chk_history.isChecked()),
            "chunks": bool(self.chk_chunks.isChecked()),
            "include": _parse_int_list(self.ed_include_ids.text()),
            "exclude": checked_exc,
        }

        def _saved(res):
            if not res.get("error_code"):
                QMessageBox.information(self, "الخصوصية ونطاق الكتب", "تم حفظ سياسة الخصوصية بنجاح.")

        self.ctrl.send_action("set_policy", {"channel": ch, "policy": policy_payload}, callback=_saved)

    def _on_autoconnect_toggled(self, checked):
        if self._loading_policy_ui:
            return
        if checked and not self._confirm_privacy_notice_if_needed():
            self._loading_policy_ui = True
            self.chk_autoconnect.setChecked(False)
            self._loading_policy_ui = False
            return
        self._prefs["auto_connect"] = bool(checked)
        self.ctrl.send_action("set_preferences", {"preferences": {"auto_connect": bool(checked)}})

    def _on_remove_plugin_clicked(self):
        def _removed(res):
            if not res.get("error_code"):
                QMessageBox.information(
                    self,
                    "إزالة الإضافة المحلية",
                    "أُزيلت ملفات إضافة المكتبة الشاملة وسجلها فقط مع الحفاظ التام على بقية إضافاتك.",
                )

        self.ctrl.send_action("remove_desktop_plugin", callback=_removed)

    def _on_start_http_clicked(self):
        if not self._confirm_privacy_notice_if_needed():
            return
        port = int(self.spn_http_port.value())
        self.ctrl.send_action("start_local_http", {"mode": "http", "port": port})

    def _on_copy_bearer_clicked(self):
        # Section 16.3: Show explicit warning before copying local secret & auto-clear clipboard after 30s if unchanged
        warn = QMessageBox.question(
            self,
            "تنبيه أمني قبل نسخ رمز المصادقة",
            "سيُنسخ رمز المصادقة المحلي (Bearer) إلى الحافظة لمدة ٣٠ ثانية ثم يُمسح تلقائيًا إذا لم يتغير محتوى الحافظة.\n"
            "انتبه إلى أن سجل الحافظة في النظام أو برامج المزامنة قد تحتفظ بنسخة منه.\n\n"
            "هل تريد متابعة النسخ؟",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if warn != QMessageBox.Yes:
            return

        def _got_token(res):
            tok = res.get("token")
            if tok:
                self._clipboard_secret = str(tok)
                QApplication.clipboard().setText(self._clipboard_secret)
                self._clipboard_timer.start(30000)

        self.ctrl.send_action("get_local_token", callback=_got_token)

    def _clear_secret_clipboard_if_unchanged(self):
        if not self._clipboard_secret:
            return
        cb = QApplication.clipboard()
        if cb.text() == self._clipboard_secret:
            cb.clear()
        self._clipboard_secret = None

    def _on_rotate_bearer_clicked(self):
        def _rotated(res):
            if not res.get("error_code"):
                QMessageBox.information(self, "تدوير رمز المصادقة", "تم توليد رمز مصادقة محلي جديد وحفظه في مخزن Windows.")

        self.ctrl.send_action("rotate_local_token", callback=_rotated)

    def _on_forget_credentials(self, kind):
        def _forgotten(res):
            if not res.get("error_code"):
                QMessageBox.information(self, "بيانات الاعتماد", "تم حذف بيانات الاعتماد المحددة من مخزن Windows.")

        self.ctrl.send_action("forget_credentials", {"kind": kind}, callback=_forgotten)

    def _on_export_diag_clicked(self):
        def _exported(res):
            if res.get("exported"):
                QMessageBox.information(
                    self,
                    "تصدير تقرير التشخيص",
                    "تم حفظ تقرير التشخيص المنقّى من الأسرار والمسارات ({}) في مجلد بيانات المستخدم.".format(
                        res.get("report_name", "diagnostics-report.json")
                    ),
                )

        self.ctrl.send_action("export_diagnostics", callback=_exported)

    def _render_diagnostics(self, diag):
        self.ed_diag_report.setPlainText(format_diagnostics_lines(diag))

    def changeEvent(self, event):
        super(McpIntelligenceDialog, self).changeEvent(event)
        try:
            from qtpy.QtCore import QEvent
            if event.type() in (QEvent.ApplicationPaletteChange, QEvent.PaletteChange, QEvent.StyleChange):
                if hasattr(self, "ctrl") and hasattr(self, "lbl_state_badge"):
                    self._render_status(self.ctrl.last_status)
        except Exception:
            pass

    def _render_status(self, st):
        state = st.get("state") or "DISABLED"
        label_ar, tone, desc_ar = translate_state(state)
        try:
            from shamela_ext import ui_design_tokens
            if ui_design_tokens.is_design_layer_enabled():
                tok = ui_design_tokens.get_tokens(palette=self.palette())
                palette_map = {
                    "verified": tok["accent"],
                    "ready": tok["accent"],
                    "progress": tok["accent"],
                    "warning": tok["ink"],
                    "error": tok["danger"],
                    "neutral": tok["secondary"],
                }
            else:
                palette_map = {
                    "verified": "#125b55",
                    "ready": "#1b5e20",
                    "progress": "#0d47a1",
                    "warning": "#8a5300",
                    "error": "#b71c1c",
                    "neutral": "#424242",
                }
        except Exception:
            palette_map = {
                "verified": "#125b55",
                "ready": "#1b5e20",
                "progress": "#0d47a1",
                "warning": "#8a5300",
                "error": "#b71c1c",
                "neutral": "#424242",
            }
        color = palette_map.get(tone, palette_map["neutral"])
        self.lbl_state_badge.setText(
            "<span style='font-size:12pt; font-weight:bold; color:{};'>● {}</span>".format(color, label_ar)
        )
        self.lbl_state_desc.setText(desc_ar)

        err_code = st.get("error_code")
        err_pair = translate_error(err_code, st.get("error_detail"))
        if err_pair:
            self.lbl_error_box.setText("<b>{}:</b> {}".format(err_pair[0], err_pair[1]))
            self.lbl_error_box.setVisible(True)
        else:
            self.lbl_error_box.setVisible(False)

        checklist = build_status_checklist(st)
        self.lbl_checklist.setText("<br>".join("{}  {}".format(ic, txt) for ic, txt in checklist))

        connected = state not in ("DISABLED", "CHECKING", "RUNTIME_READY", "STOPPING", "ERROR")
        self.btn_disconnect.setEnabled(state != "DISABLED")
        self.btn_test_conn.setEnabled(connected)
        if state == "VERIFIED":
            self.test_prompt_frame.setVisible(False)
