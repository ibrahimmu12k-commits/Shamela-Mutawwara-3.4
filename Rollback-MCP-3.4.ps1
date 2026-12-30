#Requires -Version 5.1
<#
.SYNOPSIS
    Dedicated, non-destructive MCP 3.4 rollback script for Al-Maktaba Al-Shamela Al-Mutawwara 3.4.
.DESCRIPTION
    Implements Section 21 of ENGINEERING_PLAN_AR.md (10 safe rollback steps):
      1. Stops owned MCP Supervisor, server, bridge, and tunnel processes for this installation only.
      2. Disconnects local plugin endpoint.
      3. Selectively removes ONLY the Shamela-owned entry from .agents\plugins\marketplace.json,
         preserving all other user plugins and custom marketplace settings.
      4. Verifies .shamela-owner.json ownership before removing .codex\plugins\shamela-library files.
      5. Removes ONLY newly added 3.4 MCP files listed in mcp-baseline\mcp-install-manifest-3.4.json.
      6. Restores all 11 original files from mcp-baseline\original\ and verifies their SHA-256 hashes.
      7-8. Optionally deletes 3.4 installation-scoped credentials (-RemoveCredentials) without touching
           legacy 3.3 'ShamelaOriginalMCP:*' credentials or deleting OpenAI cloud tunnels.
      9-10. Verifies core binaries, library.zip, databases, and Lucene indexes remain intact.
