# Installed only in HelloNeighbor\Binaries\Win64\ue4ss\Mods\KaffeinsTitleMenu.
$ErrorActionPreference = 'Stop'
function Assert-PlainPath([string]$Path) {
    if ([IO.File]::GetAttributes($Path) -band [IO.FileAttributes]::ReparsePoint) {
        throw "Cannot safely remove a linked path. Check $Path"
    }
}

function Assert-PlainTree([string]$Folder) {
    foreach ($entry in [IO.Directory]::EnumerateFileSystemEntries($Folder)) {
        Assert-PlainPath $entry
        if ([IO.Directory]::Exists($entry)) { Assert-PlainTree $entry }
    }
}

function Test-PackageFile([string]$File, [string]$Expected) {
    if (!(Test-Path -LiteralPath $File -PathType Leaf)) { return $false }
    Assert-PlainPath $File
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $hash = [BitConverter]::ToString($sha.ComputeHash([IO.File]::ReadAllBytes($File)))
        return $hash -eq $Expected
    } finally { $sha.Dispose() }
}

$mod = [IO.DirectoryInfo]$PSScriptRoot
$mods = $mod.Parent
$loader = $mods.Parent
$win = $loader.Parent
$game = $win.Parent.Parent
if ($game.Name -ne 'HelloNeighbor' -or
    $mod.FullName -ne (Join-Path $game.FullName 'Binaries\Win64\ue4ss\Mods\KaffeinsTitleMenu') -or
    !(Test-Path -LiteralPath (Join-Path $win.FullName 'HelloNeighbor-Win64-Shipping.exe') -PathType Leaf)) {
    throw 'Run this from the installed game folder, not the extracted ZIP.'
}
foreach ($dir in @($game, $win.Parent, $win, $loader, $mods, $mod)) {
    Assert-PlainPath $dir.FullName
}
Assert-PlainTree $mod.FullName
foreach ($dir in @('Content', 'Content\Paks')) {
    $path = Join-Path $game.FullName $dir
    if (Test-Path -LiteralPath $path) { Assert-PlainPath $path }
}

$pak = Join-Path $game.FullName 'Content\Paks\KaffeinsSteam_P.pak'
$emotes = Join-Path $game.FullName 'Content\Paks\KaffeinsEmotes_P.pak'
if ((Test-Path -LiteralPath $emotes) -and !(Test-PackageFile $emotes '@EMOTES@')) {
    throw 'The emote PAK differs from this release. Check your backups before removing it.'
}
$cmd = Join-Path $game.FullName 'Remove Kaffeins Patches.cmd'
if ((Test-Path -LiteralPath $pak) -and !(Test-PackageFile $pak '@PAK@')) {
    throw 'The Steam PAK differs from this release. Check your backups before removing it.'
}
$removeCmd = Test-PackageFile $cmd '@CMD@'
$proxy = Join-Path $win.FullName 'dwmapi.dll'
$private = (Test-PackageFile $proxy '@PROXY@') -and
    (Test-PackageFile (Join-Path $loader.FullName 'UE4SS.dll') '@DLL@') -and
    (Test-PackageFile (Join-Path $loader.FullName 'UE4SS-settings.ini') '@INI@') -and
    (Test-PackageFile (Join-Path $loader.FullName 'LICENSE') '@LICENSE@')
foreach ($entry in $mods.GetFileSystemInfos()) {
    if ($entry.Name -ne $mod.Name) { $private = $false }
}
foreach ($entry in $loader.GetFileSystemInfos()) {
    if ($entry.Name -notin @('Mods','LICENSE','UE4SS-settings.ini','UE4SS.dll','UE4SS.log')) { $private = $false }
}
$removeLoader = $false
Write-Host 'Remove Kaffeins Patches, its local settings, logs, bundled Python and Steam PAK?'
Write-Host 'Game saves and Steam launch options stay unchanged.'
if ((Read-Host 'Type YES to remove') -ne 'YES') { Write-Host 'Cancelled.'; return }
if ($private) {
    $removeLoader = (Read-Host 'Remove UE4SS too? Type YES only if this ZIP supplied it') -eq 'YES'
}
if (Get-Process -Name 'HelloNeighbor','HelloNeighbor-Win64-Shipping' -ErrorAction SilentlyContinue) {
    throw 'Close Hello Neighbor, wait five seconds and retry.'
}
$python = Join-Path $mod.FullName 'bridge\python'
foreach ($proc in (Get-Process -Name python,pythonw -ErrorAction SilentlyContinue)) {
    if ($proc.Path -and [IO.Path]::GetDirectoryName($proc.Path) -eq $python) {
        throw 'The game bridge is still closing. Wait five seconds and retry.'
    }
}
if ($removeLoader) { Assert-PlainTree $loader.FullName }
# Only the dedicated mod directory is removed recursively. Shared folders
# must be empty before removal, even if a new mod appeared after the prompt.
[IO.Directory]::Delete($mod.FullName, $true)
[IO.File]::Delete($pak)
[IO.File]::Delete($emotes)
if ($removeCmd) { [IO.File]::Delete($cmd) }
Write-Host 'Kaffeins Patches removed.'
if ($removeLoader) {
    [IO.Directory]::Delete($mods.FullName)
    foreach ($name in @('UE4SS.dll','UE4SS-settings.ini','LICENSE','UE4SS.log')) {
        [IO.File]::Delete((Join-Path $loader.FullName $name))
    }
    [IO.File]::Delete($proxy)
    [IO.Directory]::Delete($loader.FullName)
    Write-Host 'Bundled UE4SS removed.'
} else { Write-Host 'Kept UE4SS and any other mods.' }
