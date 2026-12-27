param([switch]$PortableOnly, [string]$OutputDirectory)
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$StageDir = Join-Path $RepoRoot ("work\stage-" + [guid]::NewGuid().ToString("N"))
$DistDir = if ($OutputDirectory) { $OutputDirectory } else { Join-Path $RepoRoot "dist" }
$PayloadZip = Join-Path $RepoRoot "work\payload.zip"
$OutExe = Join-Path $DistDir "KaffeinsPatchesInstaller.exe"

# Locate UE4SS binaries (prefer vendor cache in repo, fallback to installed Steam Win64)
$VendorWin64 = Join-Path $RepoRoot "work\native-menu-runtime\vendor"
$SteamWin64 = "C:\Program Files (x86)\Steam\steamapps\common\Hello Neighbor\HelloNeighbor\Binaries\Win64"
$Ue4ssSource = if (Test-Path (Join-Path $VendorWin64 "dwmapi.dll")) { $VendorWin64 } else { $SteamWin64 }

if (-not (Test-Path (Join-Path $Ue4ssSource "dwmapi.dll"))) {
    throw "Could not locate dwmapi.dll / ue4ss binaries."
}

$GameDir = Join-Path $StageDir "HelloNeighbor"
$Win64Dir = Join-Path $GameDir "Binaries\Win64"
$PakDir = Join-Path $GameDir "Content\Paks"
New-Item -ItemType Directory -Force -Path $Win64Dir, $PakDir | Out-Null
New-Item -ItemType Directory -Force -Path $DistDir | Out-Null
Copy-Item (Join-Path $RepoRoot "native-menu\steam\KaffeinsSteam_P.pak") $PakDir
Copy-Item (Join-Path $RepoRoot "native-menu\steam\KaffeinsEmotes_P.pak") $PakDir

# 1. Stage UE4SS runtime
Copy-Item (Join-Path $Ue4ssSource "dwmapi.dll") (Join-Path $Win64Dir "dwmapi.dll")
$Ue4ssDest = Join-Path $Win64Dir "ue4ss"
New-Item -ItemType Directory -Force -Path $Ue4ssDest | Out-Null
Copy-Item (Join-Path $Ue4ssSource "ue4ss\UE4SS.dll") (Join-Path $Ue4ssDest "UE4SS.dll")
Copy-Item (Join-Path $Ue4ssSource "ue4ss\UE4SS-settings.ini") (Join-Path $Ue4ssDest "UE4SS-settings.ini")
if (Test-Path (Join-Path $Ue4ssSource "ue4ss\LICENSE")) {
    Copy-Item (Join-Path $Ue4ssSource "ue4ss\LICENSE") (Join-Path $Ue4ssDest "LICENSE")
}

# 2. Stage KaffeinsTitleMenu UE4SS Lua mod
$ModDest = Join-Path $Ue4ssDest "Mods\KaffeinsTitleMenu"
$ScriptsDest = Join-Path $ModDest "Scripts"
$BridgeDest = Join-Path $ModDest "bridge"
New-Item -ItemType Directory -Force -Path $ScriptsDest, $BridgeDest | Out-Null
New-Item -ItemType File -Force -Path (Join-Path $ModDest "enabled.txt") | Out-Null
Copy-Item (Join-Path $RepoRoot "native-menu\loader\KaffeinsTitleMenu\Scripts\main.lua") (Join-Path $ScriptsDest "main.lua")
Copy-Item (Join-Path $RepoRoot "native-menu\loader\KaffeinsTitleMenu\Scripts\pause_menu.lua") (Join-Path $ScriptsDest "pause_menu.lua")
Copy-Item (Join-Path $RepoRoot "native-menu\loader\KaffeinsTitleMenu\Scripts\coop.lua") (Join-Path $ScriptsDest "coop.lua")
Copy-Item (Join-Path $RepoRoot "native-menu\loader\KaffeinsTitleMenu\Scripts\emotes.lua") (Join-Path $ScriptsDest "emotes.lua")
Copy-Item (Join-Path $RepoRoot "native-menu\loader\KaffeinsTitleMenu\Scripts\third_person.lua") (Join-Path $ScriptsDest "third_person.lua")
Copy-Item (Join-Path $RepoRoot "native-menu\loader\KaffeinsTitleMenu\Scripts\pump_shotgun.lua") (Join-Path $ScriptsDest "pump_shotgun.lua")
$WeaponsDest = New-Item -ItemType Directory -Force -Path (Join-Path $BridgeDest 'weapons')
Copy-Item (Join-Path $RepoRoot "native-menu\bridge\weapons\pump_shotgun.wav") $WeaponsDest.FullName
$AudioDest = New-Item -ItemType Directory -Force -Path (Join-Path $BridgeDest 'emotes')
foreach ($track in 'billy_bounce.wav','she_buggin.wav') {
    Copy-Item (Join-Path $RepoRoot "native-menu\bridge\emotes\$track") $AudioDest.FullName
}
# Fast lookup returned stale widgets for actors after Act 2 travel in the lab.
$ini = Join-Path $Ue4ssDest "UE4SS-settings.ini"
[IO.File]::WriteAllText($ini, ([IO.File]::ReadAllText($ini) -replace 'bForceGUObjectArrayForIteration\s*=\s*false','bForceGUObjectArrayForIteration = true'))

