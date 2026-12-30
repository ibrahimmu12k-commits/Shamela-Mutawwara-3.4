# التوثيق الهندسي لمعمارية منظومة MCP في «المكتبة الشاملة المطورة 3.4»

## 1. المبادئ الحاكمة

بُنيت منظومة الربط في الإصدار `3.4` وفق أربعة ضوابط معمارية صارمة:
1. **الإضافة المعيارية غير الإتلافية (`Strict Additive-Only`):** عدم تعديل `shamela.exe` أو `library.zip` أو `JRE` أو `Lucene` أو وحدات البحث والطبقات الأصلية (`semantic_engine.py`, `semantic_thesaurus.py`, `layers_store.py`, `shamela_sync.py`).
2. **الفصل الكامل بين بيئتي التشغيل:**
   - **طبقة الواجهة (`app\win\64\112\lib\shamela_ext\`):** متوافقة 100% مع `Python 3.7.9` و`PySide2 / Qt 5.15.2`، وتقتصر مسؤوليتها على عرض الحالة الحية وإرسال أوامر الإدارة غير المتزامنة عبر `QProcess`.
   - **طبقة التشغيل الخارجية (`ext_runtime\src\shamela_mcp\`):** تعمل على `Python 3.12.16` المدمجة مع `MCP SDK 2.3.0` و`JPype1 1.8.1` و`PyWin32 312`.
3. **قراءة صرفة بصفر كتابة على القرص:** لا تفتح أدوات MCP أي اتصال كتابة على قواعد البيانات أو فهارس Lucene، ولا تنشئ ملفات `-wal` أو `-shm` جانبية، وتعمل بالتوازي الكامل أثناء تشغيل `shamela.exe`.
4. **الحالة الحقيقية للاتصال:** لا تُعلن حالة `VERIFIED` بمجرد تشغيل عملية الخادم أو النفق، بل تتدرج عبر 17 حالة موثقة ولا تصل إلى `VERIFIED` إلا بعد وصول استدعاء فعلي في الجيل الحالي للعملية.

---

## 2. خريطة الوحدات البرمجية

### أولاً: طبقة الواجهة (`Python 3.7.9` + `Qt 5.15.2`)
- `bootstrap.py`: يعزل هوية العملية (`AppUserModelID = Shamela.Modified.3.4`) ويربط زر «الذكاء» ويدعم الإقلاع التلقائي الاختياري والإغلاق المنظم للمدير عند خروج التطبيق.
- `mcp_controller.py`: يدير عملية `shamela_mcp.supervisor` عبر قناة رسائل `JSON UTF-8` مفصولة بأسطر دون تجميد حلقة أحداث Qt، ويستمر بالعمل عند إغلاق نافذة «الذكاء».
- `mcp_status_model.py`: يترجم حالات الاتصال الـ 17 ومصفوفة الأخطاء الـ 23 ومراحل الفحص الـ 17 إلى رسائل وإجراءات تصحيحية عربية.
- `ui_mcp_intelligence.py`: واجهة عربية RTL مبسطة تضم المسارين الأساسيين ومعالج النفق الرباعي، وزر «ربط المكتبة الآن»، واختبار الربط الفعلي، والفحص الذاتي، وثلاثة أقسام قابلة للطي (الخصوصية ونطاق الكتب، الإعدادات المتقدمة، تفاصيل التشخيص).
- `mcp_cred_store.py`: طبقة توافق آمنة معزولة بمعرّف التثبيت الخاص بنسخة `3.4` لا تقرأ أسرار `3.3` القديمة ولا تستبدل الأسرار عند تعطل المخزن.

### ثانياً: طبقة المدير والنقل والوسيط (`Python 3.12.16` + `Native C++`)
- `supervisor.py`: المنسق المركزي الوحيد للعمليات وسياسات القنوات وحالات الاتصال الـ 17 والتعافي التلقائي عند انهيار أي عملية تابعة.
- `process_manager.py`: ينشئ العمليات في وضع معلّق (`CREATE_SUSPENDED`) ويلحقها بكائن `Windows Job Object` يحمل `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` قبل استئنافها لضمان صفر عمليات يتيمة، مع بيئة متغيرات منقّاة (`clean_env`).
- `ipc.py` + `ext_runtime\bin\shamela-mcp-bridge.exe` (`integrations\chatgpt\bridge-src\bridge.cpp`): قناة `\\.\pipe\ShamelaMCP-<installation_id>-<session_id>` محمية بـ `DACL` مقيّدة بـ `Logon SID` لجلسة المستخدم الحالية، مع تحقق متبادل من معرف الجلسة وهوية العملية وبصمة `SHA-256` للوسيط.
- `desktop_plugin.py` + `integrations\chatgpt\`: تجهيز حزمة `shamela-library` (`3.4.0`) والدمج والإزالة الانتقائية داخل `%USERPROFILE%\.agents\plugins\marketplace.json`.
- `tunnel.py` + `health.py` + `start_shamela_tunnel.py`: إدارة عميل النفق الرسمي `tunnel-client.exe` (`v0.0.23`) بدون Shell، وقفل منع التكرار `Local\ShamelaMCP.Tunnel.<digest>`، ومراقبة نقاط الصحة الثماني على `127.0.0.1` مع التحقق من ملكية المنفذ لـ `PID` العميل.
- `http_transport.py`: خادم `Streamable HTTP` محلي عديم الحالة (`stateless_http=True`) على `127.0.0.1` حصراً.
- `diagnostics.py`: محرك الفحص الذاتي ذو الـ 17 مرحلة (السريع والكامل) وسجل الأحداث الدائري المنقّى.

### ثالثاً: محرك القراءة والأدوات العلمية الـ 17
- `security.py`: طبقة فتح SQLite الآمنة؛ تستخدم مقبض منع الكتابة مع `mode=ro&immutable=1` عند غياب كاتب حي، وتبني لقطة ذاكرة ذرية متسقة تطبق إطارات `WAL` المعتمدة والمفحوصة بالـ Checksum في `:memory:` عند فتح القاعدة من واجهة `shamela.exe`، مع `PRAGMA query_only=ON` و`trusted_schema=OFF` ومفوّض `set_authorizer` للقراءة فقط.
- `engine.py`: إدارة تهيئة JVM الكسولة غير الحاجبة لاكتشاف الأدوات، وإدارة مراجع `DirectoryReader` (`incRef` / `decRef` / `openIfChanged`).
- `readiness.py`: `BookReadinessResolver` الموحد لتحديد جاهزية الكتب العشر (`READY`, `CATALOG_ONLY`, `INDEXING`, إلخ) عبر `master.db` و`bridge.db` و`custom_books_ext.db` وخرائط الكتب وفهرس Lucene.
- `metadata.py` و`citations.py`: `PageMetadataReader` الموحد لقراءة `page.pdf_page` (كتب ABL) و`services.pdf_page` والطبقة الرابعة (الكتب الشخصية)، و`CitationResolver` لمنع الروابط غير الموثقة والتحقق من بصمات المصادر.
- `pagination.py` و`search.py`: مؤشرات متابعة موقّعة بـ `HMAC-SHA256` ومرتبطة بالاستعلام والنطاق والسياسة وجيل الفهرس، مع البحث العباري المطبّع والحرفي الصارم (`strict_characters`) والصرفي (`MorphologyAnalyzer` بدون قفل جذور).
- `semantic_adapter.py`: محول البحث بالمعنى في نطاق كتاب واحد، يعيد استخدام خوارزميات ومعجم `semantic_thesaurus.py` دون تحميل Qt أو استدعاء `LayersStore()`.
- `schemas.py` و`tools.py`: عقود Pydantic الصارمة (`extra='forbid'`, `strict=True`) وتسجيل الأدوات الـ 17 مع الغلاف البنيوي `untrusted_historical_source_data`.
