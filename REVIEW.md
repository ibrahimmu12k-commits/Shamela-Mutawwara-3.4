# مراجعة الخطة الأولى | لماذا تغيرت المواصفات؟

النتيجة الأهم أن الشريط الرئيسي والبحث ولوحة اختيار الكتب تُبنى بآليات مختلفة. تغيير شكلها كلها بقواعد عامة قد يكسر وظيفة حتى لو لم يتغير معالج النقر. المراجعة التالية مبنية على قراءة المصدر في [الالتزام المثبّت](https://github.com/ibrahimmu12k-commits/Shamela-Mutawwara-3.4/tree/26cf85e3f09ae61130eda737aa52442910252a21)، وليست تقرير تشغيل للبرنامج.

## عيوب يمكن أن تغيّر الوظيفة

| ما كان ناقصًا أو غير مناسب | الدليل من المصدر | التصحيح والاختبار |
|---|---|---|
| مساواة الجرد بقائمة الأزرار الظاهرة واستبدال الأيقونة بحرية | [الشريط](https://github.com/ibrahimmu12k-commits/Shamela-Mutawwara-3.4/blob/26cf85e3f09ae61130eda737aa52442910252a21/app/win/64/112/lib/shamela_ext/bootstrap.py#L24-L132) يعتمد على `_icon_path`، ويحتفظ بكائنات مخفية وبعضها داخل غلاف | ثبّت مفاتيح الموارد والملكية، وقارن الاختصارات وظهور القوائم والغلاف في T01 |
| تصور الشريط كأنه QToolBar قياسي يقبل الالتفاف | [إضافة الكتب](https://github.com/ibrahimmu12k-commits/Shamela-Mutawwara-3.4/blob/26cf85e3f09ae61130eda737aa52442910252a21/app/win/64/112/lib/shamela_ext/bootstrap.py#L89-L132) تعتمد على موضع البريد أو التبرع وقائمة موازية، و[المضافة](https://github.com/ibrahimmu12k-commits/Shamela-Mutawwara-3.4/blob/26cf85e3f09ae61130eda737aa52442910252a21/app/win/64/112/lib/shamela_ext/ui_added_books_tab.py#L238-L271) تستخدم FittingToolBar | اختبر أوضاع النص والقياس واتساق القائمة مع التخطيط قبل نقل أي مجموعة. T03 وT07 |
| اعتبار ✓ أمر تحديث عادي أو الاكتفاء بفحص أيقونته | [UpdateChain وUpdateToolbar](https://github.com/ibrahimmu12k-commits/Shamela-Mutawwara-3.4/blob/26cf85e3f09ae61130eda737aa52442910252a21/app/win/64/112/lib/shamela_ext/bootstrap.py#L155-L231) يفتحان مدير التنزيل | قارن النقر وCtrl+U في نافذتين، ولا تربط الاختصار من جديد. T02 |
| وضع النتائج في عمود ثالث ثابت | [البحث بالمعنى](https://github.com/ibrahimmu12k-commits/Shamela-Mutawwara-3.4/blob/26cf85e3f09ae61130eda737aa52442910252a21/app/win/64/112/lib/shamela_ext/ui_semantic_book_search.py#L278-L330) يضاف إلى صف القارئ ومجموعة أزراره | احتفظ باللوحة داخل الحاوية الحالية وقس فعليًا ما ينتقل إلى الفائض. T05 |
| اعتبار حذف الكتب عملية واحدة | [حذف المضاف](https://github.com/ibrahimmu12k-commits/Shamela-Mutawwara-3.4/blob/26cf85e3f09ae61130eda737aa52442910252a21/app/win/64/112/lib/shamela_ext/ui_added_books_tab.py#L152-L207) و[الإخلاء](https://github.com/ibrahimmu12k-commits/Shamela-Mutawwara-3.4/blob/26cf85e3f09ae61130eda737aa52442910252a21/app/win/64/112/lib/shamela_ext/ui_book_context_menu.py#L52-L110) يختلفان في الأهلية والأثر | افصل الحالتين واختبر التحديد المختلط والإلغاء الافتراضي دون المساس بكتب حقيقية. T08 |
| اعتبار إعادة فتح نافذة كإنشائها أول مرة | [الاحتفاظ بالحوارات](https://github.com/ibrahimmu12k-commits/Shamela-Mutawwara-3.4/blob/26cf85e3f09ae61130eda737aa52442910252a21/app/win/64/112/lib/shamela_ext/bootstrap.py#L298-L338) و[معالج الإغلاق](https://github.com/ibrahimmu12k-commits/Shamela-Mutawwara-3.4/blob/26cf85e3f09ae61130eda737aa52442910252a21/app/win/64/112/lib/shamela_ext/abl_bridge/downloader_ui.py#L1254-L1273) | افحص إعادة الاستخدام والعامل النشط ورفض الإغلاق. لا تضف إشارة ثانية. T03 وT04 وT12 |

## عيوب قياس وتنفيذ

| الافتراض السابق | التصحيح |
|---|---|
| مقاس 20 لكل الأيقونات و36 لكل الأهداف وتوزيع 288 + 784 + 320 على عرض 1440 | المجموع 1392 والفارق 48 غير مفسّر. استخدم مستطيل المحتوى بعد الإطار والفواصل، وقياسات 24 و18 والارتفاع التابع لزر البحث حيث عيّنها المصدر. لا تنشئ أشرطة إضافية لإكمال الرسم |
| الاعتماد على QSS وحده وعلى لون خلفية التحديد | [مفوّض النتائج](https://github.com/ibrahimmu12k-commits/Shamela-Mutawwara-3.4/blob/26cf85e3f09ae61130eda737aa52442910252a21/app/win/64/112/lib/shamela_ext/ui_semantic_book_search.py#L55-L100) يرسم مستندًا وعلامة التحديد بحدّ. اضبط ألوان المستند والمؤشر وقس الالتفاف والتشكيل، مع احترام اختيار السمة الأصلي |
| تحريك عرض اللوحة أو كل صف عند تغيير النتائج | [تغيير المقاس](https://github.com/ibrahimmu12k-commits/Shamela-Mutawwara-3.4/blob/26cf85e3f09ae61130eda737aa52442910252a21/app/win/64/112/lib/shamela_ext/ui_semantic_book_search.py#L170-L228) يعيد التخطيط، والإلغاء قد ينتظر العامل. حرّك أثر الهامش فقط ولا تتدخل في تسلسل الطلبات |
| افتراض توافر QSignalSpy داخل النسخة المنشورة | [مجلد PySide2](https://github.com/ibrahimmu12k-commits/Shamela-Mutawwara-3.4/tree/26cf85e3f09ae61130eda737aa52442910252a21/app/win/64/112/lib/PySide2) لا يُظهر QtTest.pyd في الشجرة المفحوصة. اختبر توفر الواجهات في بيئة منفصلة واعتمد على أثر الفعل الفعلي عند تعذّرها |
| ذكر نسب التحجيم فقط وإغفال التحميل المبكر | [اختبار الهوية](https://github.com/ibrahimmu12k-commits/Shamela-Mutawwara-3.4/blob/26cf85e3f09ae61130eda737aa52442910252a21/tests/ui/branding_smoke.py#L19-L96) يدعم --preload ويختبر اسم التطبيق والموارد والرجوع عند فقدها. شغّل 8 معاملات عشرية × مسارين، ثم افحص Windows بصورة مستقلة |
| تعديل أصل البداية دون حصر الملفات الناتجة | [مولّد الهوية](https://github.com/ibrahimmu12k-commits/Shamela-Mutawwara-3.4/blob/26cf85e3f09ae61130eda737aa52442910252a21/tools/build-branding.mjs#L8-L63) يستخرج seal ويعيد كتابة الريشة وملفات BGRA. اعزل إعادة التوليد وراجع فرق كل ملف |
| طلب سجل شامل مع تسليم صف عناوين فقط | أضيفت 82 نقطة تفاعل من المصدر. العدد يشمل إشارات ومسارات، وقد يتكرر العنصر. يُستكمل الجرد أثناء التشغيل |
| قياس أداء عام مع وعد مطلق بالخلو من الأخطاء | فصل عيوب المرجع عن الانحدارات الجديدة، وتحديد قياسات وتراجع وموانع قبول في TESTS.md |

كل توصية بصرية مشروطة بألا تغيّر مسار الأمر. القيود غير المحسومة تشمل ترتيب العناصر داخل الوحدات المجمعة، دعم قارئ الشاشة الفعلي، سلوك المختصرات على Windows، والقياسات تحت خطوط المستخدم. يجب إرفاق دليل لكل منها قبل اعتماد الإصدار.
