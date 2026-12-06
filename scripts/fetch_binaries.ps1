# Downloads the native binaries HebSub Player needs into the git-ignored vendor\ folder:
#   vendor\mpv\libmpv-2.dll      (shinchiro build, GPL)
#   vendor\mpv\vulkan-1.dll      (Vulkan loader from the LunarG runtime, Apache-2.0; libmpv needs it)
#   vendor\ffmpeg\bin\ffmpeg.exe (BtbN LGPL shared build) + ffprobe.exe
#   vendor\alass\bin\alass-cli.exe (GPL-3.0, subtitle sync fallback)
# Re-run with -Force to refresh.
param([switch]$Force)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = Split-Path -Parent $PSScriptRoot
$vendor = Join-Path $root 'vendor'
$dl = Join-Path $vendor '_downloads'
New-Item -ItemType Directory -Force $dl | Out-Null
$headers = @{ 'User-Agent' = 'fetch-binaries-script' }

function Expand-Archive7 {
    param([string]$Archive, [string]$Dest)
    if (Test-Path $Dest) { Remove-Item -Recurse -Force $Dest }
    New-Item -ItemType Directory -Force $Dest | Out-Null
    # Windows ships bsdtar, which reads both .7z and .zip.
    & "$env:SystemRoot\System32\tar.exe" -xf $Archive -C $Dest
    if ($LASTEXITCODE -ne 0) { throw "Failed to extract $Archive" }
}

# --- libmpv -----------------------------------------------------------------
$mpvDir = Join-Path $vendor 'mpv'
if ($Force -or -not (Test-Path (Join-Path $mpvDir 'libmpv-2.dll'))) {
    $rel = Invoke-RestMethod -Headers $headers 'https://api.github.com/repos/shinchiro/mpv-winbuild-cmake/releases/latest'
    $asset = $rel.assets | Where-Object { $_.name -match '^mpv-dev-x86_64-\d{8}-git-.*\.7z$' } | Select-Object -First 1
    if (-not $asset) { throw 'No mpv-dev-x86_64 asset found in the latest shinchiro release' }
    $archive = Join-Path $dl $asset.name
    Write-Host "Downloading $($asset.name)"
    Invoke-WebRequest -Headers $headers $asset.browser_download_url -OutFile $archive
    Expand-Archive7 $archive $mpvDir
    Set-Content -Encoding utf8 (Join-Path $mpvDir 'SOURCE.txt') "libmpv build: $($asset.browser_download_url)`nLicense: GPL (mpv built with gpl=true, FFmpeg with --enable-gpl --enable-version3)`nSource: https://github.com/mpv-player/mpv and https://github.com/shinchiro/mpv-winbuild-cmake"
} else { Write-Host 'libmpv already present' }

# --- Vulkan loader (Apache-2.0) ----------------------------------------------
# libmpv-2.dll imports vulkan-1.dll. Windows itself does not include it (graphics drivers
# install it), so a PC without it cannot load libmpv at all. It ships next to libmpv.
if ($Force -or -not (Test-Path (Join-Path $mpvDir 'vulkan-1.dll'))) {
    $sdk = Invoke-RestMethod -Headers $headers 'https://vulkan.lunarg.com/sdk/files.json'
    # Not every SDK release publishes the runtime zip: take the newest release that has one.
    $found = $sdk.windows.PSObject.Properties | ForEach-Object {
        $version = $_.Name
        $_.Value.files | Where-Object { $_.file_name -match '^VulkanRT-X64-[\d.]+-Components\.zip$' } |
            ForEach-Object { [pscustomobject]@{ Version = [version]$version; File = $_ } }
    } | Sort-Object Version -Descending | Select-Object -First 1
    if (-not $found) { throw 'No VulkanRT-X64 Components.zip found at vulkan.lunarg.com' }
    $url = "https://sdk.lunarg.com/sdk/download/$($found.Version)/windows/$($found.File.file_name)"
    $archive = Join-Path $dl $found.File.file_name
    Write-Host "Downloading $($found.File.file_name)"
    Invoke-WebRequest -Headers $headers $url -OutFile $archive
    if ((Get-FileHash -Algorithm SHA256 $archive).Hash -ne $found.File.sha) { throw "Checksum mismatch for $($found.File.file_name)" }
    $tmp = Join-Path $dl 'vulkan_extract'
    Expand-Archive7 $archive $tmp
    $loader = Get-ChildItem -Recurse -File $tmp -Filter 'vulkan-1.dll' | Where-Object { $_.Directory.Name -eq 'x64' } | Select-Object -First 1
    if (-not $loader) { throw "No x64 vulkan-1.dll in $($found.File.file_name)" }
    Copy-Item $loader.FullName $mpvDir -Force
    $licence = Get-ChildItem -Recurse -File $tmp | Where-Object { $_.Name -match 'License' } | Select-Object -First 1
    if ($licence) { Copy-Item $licence.FullName (Join-Path $mpvDir 'VULKAN-LICENSE.txt') -Force }
    Remove-Item -Recurse -Force $tmp
    Set-Content -Encoding utf8 (Join-Path $mpvDir 'VULKAN-SOURCE.txt') "Vulkan loader $($found.Version): $url`nLicense: Apache-2.0`nSource: https://github.com/KhronosGroup/Vulkan-Loader"
} else { Write-Host 'Vulkan loader already present' }

