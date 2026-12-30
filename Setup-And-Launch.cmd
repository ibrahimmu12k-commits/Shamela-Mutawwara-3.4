@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
title المكتبة الشيعية الشاملة 3.5
cd /d "%~dp0"

echo ============================================================
echo   المكتبة الشيعية الشاملة 3.5 - التجهيز والتشغيل التلقائي
echo ============================================================
echo.

set "NUQTA_DIR=%~dp0ext_runtime\ocr_core\models\nuqta"
if not exist "%NUQTA_DIR%" mkdir "%NUQTA_DIR%"

REM 1. Assemble optional Nuqta GPU models if present in current folder or Downloads
if not exist "%NUQTA_DIR%\nuqta-ocr-4b-Q4_K_M.gguf" if exist "nuqta-ocr-4b-Q4_K_M.gguf.part01" if exist "nuqta-ocr-4b-Q4_K_M.gguf.part02" (
    call "%~dp0Assemble-Nuqta-Models.cmd" <nul
)
set "DL_DIR=%USERPROFILE%\Downloads"
for %%D in ("%~dp0." "%DL_DIR%") do (
    if not exist "%NUQTA_DIR%\nuqta-ocr-4b-Q4_K_M.gguf" if exist "%%~D\nuqta-ocr-4b-Q4_K_M.gguf" copy /b "%%~D\nuqta-ocr-4b-Q4_K_M.gguf" "%NUQTA_DIR%\" >nul
    if not exist "%NUQTA_DIR%\nuqta-ocr-4b-Q4_K_M.gguf" (
        if exist "%%~D\nuqta-ocr-4b-Q4_K_M.gguf.part01" if exist "%%~D\nuqta-ocr-4b-Q4_K_M.gguf.part02" (
            echo [*] جاري تجميع نموذج Nuqta-4B من %%~D ...
            copy /b "%%~D\nuqta-ocr-4b-Q4_K_M.gguf.part01" + "%%~D\nuqta-ocr-4b-Q4_K_M.gguf.part02" "%NUQTA_DIR%\nuqta-ocr-4b-Q4_K_M.gguf" >nul
        )
    )
    for %%F in (nuqta-ocr-4b-mmproj-f16.gguf nuqta-ocr-0.8b-Q4_K_M.gguf nuqta-ocr-0.8b-mmproj-f16.gguf) do (
        if not exist "%NUQTA_DIR%\%%F" if exist "%%~D\%%F" (
            echo [*] جاري نقل %%F إلى مجلد النماذج...
            copy /b "%%~D\%%F" "%NUQTA_DIR%\%%F" >nul
        )
    )
)

REM 2. Create Desktop shortcut for v3.5
echo [*] جاري إنشاء اختصار المكتبة الشيعية الشاملة 3.5 على سطح المكتب...
set "SHAMELA_SHORTCUT_HOME=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ws = New-Object -ComObject WScript.Shell; " ^
  "$desk = [Environment]::GetFolderPath('Desktop'); " ^
  "$sc = $ws.CreateShortcut((Join-Path $desk 'المكتبة الشيعية الشاملة 3.5.lnk')); " ^
  "$sc.TargetPath = Join-Path $env:SHAMELA_SHORTCUT_HOME 'shamela.exe'; " ^
  "$sc.WorkingDirectory = $env:SHAMELA_SHORTCUT_HOME; " ^
  "$sc.IconLocation = (Join-Path $env:SHAMELA_SHORTCUT_HOME 'app\win\64\112\lib\shamela_ext\branding\quill.ico') + ',0'; " ^
  "$sc.Description = 'المكتبة الشيعية الشاملة 3.5 — منظومة MCP المطورة للربط المباشر مع ChatGPT + قراءة التراث + البحث بالمعنى'; " ^
  "$sc.Save()"

echo [*] جاري تشغيل المكتبة الشيعية الشاملة 3.5...
start "" "%~dp0shamela.exe"
exit /b 0
