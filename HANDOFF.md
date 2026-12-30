# تسليم «المكتبة الشاملة المطورة 3.4» — التقرير الهندسي الشامل

> **تنبيه خصوصية مهم متعلق بالمستودع العام (البند 2.5 من الخطة الهندسية):**  
> يتضمن مجلد التثبيت والمستودع بيانات تشغيل ومواد مكتبية موروثة من الإصدارات السابقة تشمل: ملفات PDF داخل `database/user/custom_vault`، وقاعدتي `database/user/custom_books_ext.db` و`database/user/data.db`، وفهارس البحث وخرائط الكتب المثبتة وبيانات الطبقات. تُفصل حزمة إضافة ChatGPT (`integrations/chatgpt/`) فصلاً تاماً عن هذه الملفات ولا تضمّن أي قاعدة بيانات أو كتاب. يُرجى من مالك المستودع مراجعة الخصوصية وحقوق التوزيع لأي مواد منشورة داخل المستودع العام.

---

## 1. ملخص الإصدار 3.4 والتعديلات المنجزة

بُني الإصدار `3.4` في مجلد مستقل (`D:\Shamela-Mutawwara-3.4`) مع إبقاء الإصدار `3.3` (`D:\Shamela-Mutawwara-3.3`) غير ممسوس تماماً، وتنفيذ تطوير **منظومة MCP الاحترافية (الإصدار 3.4)** وفق مبدأ الإضافة المعيارية غير الإتلافية (`Strict Additive-Only`):

1. **إصلاح الفجوات التأسيسية (المرحلتان 2 و3):**
   - قراءة متزامنة بصفر كتابة لقواعد SQLite الحية في وضع `WAL` عبر لقطات ذاكرة ذرية مفحوصة بالـ Checksum في `security.py`، دون لمس ملفات `-wal`/`-shm` أو كتابة أي بايت على القرص (`mcp_database_write_events = 0`).
   - تهيئة كسولة غير حاجبة للـ JVM في `engine.py`، مع `BookReadinessResolver` موحد في `readiness.py`، وفصل الصفحة المطبوعة عن `pdf_page` ومنع الاستشهادات والروابط المختلقة في `metadata.py` و`citations.py`.
   - فحص ذاتي من **17 مرحلة** ومصفوفة **23 رمز خطأ عربي** في `diagnostics.py`، وتعافٍ تلقائي من الانهيار في `ipc.py` و`supervisor.py`، وعزل مخزن بيانات الاعتماد لنسخة `3.4` في `mcp_cred_store.py`.
2. **إضافة ChatGPT Desktop المحلية والوسيط الأصلي (المرحلة 4):**
   - بناء الوسيط الأصلي `ext_runtime/bin/shamela-mcp-bridge.exe` (`integrations/chatgpt/bridge-src/bridge.cpp`) عبر `Windows Named Pipe` محمية بـ `Logon SID` وتثبيت بصمة `SHA-256`.
   - حزمة الإضافة `integrations/chatgpt/` (`shamela-library` `3.4.0`) ومدير التجهيز الانتقائي `desktop_plugin.py` الذي يحفظ إضافات المستخدم الأخرى في `%USERPROFILE%\.agents\plugins\marketplace.json`.
   - تحقق فعلي شامل عبر محرك `OpenAI.Codex` (اكتشاف `17` أداة، `0` أدوات تعديل، 6 سيناريوهات E2E ناجحة).
3. **إدارة النفق الرسمي ومراقبة الصحة الحقيقية (المرحلة 5):**
   - إدارة `tunnel-client.exe` (`v0.0.23`) عبر `tunnel.py` و`health.py` و`start_shamela_tunnel.py` مع قفل منع التكرار، وتثبيت SHA-256، والتحقق من ملكية منفذ الصحة لـ `PID` العميل عبر `iphlpapi`، وإرفاق ملفي `LICENSE` و`NOTICE` الرسميين في `ext_runtime/bin/licenses/tunnel-client/`.
4. **واجهة «الذكاء» الجديدة المتوافقة مع Python 3.7.9 / Qt 5.15.2 (المرحلة 6):**
   - إعادة بناء `ui_mcp_intelligence.py` مع `mcp_controller.py` و`mcp_status_model.py` وربطها في `bootstrap.py` بهوية عملية مستقلة (`Shamela.Modified.3.4`).
   - فتح النافذة في `199.3 ms` داخل `shamela.exe` الحي، مع استمرار عمل `Supervisor` بعد إغلاق النافذة.