# 3. Stage self-contained Python bridge + required backend modules right inside KaffeinsTitleMenu\bridge\
Copy-Item (Join-Path $RepoRoot "native-menu\bridge\native_menu_bridge.py") (Join-Path $BridgeDest "native_menu_bridge.py")
foreach ($mod in @("steam_packets.py", "steam_matchmaking.py", "steam_password.py", "coop_sync.py")) {
    Copy-Item (Join-Path $RepoRoot "native-menu\bridge\$mod") (Join-Path $BridgeDest $mod)
}
$PyModules = @(
    "server.py",
    "sync_engine.py",
    "campaign_data.py",
    "lobby_access.py",
    "recovery.py",
    "patch_install.py",
    "stability.py",
    "diagnostics_export.py",
    "trace_diff.py"
)
foreach ($mod in $PyModules) {
    Copy-Item (Join-Path $RepoRoot $mod) (Join-Path $BridgeDest $mod)
}

# 4. Pack payload.zip
Add-Type -AssemblyName System.IO.Compression.FileSystem
$PythonZip = Join-Path $RepoRoot "work\python-embed.zip"
if (!(Test-Path $PythonZip)) {
    Invoke-WebRequest -UseBasicParsing -Uri "https://www.python.org/ftp/python/3.14.7/python-3.14.7-embed-amd64.zip" -OutFile $PythonZip
}
$digest = [Security.Cryptography.SHA256]::Create().ComputeHash([IO.File]::ReadAllBytes($PythonZip))
if ([BitConverter]::ToString($digest).Replace("-", "") -ne "d297e5ff019966817ad8502465176139f2d3d840fa4ed84b13bed399a6ab1f15") {
    throw "Python runtime checksum mismatch."
}
$PythonDest = Join-Path $BridgeDest "python"
[IO.Compression.ZipFile]::ExtractToDirectory($PythonZip, $PythonDest)
$WheelDir = Join-Path $RepoRoot "work\steam-tls-wheels"
$TlsRequirements = Join-Path $PSScriptRoot "steam-tls-requirements.txt"
& python -m pip download --only-binary=:all: --platform win_amd64 --python-version 3.14 --require-hashes --dest $WheelDir -r $TlsRequirements
if ($LASTEXITCODE -ne 0) { throw "Could not download the pinned Steam password dependencies." }
foreach ($name in @("cryptography-50.0.2-cp311-abi3-win_amd64.whl",
                    "cffi-2.1.1-cp314-cp314-win_amd64.whl",
                    "pycparser-3.12-py3-none-any.whl")) {
    [IO.Compression.ZipFile]::ExtractToDirectory((Join-Path $WheelDir $name), $PythonDest)
}
Copy-Item (Join-Path $RepoRoot "LICENSE") (Join-Path $ModDest "LICENSE")
if ($PortableOnly) {
    $launcher = Join-Path $GameDir 'Remove Kaffeins Patches.cmd'
    $batch = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'Remove Kaffeins Patches.cmd'))
    [IO.File]::WriteAllText($launcher, ($batch -replace '\r?\n', [Environment]::NewLine), [Text.Encoding]::ASCII)
    $files = @{
        CMD = $launcher
        EMOTES = Join-Path $PakDir 'KaffeinsEmotes_P.pak'
        PAK = Join-Path $PakDir 'KaffeinsSteam_P.pak'
        PROXY = Join-Path $Win64Dir 'dwmapi.dll'
        DLL = Join-Path $Ue4ssDest 'UE4SS.dll'
        INI = Join-Path $Ue4ssDest 'UE4SS-settings.ini'
        LICENSE = Join-Path $Ue4ssDest 'LICENSE'
    }
    $remove = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'Remove.ps1'))
    $sha = [Security.Cryptography.SHA256]::Create()
    foreach ($key in $files.Keys) {
        $hash = [BitConverter]::ToString($sha.ComputeHash([IO.File]::ReadAllBytes($files[$key])))
        $remove = $remove.Replace("@$key@", $hash)
    }
    $sha.Dispose()
    [IO.File]::WriteAllText((Join-Path $ModDest 'Remove.ps1'), $remove)
    Copy-Item (Join-Path $RepoRoot "native-menu\steam\PLAY.txt") $StageDir
    $portable = Join-Path $DistDir "Kaffeins-Steam-Playtest.zip"
    $tempZip = "$StageDir.zip"
    [IO.Compression.ZipFile]::CreateFromDirectory($StageDir, $tempZip)
    Move-Item -LiteralPath $tempZip -Destination $portable -Force
    Write-Output $portable
    return
}
if (Test-Path $PayloadZip) { Remove-Item -Force $PayloadZip }
[System.IO.Compression.ZipFile]::CreateFromDirectory($StageDir, $PayloadZip, [System.IO.Compression.CompressionLevel]::Optimal, $false)

# 5. Compile standalone Windows .exe with payload.zip embedded
$Csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $Csc)) {
    throw "csc.exe not found at $Csc"
}

& $Csc `
    /nologo `
    /target:winexe `
    /optimize+ `
    /out:$OutExe `
    /reference:System.Windows.Forms.dll `
    /reference:System.Drawing.dll `
    /reference:System.IO.Compression.dll `
    /reference:System.IO.Compression.FileSystem.dll `
    /resource:"$PayloadZip,payload.zip" `
    (Join-Path $PSScriptRoot "KaffeinsPatchesInstaller.cs")

if ($LASTEXITCODE -ne 0) {
    throw "csc.exe failed with exit code $LASTEXITCODE"
}

$SizeMB = [math]::Round((Get-Item $OutExe).Length / 1MB, 2)
Write-Output "Built standalone installer: $OutExe ($SizeMB MB)"
