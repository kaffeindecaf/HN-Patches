param([string]$ModKit = "C:\Program Files\Epic Games\HelloNeighborModKit")
$ErrorActionPreference = 'Stop'
$tool = Join-Path $ModKit 'Engine\Binaries\Win64\UnrealPak.exe'
$list = Join-Path $PSScriptRoot '..\..\work\steam-pak-list.txt'
New-Item -ItemType Directory -Force (Split-Path $list) | Out-Null
$ini = Join-Path $PSScriptRoot 'WindowsEngine.ini'
$pak = Join-Path $PSScriptRoot 'KaffeinsSteam_P.pak'
[IO.File]::WriteAllText($list, ('"{0}" "../../../HelloNeighbor/Config/Windows/WindowsEngine.ini"' -f $ini))
& $tool $pak "-Create=$list"
if ($LASTEXITCODE) { throw 'Steam config packaging failed' }
& $tool $pak -Test
if ($LASTEXITCODE) { throw 'Steam config verification failed' }
