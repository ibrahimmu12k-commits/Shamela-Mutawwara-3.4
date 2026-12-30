# التوثيق المعماري الشامل وسجل الاعتماديات والتراخيص (المكتبة الشاملة المطورة 3.4)

## 1. النظرة المعمارية العامة

تعتمد **المكتبة الشاملة المطورة 3.4** مبدأ **الإضافة المعيارية الصرفة غير الإتلافية (`Strict Additive-Only Modular Extension`)** مع الفصل الصارم بين بيئتي التشغيل وقصر خادم MCP على القراءة والبحث والتوثيق العلمي فقط (`Read-Only`):

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│     طبقة الواجهة الأصلية — Python 3.7.9 + PySide2 / Qt 5.15.2 (shamela.exe)   │
│  • library.zip + محرك الشاملة الأصلي (دون أي تعديل على النواة أو القواعد)     │
│  • shamela_ext\ (bootstrap, ui_mcp_intelligence, mcp_controller,             │
│    mcp_status_model, semantic_engine, layers_store, ui_add_books, abl_bridge)│
└──────────────────────────────────────┬───────────────────────────────────────┘
                                       │ قناة إدارة داخلية خاصة (JSON UTF-8 / QProcess)
                                       ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│     طبقة مدير الربط وخادم القراءة — Python 3.12.16 المدمجة (ext_runtime\)     │