5. **أداة البحث بالمعنى عبر MCP (المرحلة 7):**
   - تطوير `semantic_adapter.py` وتسجيل الأداة الـ 17 (`search_semantic`) بتكافؤ **100%** مع محرك البحث بالمعنى داخل التطبيق، ودون تحميل Qt أو فتح `LayersStore()`.
6. **القبول الشامل والتراجع الانتقائي المخصص (المرحلة 8):**
   - اجتياز مصفوفة القبول الكاملة (`tests/mcp/stage8_acceptance.py` -> `tests/mcp/acceptance_3_4.json`) للبنود `20.1`–`20.11`.
   - إنشاء واختبار سكربت التراجع الانتقائي `Rollback-MCP-3.4.ps1` في نسخة معزولة (`tests/mcp/rollback_test.json`) دون المساس بـ `Rollback-Shamela.ps1` أو بيانات المستخدم.

---

## 2. قائمة الملفات المعدّلة والمضافة

### أولاً: الملفات المعدّلة (11 ملفاً موثقاً في `mcp-baseline/mcp-install-manifest-3.4.json`)
- `app/win/64/112/lib/shamela_ext/bootstrap.py` — عزل `AppUserModelID = Shamela.Modified.3.4` وربط وحدة التحكم بـ MCP والإقلاع/الإغلاق المنظم.
- `app/win/64/112/lib/shamela_ext/mcp_cred_store.py` و`ext_runtime/src/mcp_cred_store.py` — عزل مخزن الاعتماديات لمعرّف التثبيت `3.4` ومنع الكتابة فوق الأسرار عند خطأ الوصول.
- `app/win/64/112/lib/shamela_ext/ui_mcp_intelligence.py` — واجهة «الذكاء — ChatGPT» المحدثة بثلاثة مسارات ومعالج النفق الرباعي والفحص الذاتي.
- `ext_runtime/src/shamela_mcp_server.py` — نقطة دخول خادم MCP ذي الـ 17 أداة وتدعيم `stdio` / `Streamable HTTP`.
- `ext_runtime/src/start_shamela_tunnel.py` — نقطة تشغيل النفق الرسمي الموحدة مع `tunnel.py` و`health.py`.
- `Setup-And-Launch.cmd` — إنشاء اختصار سطح المكتب الخاص بالإصدار `3.4` (`المكتبة الشاملة المطورة 3.4.lnk`).
- `README.md`، `HANDOFF.md`، `CHATGPT_MCP_GUIDE_AR.md`، `ARCHITECTURE_AND_LICENSES_AR.md` — تحديث كامل لوثائق الإصدار `3.4`.

### ثانياً: أبرز الملفات المضافة (35 ملفاً ضمن بيان التثبيت + سكربتات القبول والتراجع)
- **طبقة الواجهة (`Python 3.7.9`):** `app/win/64/112/lib/shamela_ext/mcp_controller.py`، `mcp_status_model.py`.
- **حزمة خادم ومدير MCP (`Python 3.12.16`):** `ext_runtime/src/shamela_mcp/` (`__init__.py`, `access_policy.py`, `citations.py`, `config.py`, `credentials.py`, `desktop_plugin.py`, `diagnostics.py`, `engine.py`, `health.py`, `http_transport.py`, `ipc.py`, `metadata.py`, `pagination.py`, `process_manager.py`, `readiness.py`, `schemas.py`, `search.py`, `security.py`, `semantic_adapter.py`, `supervisor.py`, `tools.py`, `tunnel.py`).
- **الوسيط الأصلي وإضافة ChatGPT والتراخيص:** `ext_runtime/bin/shamela-mcp-bridge.exe`، `ext_runtime/bin/licenses/tunnel-client/{LICENSE,NOTICE}`، `integrations/chatgpt/{plugin.json,mcp.json,assets/icon.png,bridge-src/bridge.cpp,bridge-src/bridge.sha256}`.
- **التوثيق الهندسي وسكربت التراجع والاختبارات:** `docs/MCP_ARCHITECTURE_3_4_AR.md`، `docs/MCP_SECURITY_3_4_AR.md`، `docs/MCP_ACCEPTANCE_3_4_AR.md`، `Rollback-MCP-3.4.ps1`، `mcp-baseline/`، `tests/mcp/`.

