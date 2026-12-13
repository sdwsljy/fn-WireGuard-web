# ============================================================
# fn-wg-web package script (Windows PowerShell)
# Build a .fpk app package installable on fnOS
#
# Every native process call is followed by a $LASTEXITCODE check and throws on
# failure ($ErrorActionPreference = "Stop" only covers cmdlet errors, not the
# exit code of python.exe).
#
# This file is intentionally 100% ASCII. Windows PowerShell 5.1 only reads a
# script as UTF-8 when it starts with a UTF-8 BOM; otherwise it decodes with the
# system ANSI code page and non-ASCII text can swallow following newlines and
# break the parser (error: "string is missing the terminator"). Keeping the file
# ASCII means it runs on both Windows PowerShell 5.1 and PowerShell 7+.
# ============================================================

$ErrorActionPreference = "Stop"
$ROOT = Split-Path -Parent $MyInvocation.MyCommand.Path

# Run a native command and fail loudly when it returns a non-zero exit code.
function Invoke-Native {
    param([string]$Exe, [string[]]$Arguments, [string]$What)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$What failed (exit $LASTEXITCODE): $Exe $($Arguments -join ' ')"
    }
}

# Silent probe: returns $true/$false, never throws, never pollutes the output.
function Test-Native {
    param([string]$Exe, [string[]]$Arguments)
    $old = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Exe @Arguments *> $null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $old
    }
}

# ---- 1. Detect a Python 3 interpreter (py -3 / python / python3) ----
$PY = $null
$PYARGS = @()
foreach ($cand in @(@("py", "-3"), @("python", ""), @("python3", ""))) {
    $exe = $cand[0]
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
    $prefix = @()
    if ($cand[1]) { $prefix = @($cand[1]) }
    if (Test-Native $exe ($prefix + @("-c", "import sys"))) {
        $PY = $exe
        $PYARGS = $prefix
        break
    }
}

if (-not $PY) {
    Write-Host "ERROR: no usable Python 3 found." -ForegroundColor Red
    Write-Host "       Install Python 3.8+ and make sure 'py' or 'python' is on PATH." -ForegroundColor Yellow
    exit 1
}
Write-Host "==> Python: $PY $($PYARGS -join ' ')"

# ---- 2. Detect Pillow required by build-tools\make-icons.py ----
if (-not (Test-Native $PY ($PYARGS + @("-c", "import PIL")))) {
    Write-Host "ERROR: Pillow is missing in this Python; build-tools\make-icons.py needs it to build icons." -ForegroundColor Red
    Write-Host "       Run: $PY $($PYARGS -join ' ') -m pip install pillow" -ForegroundColor Yellow
    exit 1
}

# ---- 3. Generate icons ----
Write-Host "==> generate icons"
Invoke-Native $PY ($PYARGS + @((Join-Path $ROOT "build-tools\make-icons.py"))) "generate icons"

# ---- 4. Build the SIGNED fpk package (production deliverable) ----
# Production builds must be signed with the developer certificate; the unsigned
# build-tools\build_fpk.py is for local debugging only and must not be shipped.
# Cert lookup: FNPACK_KEY / FNPACK_CERT, or ..\证书\developer.{key,crt},
# or %USERPROFILE%\Desktop\证书\. Override with -Key/-Cert below if needed.
Write-Host "==> build SIGNED fpk package"
Invoke-Native $PY ($PYARGS + @((Join-Path $ROOT "build-tools\build_signed.py"))) "build signed fpk"

# ---- 5. Report the artifact ----
$fpk = Get-ChildItem (Join-Path $ROOT "dist\*.fpk") -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($fpk) {
    Write-Host ("==> done: {0} ({1} KB)" -f $fpk.FullName, [math]::Round($fpk.Length / 1KB, 1)) -ForegroundColor Green
} else {
    throw "build finished but no .fpk found under dist"
}
