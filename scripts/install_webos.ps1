<#
Builds the webOS app (webos\) into build\webos\app.ipk and installs it on a rooted LG TV.

How it installs: this PC serves the package over HTTP for a moment, and the TV, reached
over SSH as root, downloads it and installs it with luna-send-pub.

  .\scripts\install_webos.ps1 -TvIp 192.168.1.50    # build and install; the address is remembered
  .\scripts\install_webos.ps1                       # the same TV again
  .\scripts\install_webos.ps1 -BuildOnly            # only create build\webos\app.ipk

Needs Node.js (for LG's packaging tool, fetched by npx), Python (py) and ssh.
#>
param(
    [string]$TvIp = "",          # the TV's address; remembered in config.local.json (not in git)
    [string]$PcIp = "",          # this PC's address as the TV sees it; found automatically when empty
    [int]$HttpPort = 8000,
    [int]$SshPort = 22,
    [switch]$BuildOnly
)
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$source = Join-Path $root "webos"
$out = Join-Path $root "build\webos"
$appId = (Get-Content (Join-Path $source "appinfo.json") -Raw | ConvertFrom-Json).id

# --- build ----------------------------------------------------------------------
if (Test-Path $out) { Remove-Item -Recurse -Force $out }
New-Item -ItemType Directory -Force $out | Out-Null
Write-Host "Packaging $appId ..."
& npx.cmd -y -p "@webos-tools/cli" ares-package $source -o $out --no-minify
if ($LASTEXITCODE -ne 0) { throw "ares-package failed" }
$built = Get-ChildItem $out -Filter *.ipk | Select-Object -First 1
if (-not $built) { throw "ares-package produced no .ipk file" }
$ipk = Join-Path $out "app.ipk"
Move-Item -Force $built.FullName $ipk
Write-Host "Built $ipk"
if ($BuildOnly) { return }

# --- the TV's address ---------------------------------------------------------------
$remembered = Join-Path $root "config.local.json"
if (-not $TvIp -and (Test-Path $remembered)) { $TvIp = (Get-Content $remembered -Raw | ConvertFrom-Json).tv_ip }
if (-not $TvIp) { throw "Pass the TV's address the first time: -TvIp <address>" }
[IO.File]::WriteAllText($remembered, (@{ tv_ip = $TvIp } | ConvertTo-Json), (New-Object Text.UTF8Encoding $false))

# --- this PC's address ------------------------------------------------------------
if (-not $PcIp) {
    $prefix = $TvIp.Substring(0, $TvIp.LastIndexOf(".") + 1)
    $PcIp = Get-NetIPAddress -AddressFamily IPv4 |
        Where-Object { $_.IPAddress.StartsWith($prefix) } |
        Select-Object -First 1 -ExpandProperty IPAddress
    if (-not $PcIp) { throw "Could not find this PC's address on the TV's network. Pass -PcIp." }
}

# --- the commands the TV runs -------------------------------------------------------
# Kept in a file the TV downloads, so nothing needs quoting on the ssh command line.
$remote = @'
set -e
curl -fL "http://__PC__/app.ipk" -o /tmp/app.ipk
LOG=/tmp/hebsub-install.log
luna-send-pub -i 'luna://com.webos.appInstallService/dev/install' '{"id":"com.ares.defaultName","ipkUrl":"/tmp/app.ipk","subscribe":true}' > $LOG 2>&1 &
PID=$!
RESULT=timeout
i=0
while [ $i -lt 120 ]; do
  if grep -qi '"installed"' $LOG; then RESULT=ok; break; fi
  if grep -qiE 'fail|errorText|"returnValue": *false' $LOG; then RESULT=failed; break; fi
  sleep 1
  i=$((i+1))
done
kill $PID 2>/dev/null || true
rm -f /tmp/app.ipk
if [ $RESULT != ok ]; then cat $LOG; echo "INSTALL $RESULT"; exit 1; fi
echo "INSTALL ok"
luna-send -n 1 'luna://com.webos.system.applicationManager/launch' '{"id":"__APP__"}' > /dev/null 2>&1 || true
'@
$remote = $remote.Replace("__PC__", "${PcIp}:$HttpPort").Replace("__APP__", $appId).Replace("`r`n", "`n")
[IO.File]::WriteAllText((Join-Path $out "install.sh"), $remote, (New-Object Text.UTF8Encoding $false))

# --- serve, install, stop serving ---------------------------------------------------
Write-Host "Serving $out on http://${PcIp}:$HttpPort"
$server = Start-Process py -ArgumentList "-m", "http.server", $HttpPort, "--bind", "0.0.0.0", "--directory", "`"$out`"" `
    -WindowStyle Hidden -PassThru
try {
    Start-Sleep -Seconds 2
    Write-Host "Installing on root@$TvIp (enter the TV's root password if asked) ..."
    & ssh -p $SshPort "root@$TvIp" "curl -fsL http://${PcIp}:$HttpPort/install.sh | sh"
    if ($LASTEXITCODE -ne 0) { throw "Installation on the TV failed (see the output above)" }
    Write-Host "Installed. HebSub Player is now in the TV's app list."
}
finally {
    Stop-Process -Id $server.Id -Force -ErrorAction SilentlyContinue
}