---

## 3. سلامة الملفات المحمية والاعتماديات

- **سلامة الملفات المحمية (`5,701` ملفاً):** تطابقت `5,700` بصمة SHA-256 بالكامل قبل التنفيذ وبعده (الملف الوحيد المتغير هو `database/user/data.db` نتيجة تشغيل المستخدم للواجهة الحية، بينما سجّلت منظومة MCP **`0` أحداث كتابة**). بقيت `shamela.exe` و`library.zip` و`master.db` و`custom_books_ext.db` و`bridge.db` و`tunnel-client.exe` و`semantic_engine.py` و`semantic_thesaurus.py` و`layers_store.py` و`Rollback-Shamela.ps1` مطابقة بالبايت.
- **الاعتماديات والتراخيص:** لا توجد اعتماديات خارجية مطلوبة للتشغيل؛ سجل التراخيص الكامل موثق في [ARCHITECTURE_AND_LICENSES_AR.md](ARCHITECTURE_AND_LICENSES_AR.md) مع ملفي `LICENSE` و`NOTICE` الرسميين لـ `tunnel-client.exe v0.0.23`.
- **اختصار سطح المكتب:** جرى التحقق من `المكتبة الشاملة المطورة 3.4.lnk` (`tests/mcp/shortcuts.json`) بحيث يشير إلى `D:\Shamela-Mutawwara-3.4\shamela.exe` ومجلد العمل `D:\Shamela-Mutawwara-3.4\`.

---

## 4. ملخص نتائج الاختبارات والبنود غير المتحقق منها

راجع التفاصيل الكاملة في [تقرير اختبارات القبول 3.4](docs/MCP_ACCEPTANCE_3_4_AR.md):
- **المسار المحلي وCodex:** نجاح 6 سيناريوهات E2E واكتشاف `17` أداة قراءة فقط وتجهيز `shamela-library 3.4.0`.
- **النفق الرسمي:** نجاح الفحوص المحلية (تثبيت SHA-256، قفل منع التكرار، مراقب الصحة، دورة الحياة بلا تسريب)؛ **الربط السحابي الحي عبر ChatGPT Web: غير متحقق منه** لغياب بيانات اعتماد نفق OpenAI حية في الجلسة.
- **الأدوات والبحث العربي والتوثيق:** نجاح جميع الأدوات الـ 17 و22 استعلاماً عربياً وتكافؤ 100% للبحث بالمعنى واسترجاع `4,362` نتيجة متتابعة.
- **الأداء:** فتح نافذة الذكاء `199.3 ms`، اكتشاف دافئ `0.0059 s`، إقلاع بارد مع JVM `7.2623 s`، `get_page` P95 = `0.09571 s`، ذروة ذاكرة `253.68 MiB`، و30 دورة إعادة اتصال.
- **الخصوصية والتعافي والتراجع:** حجب افتراضي للكتب الشخصية، غلاف `untrusted_historical_source_data`، تعايش حي مع `WAL`، ونجاح التراجع الانتقائي المعزول (`11` ملفاً مستعاداً و`35` ملفاً محذوفاً مع حفظ إضافات المستخدم).
- **بنود مسجلة صراحةً كـ «غير متحقق منه»:** (1) المحادثة التفاعلية وإعادة تشغيل نافذة ChatGPT Desktop GUI، (2) الربط السحابي الحي عبر نفق OpenAI، (3) اختبار الاستمرارية لـ 8 ساعات (`8h Soak`).

---

## 5. التشغيل والتراجع

- **التشغيل:** من اختصار سطح المكتب **«المكتبة الشاملة المطورة 3.4»** أو `D:\Shamela-Mutawwara-3.4\shamela.exe` ثم فتح نافذة **«الذكاء»** (راجع [CHATGPT_MCP_GUIDE_AR.md](CHATGPT_MCP_GUIDE_AR.md)).
- **التراجع الانتقائي عن MCP 3.4 وحده:** أغلق المكتبة ثم نفّذ `.\Rollback-MCP-3.4.ps1` في PowerShell (أضف `-RemoveCredentials` لحذف بيانات اعتماد `3.4` الاختيارية فقط دون مساس بـ `3.3`).
- **التراجع الكامل إلى 3.3:** أغلق `3.4` وشغّل `D:\Shamela-Mutawwara-3.3\shamela.exe` المستقلة.
