@echo off
chcp 65001 >nul
echo جاري تجميع نموذج Nuqta-4B...
if not exist "ext_runtime\ocr_core\models\nuqta" mkdir "ext_runtime\ocr_core\models\nuqta"
if exist "nuqta-ocr-4b-Q4_K_M.gguf.part01" if exist "nuqta-ocr-4b-Q4_K_M.gguf.part02" (
    copy /b "nuqta-ocr-4b-Q4_K_M.gguf.part01" + "nuqta-ocr-4b-Q4_K_M.gguf.part02" "ext_runtime\ocr_core\models\nuqta\nuqta-ocr-4b-Q4_K_M.gguf"
)
for %%F in (nuqta-ocr-4b-mmproj-f16.gguf nuqta-ocr-0.8b-Q4_K_M.gguf nuqta-ocr-0.8b-mmproj-f16.gguf) do (
    if exist "%%F" move /y "%%F" "ext_runtime\ocr_core\models\nuqta\%%F"
)
echo تم تجهيز نماذج Nuqta بنجاح!
pause