│  • shamela_mcp.supervisor : إدارة العمليات عبر Windows Job Objects وقناة IPC │
│  • shamela-mcp-bridge.exe : وسيط Windows أصلي معزول يربط stdio بـ Named Pipe │
│  • shamela_mcp_server.py  : خادم MCP للقراءة فقط (17 أداة علمية)             │
│    - SQLite Read-Only + لقطات WAL ذرية في الذاكرة بصفر كتابة على القرص       │
│    - Apache Lucene 10.6.1 + BellSoft JRE 25.0.4.1 (DirectoryReader فقط)      │
│  • tunnel-client.exe      : عميل OpenAI Secure MCP Tunnel الرسمي (v0.0.23)   │
└──────────────────────────────────────────────────────────────────────────────┘
```

---

## 2. مسارات الاتصال الثلاثة بـ ChatGPT في الإصدار 3.4

1. **المسار الأول (الافتراضي الموصى به): إضافة ChatGPT Desktop المحلية (`shamela-library` v3.4.0)**
   - لا يتطلب مفتاح OpenAI API ولا نفقاً ولا فتح أي منفذ شبكي.
   - يتصل تطبيق ChatGPT المكتبي عبر `stdio` بالوسيط المحلي `shamela-mcp-bridge.exe` الذي يتحقق من هوية جلسة المستخدم والخادم عبر `Windows Named Pipe` محمية بـ `DACL` صريحة.
2. **المسار الثاني: النفق السحابي الرسمي (`OpenAI Secure MCP Tunnel` v0.0.23)**
   - مخصص لـ `ChatGPT Web` والمحادثات السحابية عبر اتصال صادر مشفر (`Outbound HTTPS / TCP 443`) فقط دون أي منفذ وارد.
   - يُمرَّر مفتاح التشغيل المقيّد عبر بيئة معزولة لعميل النفق وحده، ويُحجب تماماً عن خادم المكتبة وسجلات التشخيص.
3. **المسار الثالث (متقدم): الاتصال المحلي المباشر (`STDIO` لـ Codex أو `Streamable HTTP` على `127.0.0.1:18755/mcp`)**
   - محصّن بتحقق `Host` و`Origin` ومصادقة `Bearer` وحماية حجم الطلبات وتحديد المعدل (`Rate Limiting`).

---

## 3. البصمات المثبتة للملفات التنفيذية في منظومة الربط (`SHA-256`)

يتحقق مدير الربط برمجياً من تطابق بصمات الملفات التنفيذية التالية قبل كل تشغيل، ويرفض التشغيل فوراً عند أي اختلاف:

| الملف التنفيذي | المسار | الحجم (بايت) | بصمة `SHA-256` المعتمدة |
|---|---|---:|---|
| **OpenAI Tunnel Client (`v0.0.23`)** | `ext_runtime\bin\tunnel-client.exe` | `26,949,120` | `c1a06b0ee0f6f5c50eef66069d97a1936188420717f20f9461e39d5f127932a4` |
| **Shamela Native MCP Bridge (`3.4.0`)** | `ext_runtime\bin\shamela-mcp-bridge.exe` | `20,992` | `5d748c21f4339380b8813707f90eaff8a575e9629424288a43531d0afe69d2e4` |

---

## 4. سجل الاعتماديات والتراخيص المصحّح والمفصّل

### أولاً: مكونات منظومة MCP وبيئة التشغيل المدمجة (`ext_runtime\`)

| المكوّن / الحزمة | الإصدار المثبت | الترخيص الرسمي الدقيق | موقع ملفات الترخيص والإشعارات |
|---|---|---|---|
| **OpenAI Tunnel Client** | `v0.0.23` | **Apache License 2.0** | `ext_runtime\bin\licenses\tunnel-client\LICENSE` و `NOTICE` |
| **MCP Python SDK (`mcp`)** | `2.3.0` | **MIT License** | `ext_runtime\python\Lib\site-packages\mcp-2.3.0.dist-info\` |
| **MCP Types (`mcp-types`)** | `2.3.0` | **MIT License** | `ext_runtime\python\Lib\site-packages\mcp_types-2.3.0.dist-info\` |
| **Pydantic** | `2.14.4` | **MIT License** | `ext_runtime\python\Lib\site-packages\pydantic-2.14.4.dist-info\` |
| **AnyIO** | `4.16.0` | **MIT License** | `ext_runtime\python\Lib\site-packages\anyio-4.16.0.dist-info\` |
| **Uvicorn** | `0.55.0` | **BSD-3-Clause License** | `ext_runtime\python\Lib\site-packages\uvicorn-0.55.0.dist-info\` |
| **Starlette** | `1.10.0` | **BSD-3-Clause License** | `ext_runtime\python\Lib\site-packages\starlette-1.10.0.dist-info\` |
| **HTTPX2 (`httpx2`)** | `2.18.0` | **BSD-3-Clause License** | `ext_runtime\python\Lib\site-packages\httpx2-2.18.0.dist-info\` |
| **JPype1** | `1.8.1` | **Apache License 2.0** | `ext_runtime\python\Lib\site-packages\jpype1-1.8.1.dist-info\` |
| **PyWin32** | `312` | **PSF License** (مع تراخيص المكونات الفرعية المرفقة بالحزمة) | `ext_runtime\python\Lib\site-packages\pywin32-312.dist-info\` |
| **Python Embedded Runtime** | `3.12.16` | **PSF License Version 2** | `ext_runtime\python\LICENSE.txt` |
| **Apache Lucene** (مرفق بالمكتبة) | `10.6.1` | **Apache License 2.0** | `app\lucene\` |
| **BellSoft Liberica JRE** (مرفق) | `25.0.4.1` | **GPLv2 with Classpath Exception** | `app\win\64\jre\` |

### ثانياً: مكونات استخراج النصوص التراثية وOCR المدمجة مسبقاً (`ext_runtime\ocr_core\`)

| المكوّن / النموذج | الإصدار | الترخيص | المسار داخل `ext_runtime\` |
|---|---|---|---|
| **Nuqta-Arabic-OCR-4B / 0.8B GGUF** | `Q4_K_M` + `mmproj-f16` | **Apache License 2.0** | `ocr_core\models\nuqta\LICENSE` |
| **nuqta-ocr** | `0.4.0` | **Apache License 2.0** | `python\Lib\site-packages\nuqta\` |
| **misraj-ai/qalam** | `0.1.3` | **MIT / Apache-2.0** | `python\Lib\site-packages\qalam\` |
| **llama.cpp (`llama-server.exe` Vulkan)** | `b13714` | **MIT License** (+ LLVM OpenMP) | `bin\llama\LICENSE-LLVM-OpenMP` |
| **Waraqa OCR ONNX** | `0.1.2` | **Apache License 2.0** | `ocr_core\waraqa\LICENSE` و `NOTICE` |
| **PaddleOCR-v5-ar & Tesseract LSTM** | `v5` / `ara_best` | **Apache License 2.0** | `ocr_core\tessdata\LICENSE` |
| **PyMuPDF (`fitz`)** | `1.26.7` | **AGPL-3.0** (استخدام محلي شخصي) | `python\Lib\site-packages\pymupdf\` |

---

## 5. الفصل القانوني الصارم للتراخيص وحقوق الملكية

1. **استقلال حزمة الربط (`shamela_mcp` و`integrations\chatgpt\`):** الشيفرة الإضافية الجديدة الخاصة بمنظومة ربط MCP والوسيط المحلي `shamela-mcp-bridge.exe` مفصولة معمارياً وقانونياً عن نواة المكتبة الشاملة الأصلية وعن محتوى الكتب.
2. **نواة المكتبة الشاملة الأصلية (`shamela.exe` و`library.zip`):** بقيت دون أي تعديل أو فك حزم أو مساس بملفاتها، وتخضع لشروط وحقوق الجهة المالكة للمكتبة الشاملة الأصلية.
3. **الكتب وقواعد البيانات وملفات `PDF`:** لا تمنح تراخيص البرمجيات المفتوحة المذكورة أعلاه أي رخصة لإعادة نشر أو توزيع الكتب أو ملفات `PDF` الشخصية أو قواعد البيانات المحلية التي تخضع لحقوق مؤلفيها ودور نشرها.