# --- FFmpeg (LGPL, shared) --------------------------------------------------
$ffDir = Join-Path $vendor 'ffmpeg'
if ($Force -or -not (Test-Path (Join-Path $ffDir 'bin\ffmpeg.exe'))) {
    $rel = Invoke-RestMethod -Headers $headers 'https://api.github.com/repos/BtbN/FFmpeg-Builds/releases/latest'
    $asset = $rel.assets | Where-Object { $_.name -match '^ffmpeg-n[\d.]+-latest-win64-lgpl-shared-[\d.]+\.zip$' } |
        Sort-Object name -Descending | Select-Object -First 1
    if (-not $asset) { throw 'No win64 lgpl-shared FFmpeg asset found in the latest BtbN release' }
    $archive = Join-Path $dl $asset.name
    Write-Host "Downloading $($asset.name)"
    Invoke-WebRequest -Headers $headers $asset.browser_download_url -OutFile $archive
    $tmp = Join-Path $dl 'ffmpeg_extract'
    Expand-Archive7 $archive $tmp
    $inner = Get-ChildItem -Directory $tmp | Select-Object -First 1
    if (Test-Path $ffDir) { Remove-Item -Recurse -Force $ffDir }
    Move-Item $inner.FullName $ffDir
    Remove-Item -Recurse -Force $tmp
    Set-Content -Encoding utf8 (Join-Path $ffDir 'SOURCE.txt') "FFmpeg build: $($asset.browser_download_url)`nLicense: LGPL (see LICENSE.txt in this folder)`nSource: https://github.com/BtbN/FFmpeg-Builds and https://ffmpeg.org"
} else { Write-Host 'FFmpeg already present' }

# --- alass (GPL-3.0, run only as a separate program) --------------------------
$alassDir = Join-Path $vendor 'alass'
if ($Force -or -not (Test-Path (Join-Path $alassDir 'bin\alass-cli.exe'))) {
    $url = 'https://github.com/kaegi/alass/releases/download/v2.0.0/alass-windows64.zip'
    $archive = Join-Path $dl 'alass-windows64.zip'
    Write-Host 'Downloading alass-windows64.zip'
    Invoke-WebRequest -Headers $headers $url -OutFile $archive
    $tmp = Join-Path $dl 'alass_extract'
    Expand-Archive7 $archive $tmp
    New-Item -ItemType Directory -Force (Join-Path $alassDir 'bin') | Out-Null
    # Only alass itself is kept; the old FFmpeg bundled in the archive is not used.
    Copy-Item (Join-Path $tmp 'alass-windows64\bin\*') (Join-Path $alassDir 'bin') -Force
    Remove-Item -Recurse -Force $tmp
    Set-Content -Encoding utf8 (Join-Path $alassDir 'SOURCE.txt') "alass v2.0.0: $url`nLicense: GPL-3.0 (bin\LICENSE.txt). Run only as a separate program.`nSource: https://github.com/kaegi/alass"
} else { Write-Host 'alass already present' }

Write-Host 'Done.'
Get-ChildItem (Join-Path $mpvDir 'libmpv-2.dll'), (Join-Path $ffDir 'bin\ffmpeg.exe'), (Join-Path $ffDir 'bin\ffprobe.exe'), (Join-Path $alassDir 'bin\alass-cli.exe') |
    Select-Object FullName, @{n='MB';e={[math]::Round($_.Length/1MB,1)}}