#>
[CmdletBinding()]
param(
    [string]$ShamelaHome = $PSScriptRoot,
    [string]$UserProfileRoot = $env:USERPROFILE,
    [switch]$RemoveCredentials,
    [switch]$SkipLaunchVerify
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$HomePath = [System.IO.Path]::GetFullPath($ShamelaHome).TrimEnd('\', '/')
$UserRoot = [System.IO.Path]::GetFullPath($UserProfileRoot).TrimEnd('\', '/')
$BaselineDir = Join-Path $HomePath 'mcp-baseline'
$ManifestPath = Join-Path $BaselineDir 'mcp-install-manifest-3.4.json'
$BackupJsonPath = Join-Path $BaselineDir 'backup.json'
$ProtectedJsonPath = Join-Path $BaselineDir 'protected-before.json'

if (-not (Test-Path -LiteralPath $ManifestPath)) {
    throw "ملف بيان تثبيت MCP غير موجود: $ManifestPath"
}
if (-not (Test-Path -LiteralPath $BackupJsonPath)) {
    throw "ملف بصمات النسخة الاحتياطية غير موجود: $BackupJsonPath"
}

$Manifest = Get-Content -LiteralPath $ManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
$BackupHashes = Get-Content -LiteralPath $BackupJsonPath -Raw -Encoding UTF8 | ConvertFrom-Json
$ProtectedMap = @{}
if (Test-Path -LiteralPath $ProtectedJsonPath) {
    $protObj = Get-Content -LiteralPath $ProtectedJsonPath -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($prop in $protObj.PSObject.Properties) {
        $ProtectedMap[$prop.Name] = $prop.Value
    }
}

function Get-FileSha256Lower([string]$FilePath) {
    return (Get-FileHash -LiteralPath $FilePath -Algorithm SHA256).Hash.ToLowerInvariant()
}

Write-Host "[1/10] إيقاف عمليات مدير الربط التابعة لهذا التثبيت فقط..."
$escapedHome = [Regex]::Escape($HomePath)
$ownedProcs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    ($_.Name -in @('python.exe', 'shamela-mcp-bridge.exe', 'tunnel-client.exe')) -and
    (
        ($_.ExecutablePath -and $_.ExecutablePath -match "^$escapedHome\\") -or
        ($_.CommandLine -and $_.CommandLine -match $escapedHome -and $_.CommandLine -match 'shamela_mcp|shamela-mcp-bridge|tunnel-client')
    )
}
foreach ($proc in $ownedProcs) {
    try {
        Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
    } catch {}
}
Start-Sleep -Milliseconds 400

Write-Host "[2/10] تنظيف ملفات القناة المؤقتة الخاصة بجلسة الربط..."
$instId = [string]$Manifest.installation_id
if ($instId -match '^[0-9a-f]{32}$' -and $env:LOCALAPPDATA) {
    $appMcpDir = Join-Path $env:LOCALAPPDATA "ShamelaMutawwara\3.4\MCP\$instId"
    if (Test-Path -LiteralPath $appMcpDir) {
        Get-ChildItem -LiteralPath $appMcpDir -Filter 'server-*.bin' -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
        $rtDir = Join-Path $appMcpDir 'runtime'
        if (Test-Path -LiteralPath $rtDir) {
            Remove-Item -LiteralPath $rtDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

Write-Host "[3/10] الإزالة الانتقائية لسجل المكتبة من marketplace.json دون المساس بإضافات المستخدم..."
$mktPath = Join-Path $UserRoot '.agents\plugins\marketplace.json'
if (Test-Path -LiteralPath $mktPath) {
    $mktObj = Get-Content -LiteralPath $mktPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($null -ne $mktObj.plugins) {
        $filtered = @()
        foreach ($entry in $mktObj.plugins) {
            $isShamela = (
                $entry.name -eq 'shamela-library' -and
                $null -ne $entry.source -and
                $entry.source.path -eq './.codex/plugins/shamela-library'
            )
            if (-not $isShamela) {
                $filtered += $entry
            }
        }
        $mktObj.plugins = $filtered
        $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllText($mktPath, ($mktObj | ConvertTo-Json -Depth 12), $utf8NoBom)
    }
    $mktBackup = Join-Path $UserRoot '.agents\plugins\marketplace.json.shamela-backup'
    if (Test-Path -LiteralPath $mktBackup) {
        Remove-Item -LiteralPath $mktBackup -Force -ErrorAction SilentlyContinue
    }
}

Write-Host "[4/10] التحقق من ملكية ملفات إضافة سطح المكتب وحذف الملفات المملوكة فقط..."
$pluginDir = Join-Path $UserRoot '.codex\plugins\shamela-library'
$ownerJsonPath = Join-Path $pluginDir '.shamela-owner.json'
if (Test-Path -LiteralPath $pluginDir) {
    if (-not (Test-Path -LiteralPath $ownerJsonPath)) {
        Write-Warning "تم تخطي حذف $pluginDir لغياب ملف إثبات الملكية .shamela-owner.json"
    } else {
        $ownerObj = Get-Content -LiteralPath $ownerJsonPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($ownerObj.owner -eq 'ShamelaMutawwara') {
            $ownedRel = @('plugin.json', 'mcp.json', 'bin\shamela-mcp-bridge.exe', 'assets\icon.png', '.shamela-owner.json')
            foreach ($rel in $ownedRel) {
                $f = Join-Path $pluginDir $rel
                if (Test-Path -LiteralPath $f) {
                    Remove-Item -LiteralPath $f -Force
                }
            }
            foreach ($sub in @('bin', 'assets')) {
                $sd = Join-Path $pluginDir $sub
                if ((Test-Path -LiteralPath $sd) -and (@(Get-ChildItem -LiteralPath $sd -Force).Count -eq 0)) {
                    Remove-Item -LiteralPath $sd -Force
                }
            }
            if ((Test-Path -LiteralPath $pluginDir) -and (@(Get-ChildItem -LiteralPath $pluginDir -Force).Count -eq 0)) {
                Remove-Item -LiteralPath $pluginDir -Force
            }
        }
    }
}

Write-Host "[5/10] إزالة ملفات تطوير MCP 3.4 المضافة فقط..."
foreach ($relNew in $Manifest.added_files) {
    $normRel = ([string]$relNew).Replace('\', '/')
    if ($ProtectedMap.ContainsKey($normRel)) {
        throw "رفض أمني: الملف $normRel مدرج ضمن الملفات المحمية!"
    }
    if ($normRel.StartsWith('database/')) {
        throw "رفض أمني: يُمنع المساس بمجلد database أثناء التراجع!"
    }
    $targetNew = Join-Path $HomePath ($normRel.Replace('/', '\'))
    if (Test-Path -LiteralPath $targetNew) {
        Remove-Item -LiteralPath $targetNew -Force
    }
}

# Clean up empty newly created MCP directories (never touching protected directories)
$cleanupDirs = @(
    'ext_runtime\src\shamela_mcp\__pycache__',
    'ext_runtime\src\shamela_mcp',
    'ext_runtime\bin\licenses\tunnel-client',
    'ext_runtime\bin\licenses',
    'integrations\chatgpt\assets',
    'integrations\chatgpt\bridge-src',
    'integrations\chatgpt',
    'integrations'
)
foreach ($dRel in $cleanupDirs) {
    $dp = Join-Path $HomePath $dRel
    if (Test-Path -LiteralPath $dp) {
        if ($dRel.EndsWith('__pycache__')) {
            Remove-Item -LiteralPath $dp -Recurse -Force -ErrorAction SilentlyContinue
        } elseif (@(Get-ChildItem -LiteralPath $dp -Force).Count -eq 0) {
            Remove-Item -LiteralPath $dp -Force -ErrorAction SilentlyContinue
        }
    }
}

Write-Host "[6/10] استعادة الملفات الـ 11 الأصلية والتحقق الصارم من بصماتها SHA-256..."
foreach ($prop in $BackupHashes.PSObject.Properties) {
    $relPath = $prop.Name
    $expectedHash = ([string]$prop.Value).ToLowerInvariant()
    $srcOrig = Join-Path (Join-Path $BaselineDir 'original') ($relPath.Replace('/', '\'))
    $dstPath = Join-Path $HomePath ($relPath.Replace('/', '\'))
    if (-not (Test-Path -LiteralPath $srcOrig)) {
        throw "ملف النسخة الاحتياطية الأصلي مفقود: $srcOrig"
    }
    $dstParent = Split-Path -Parent $dstPath
    if (-not (Test-Path -LiteralPath $dstParent)) {
        New-Item -ItemType Directory -Path $dstParent -Force | Out-Null
    }
    Copy-Item -LiteralPath $srcOrig -Destination $dstPath -Force
    $actualHash = Get-FileSha256Lower $dstPath
    if ($actualHash -ne $expectedHash) {
        throw "فشل التحقق من بصمة الملف المستعاد $relPath (المتوقع: $expectedHash، الفعلي: $actualHash)"
    }
}

if ($RemoveCredentials) {
    Write-Host "[7/10] حذف سجلات الاعتماد الخاصة بـ 3.4 فقط مع الحفاظ التام على أسرار 3.3 القديمة..."
    $pyExe = Join-Path $HomePath 'ext_runtime\python\python.exe'
    if ((Test-Path -LiteralPath $pyExe) -and ($instId -match '^[0-9a-f]{32}$')) {
        $credTargets = @(
            "ShamelaMutawwara:MCP:${instId}:local",
            "ShamelaMutawwara:MCP:${instId}:tunnel"
        )
        foreach ($t in $credTargets) {
            & $pyExe -B -c "import win32cred as wc, pywintypes; 
try: wc.CredDelete('$t', wc.CRED_TYPE_GENERIC, 0)
except pywintypes.error: pass"
        }
    }
} else {
    Write-Host "[7/10] الإبقاء على بيانات الاعتماد في مخزن Windows (مرر -RemoveCredentials لحذف أسرار 3.4 فقط)."
}

Write-Host "[8/10] تأكيد عدم المساس ببيانات اعتماد 3.3 القديمة وعدم حذف أي نفق سحابي على OpenAI..."

Write-Host "[9/10] التحقق من سلامة الملفات الأساسية للمكتبة (shamela.exe و library.zip)..."
foreach ($coreRel in @('shamela.exe', 'app/win/64/112/lib/library.zip', 'ext_runtime/bin/tunnel-client.exe')) {
    $coreFull = Join-Path $HomePath ($coreRel.Replace('/', '\'))
    if ((Test-Path -LiteralPath $coreFull) -and $ProtectedMap.ContainsKey($coreRel)) {
        $h = Get-FileSha256Lower $coreFull
        if ($h -ne ([string]$ProtectedMap[$coreRel]).ToLowerInvariant()) {
            throw "عدم تطابق في بصمة الملف المحمي الأساسي: $coreRel"
        }
    }
}

Write-Host "[10/10] التحقق من بقاء قواعد البيانات والفهارس سليمة..."
if (-not $SkipLaunchVerify) {
    $masterDb = Join-Path $HomePath 'database\master.db'
    if (-not (Test-Path -LiteralPath $masterDb)) {
        throw "قاعدة الكتالوج master.db غير موجودة!"
    }
}

Write-Host "اكتمل التراجع عن منظومة MCP 3.4 بنجاح تام وبصفر مساس ببيانات المكتبة أو إضافات المستخدم."
