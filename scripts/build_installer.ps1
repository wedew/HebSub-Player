# Builds HebSub Player for Windows.
#   1. PyInstaller: build\dist\HebSubPlayer\ with HebSubPlayer.exe and hebsub-core.exe
#   2. Adds libmpv, FFmpeg and alass from vendor\ (run scripts\fetch_binaries.ps1 first)
#   3. Writes the licenses\ folder
#   4. If Inno Setup is installed, compiles build\installer\HebSubPlayer-Setup-<version>.exe
# Needs: pip install pyinstaller; Inno Setup 6 (https://jrsoftware.org/isinfo.php) for step 4.
param([switch]$SkipInstaller)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$dist = Join-Path $root 'build\dist\HebSubPlayer'
$vendor = Join-Path $root 'vendor'

foreach ($needed in 'mpv\libmpv-2.dll', 'mpv\vulkan-1.dll', 'mpv\VULKAN-LICENSE.txt','ffmpeg\bin\ffmpeg.exe', 'ffmpeg\bin\ffprobe.exe', 'alass\bin\alass-cli.exe') {
    if (-not (Test-Path (Join-Path $vendor $needed))) { throw "Missing vendor\$needed. Run scripts\fetch_binaries.ps1 first." }
}

Write-Host '== PyInstaller'
& $python -m PyInstaller (Join-Path $root 'packaging\hebsub.spec') --noconfirm --log-level WARN `
    --distpath (Join-Path $root 'build\dist') --workpath (Join-Path $root 'build\work')
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed' }

Write-Host '== Native tools'
# libmpv goes next to the player; FFmpeg and alass keep the vendor\ layout the service looks for.
Copy-Item (Join-Path $vendor 'mpv\libmpv-2.dll') $dist
# libmpv imports vulkan-1.dll, which a PC without a Vulkan graphics driver does not have.
Copy-Item (Join-Path $vendor 'mpv\vulkan-1.dll') $dist
$ffmpeg = Join-Path $dist 'vendor\ffmpeg\bin'
New-Item -ItemType Directory -Force $ffmpeg | Out-Null
Get-ChildItem (Join-Path $vendor 'ffmpeg\bin') | Where-Object { $_.Name -ne 'ffplay.exe' } | Copy-Item -Destination $ffmpeg
$alass = Join-Path $dist 'vendor\alass\bin'
New-Item -ItemType Directory -Force $alass | Out-Null
Copy-Item (Join-Path $vendor 'alass\bin\alass-cli.exe') $alass

Write-Host '== Licences'
& $python (Join-Path $root 'packaging\third_party_notices.py') $dist
if ($LASTEXITCODE -ne 0) { throw 'Writing the licence notices failed' }

if ($SkipInstaller) { Write-Host "Done (no installer): $dist"; return }

$iscc = @(
    (Get-Command iscc.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source),
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $iscc) {
    Write-Warning "Inno Setup was not found, so no installer was made. The program folder is ready: $dist"
    return
}

Write-Host '== Installer'
$version = (& $python -c "import sys; sys.path.insert(0, r'$root\windows-player'); import hebsub_player; print(hebsub_player.__version__)").Trim()
& $iscc "/DAppVersion=$version" (Join-Path $root 'packaging\installer.iss')
if ($LASTEXITCODE -ne 0) { throw 'Inno Setup failed' }
Write-Host "Done: $(Join-Path $root 'build\installer')"
