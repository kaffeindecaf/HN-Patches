[CmdletBinding()]
param(
    [string] $GamePath = 'C:\Program Files (x86)\Steam\steamapps\common\Hello Neighbor',
    [string] $ModKitPath
)

$ErrorActionPreference = 'Stop'

Write-Output 'Prototype tools'
foreach ($name in 'python', 'git', 'cmake') {
    $application = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($application) {
        & $application.Source --version | Select-Object -First 1
    }
    else {
        Write-Output "$name was not found on PATH."
    }
}

Write-Output ''
Write-Output 'Windows build tools'
$programFilesX86 = [Environment]::GetFolderPath('ProgramFilesX86')
$vswhere = Join-Path $programFilesX86 'Microsoft Visual Studio\Installer\vswhere.exe'
if (Test-Path -LiteralPath $vswhere -PathType Leaf) {
    $compilers = @(& $vswhere -all -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -find 'VC\Tools\MSVC\**\bin\Hostx64\x64\cl.exe')
    if ($compilers) {
        $compilers
    }
    else {
        Write-Output 'Visual Studio x64 compiler was not found.'
    }

    $legacy = @(& $vswhere -all -products '*' -requires Microsoft.VisualStudio.Component.VC.v141.x86.x64 -property installationPath)
    if ($legacy) {
        Write-Output "Visual Studio v141 toolset detected in $($legacy -join ', ')."
    }
    else {
        Write-Output 'Visual Studio v141 was not reported by the installer.'
    }
}
else {
    Write-Output 'Visual Studio Installer discovery utility was not found.'
}

$sdkInclude = Join-Path $programFilesX86 'Windows Kits\10\Include'
$sdks = @(Get-ChildItem -LiteralPath $sdkInclude -Directory -ErrorAction SilentlyContinue)
if ($sdks) {
    Write-Output "Windows SDK headers found for $($sdks.Name -join ', ')."
}
else {
    Write-Output 'Windows SDK headers were not found in the default location.'
}

Write-Output ''
Write-Output 'Hello Neighbor'
$gameExecutable = Join-Path $GamePath 'HelloNeighbor\Binaries\Win64\HelloNeighbor-Win64-Shipping.exe'
if (Test-Path -LiteralPath $gameExecutable -PathType Leaf) {
    Write-Output "Retail executable: $gameExecutable"
    $steamApps = Split-Path -Parent (Split-Path -Parent $GamePath)
    $manifestPath = Join-Path $steamApps 'appmanifest_521890.acf'
    if (Test-Path -LiteralPath $manifestPath -PathType Leaf) {
        $manifest = Get-Content -LiteralPath $manifestPath -Raw
        if ($manifest -match '"buildid"\s+"([0-9]+)"') {
            Write-Output "Steam build ID: $($Matches[1])"
        }
    }
}
else {
    Write-Output "Retail executable was not found under $GamePath."
}

Write-Output ''
Write-Output 'Unreal editor and packager'
$engineRoots = @()
if ($ModKitPath) {
    $engineRoots += $ModKitPath
}
foreach ($programFiles in ([Environment]::GetFolderPath('ProgramFiles')), $programFilesX86) {
    $epicPath = Join-Path $programFiles 'Epic Games'
    $engineRoots += @(Get-ChildItem -LiteralPath $epicPath -Directory -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty FullName)
}

$launcherData = Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'Epic\UnrealEngineLauncher\LauncherInstalled.dat'
if (Test-Path -LiteralPath $launcherData -PathType Leaf) {
    $installs = Get-Content -LiteralPath $launcherData -Raw | ConvertFrom-Json
    $engineRoots += @($installs.InstallationList | ForEach-Object { $_.InstallLocation } | Where-Object { $_ })
}

$toolsFound = @(
    foreach ($root in ($engineRoots | Sort-Object -Unique)) {
        foreach ($file in 'UE4Editor.exe', 'UnrealPak.exe') {
            $tool = Join-Path $root "Engine\Binaries\Win64\$file"
            if (Test-Path -LiteralPath $tool -PathType Leaf) {
                $tool
            }
        }
    }
)
if ($toolsFound) {
    $toolsFound
}
else {
    Write-Output 'No UE4 editor or packager was found in the checked paths.'
    Write-Output 'Pass -ModKitPath for a custom installation.'
}
