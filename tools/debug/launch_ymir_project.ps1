param(
    [string]$RepoRoot = '',
    [string]$YmirRoot = '',
    [string]$BuildDirectory = '',
    [string]$CuePath = 'input\original\Dark Savior (Japan).cue',
    [string]$BaseProfile = '',
    [string]$ProfilePath = '',
    [switch]$Dram,
    [switch]$DebugTracing,
    [ValidateSet('Hidden', 'Minimized')]
    [string]$WindowStyle = 'Hidden'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Resolve-ProjectPath([string]$Value, [string]$DefaultPath) {
    $candidate = if ([string]::IsNullOrWhiteSpace($Value)) { $DefaultPath } else { $Value }
    if ([IO.Path]::IsPathRooted($candidate)) { return $candidate }
    return (Join-Path $script:ResolvedRepoRoot $candidate)
}

$scriptRoot = (Resolve-Path -LiteralPath $PSScriptRoot).Path
$script:ResolvedRepoRoot = if ([string]::IsNullOrWhiteSpace($RepoRoot)) {
    (Resolve-Path -LiteralPath (Join-Path $scriptRoot '..\..')).Path
} else {
    (Resolve-Path -LiteralPath $RepoRoot).Path
}
$ymirDefault = Join-Path (Split-Path -Parent $script:ResolvedRepoRoot) 'Ymir-src-VDP'
$ymirRootResolved = (Resolve-Path -LiteralPath (Resolve-ProjectPath $YmirRoot $ymirDefault)).Path
$buildCandidate = if ([string]::IsNullOrWhiteSpace($BuildDirectory)) {
    Join-Path $ymirRootResolved 'out\build\Full-x86-64-AVX2-MSVC-Release'
} elseif ([IO.Path]::IsPathRooted($BuildDirectory)) {
    $BuildDirectory
} else {
    Join-Path $ymirRootResolved $BuildDirectory
}
$buildRootResolved = (Resolve-Path -LiteralPath $buildCandidate).Path
$ymirExeCandidates = @(
    (Join-Path $buildRootResolved 'apps\ymir-sdl3\RelWithDebInfo\ymir-sdl3.exe'),
    (Join-Path $buildRootResolved 'apps\ymir-sdl3\Release\ymir-sdl3.exe'),
    (Join-Path $buildRootResolved 'apps\ymir-sdl3\ymir-sdl3.exe')
)
$ymirExePath = $ymirExeCandidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
if ([string]::IsNullOrWhiteSpace($ymirExePath)) {
    throw "Missing Ymir executable. Checked: $($ymirExeCandidates -join '; ')"
}
$ymirExe = (Resolve-Path -LiteralPath $ymirExePath).Path
$ymirExeDir = Split-Path -Parent $ymirExe
foreach ($runtimeDll in @('dxcompiler.dll', 'dxil.dll')) {
    $runtimePath = Join-Path $ymirExeDir $runtimeDll
    if (-not (Test-Path -LiteralPath $runtimePath -PathType Leaf)) {
        throw "Missing Ymir runtime dependency: $runtimePath"
    }
}
$cue = (Resolve-Path -LiteralPath (Resolve-ProjectPath $CuePath '')).Path
$cueDir = Split-Path -Parent $cue

$cueLines = Get-Content -LiteralPath $cue
$cueFiles = [System.Collections.Generic.List[string]]::new()
$trackTypes = [System.Collections.Generic.List[string]]::new()
foreach ($line in $cueLines) {
    if ($line -match '^\s*FILE\s+"([^"]+)"\s+BINARY\s*$') {
        $cueFiles.Add($Matches[1])
    }
    if ($line -match '^\s*TRACK\s+\d+\s+(\S+)') {
        $trackTypes.Add($Matches[1])
    }
}
if ($cueFiles.Count -eq 0 -or $cueFiles.Count -ne $trackTypes.Count) {
    throw "CUE FILE/TRACK count mismatch: FILE=$($cueFiles.Count), TRACK=$($trackTypes.Count)"
}
if ($trackTypes -notcontains 'MODE1/2352' -or $trackTypes -notcontains 'AUDIO') {
    throw "CUE must contain MODE1/2352 and AUDIO tracks: $cue"
}
foreach ($fileName in $cueFiles) {
    $track = (Resolve-Path -LiteralPath (Join-Path $cueDir $fileName)).Path
    $item = Get-Item -LiteralPath $track
    if (($item.Length % 2352) -ne 0) {
        throw "Track is not a whole number of 2352-byte sectors: $track"
    }
    Write-Output ("CUE FILE: {0} bytes={1} sectors={2}" -f $track, $item.Length, [math]::Floor($item.Length / 2352))
}

$profile = if ([string]::IsNullOrWhiteSpace($ProfilePath)) {
    if ($Dram) {
        Join-Path $script:ResolvedRepoRoot 'tools\debug\profiles\ymir-save-investigation-20260923'
    } elseif ($cue -eq (Resolve-Path -LiteralPath (Join-Path $script:ResolvedRepoRoot 'input\original\Dark Savior (Japan).cue')).Path) {
        Join-Path $script:ResolvedRepoRoot 'tools\debug\profiles\ymir-original'
    } else {
        Join-Path $script:ResolvedRepoRoot 'tools\debug\profiles\ymir-save-investigation-20260923'
    }
} else {
    Resolve-ProjectPath $ProfilePath ''
}
if (-not (Test-Path -LiteralPath $profile -PathType Container)) {
    throw "Missing selected profile. The launcher does not create profiles without explicit user approval: $profile"
}
$profile = (Resolve-Path -LiteralPath $profile).Path
$profileToml = Join-Path $profile 'Ymir.toml'
if (-not (Test-Path -LiteralPath $profileToml -PathType Leaf)) {
    throw "Missing selected profile Ymir.toml: $profileToml"
}
if ($Dram) {
    $profileTomlText = Get-Content -LiteralPath $profileToml -Raw
    foreach ($required in @("AutoLoadGameCarts = false", "Type = 'DRAM'", "Capacity = '32Mbit'")) {
        if ($profileTomlText -notmatch [regex]::Escape($required)) {
            throw "Selected DRAM profile does not contain required setting '$required': $profileToml"
        }
    }
}

# Retain the old parameter for explicit callers, but do not require an unrelated
# profile under the emulator's source tree. Profiles are never copied here.
if (-not [string]::IsNullOrWhiteSpace($BaseProfile)) {
    $baseProfileResolved = (Resolve-Path -LiteralPath (Resolve-ProjectPath $BaseProfile '')).Path
    $baseToml = Join-Path $baseProfileResolved 'Ymir.toml'
    if (-not (Test-Path -LiteralPath $baseToml -PathType Leaf)) {
        throw "Missing base profile Ymir.toml: $baseToml"
    }
}

$existing = @(Get-CimInstance Win32_Process -Filter "Name = 'ymir-sdl3.exe'" -ErrorAction SilentlyContinue)
Write-Output ("Repository root: {0}" -f $script:ResolvedRepoRoot)
Write-Output ("Ymir root: {0}" -f $ymirRootResolved)
Write-Output ("Ymir build directory: {0}" -f $buildRootResolved)
Write-Output ("Ymir executable: {0}" -f $ymirExe)
Write-Output ("CUE: {0}" -f $cue)
Write-Output ("Profile: {0}" -f $profile)
Write-Output ("Working directory: {0}" -f $cueDir)
if ($existing.Count -gt 0) {
    Write-Output 'Existing ymir-sdl3 processes (left untouched):'
    $existing | Select-Object ProcessId, CommandLine, ExecutablePath | Format-List
}

$debugArgument = if ($DebugTracing) { ' --debug' } else { '' }
$argumentLine = '--profile "{0}" --disc "{1}" --paused --debug-rpc{2}' -f $profile, $cue, $debugArgument
$logDir = Join-Path $script:ResolvedRepoRoot 'temp\debug\launches'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$launchStamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$logPath = Join-Path $logDir ("ymir-vdp1-{0}.log" -f $launchStamp)
$stderrPath = Join-Path $logDir ("ymir-vdp1-{0}.stderr.log" -f $launchStamp)
@(
    "repo_root=$($script:ResolvedRepoRoot)",
    "ymir_build_directory=$buildRootResolved",
    "ymir_exe=$ymirExe",
    "ymir_exe_dir=$ymirExeDir",
    "cue=$cue",
    "profile=$profile",
    "working_directory=$cueDir",
    "argument_line=$argumentLine",
    "debug_tracing=$([bool]$DebugTracing)",
    "stderr_log=$stderrPath",
    "window_style=$WindowStyle",
    "window_visibility_requirement=$(if ($WindowStyle -eq 'Minimized') { 'no-foreground-window' } else { 'background-window' })",
    "cue_files=$($cueFiles -join ';')",
    "track_types=$($trackTypes -join ';')",
    "profile_toml=$profileToml"
) | Set-Content -LiteralPath $logPath -Encoding UTF8

if (-not ('YmirWindowProbe' -as [type])) {
    Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class YmirWindowProbe {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);
    [DllImport("user32.dll")] [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool ShowWindowAsync(IntPtr hWnd, int command);
    [DllImport("user32.dll")] [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool IsIconic(IntPtr hWnd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern IntPtr FindWindow(string className, string windowName);
}
'@
}

Write-Output ("Argument line: {0}" -f $argumentLine)
$previousForeground = [YmirWindowProbe]::GetForegroundWindow()
$process = Start-Process -FilePath $ymirExe -ArgumentList $argumentLine -WorkingDirectory $cueDir -WindowStyle $WindowStyle -RedirectStandardError $stderrPath -PassThru
Start-Sleep -Milliseconds 750
$process.Refresh()
$foregroundPid = $null
$foreground = [YmirWindowProbe]::GetForegroundWindow()
$owner = [uint32]0
[void][YmirWindowProbe]::GetWindowThreadProcessId($foreground, [ref]$owner)
$foregroundPid = $owner
if ($foregroundPid -eq $process.Id) {
    $window = $process.MainWindowHandle
    if ($window -ne [IntPtr]::Zero) {
        [void][YmirWindowProbe]::ShowWindowAsync($window, 6)
    }
    $restoreCandidates = [System.Collections.Generic.List[IntPtr]]::new()
    if ($previousForeground -ne [IntPtr]::Zero) {
        $restoreCandidates.Add($previousForeground)
    }
    $taskbar = [YmirWindowProbe]::FindWindow('Shell_TrayWnd', $null)
    if ($taskbar -ne [IntPtr]::Zero) {
        $restoreCandidates.Add($taskbar)
    }
    foreach ($candidate in $restoreCandidates) {
        [void][YmirWindowProbe]::SetForegroundWindow($candidate)
        Start-Sleep -Milliseconds 75
        $foreground = [YmirWindowProbe]::GetForegroundWindow()
        $owner = [uint32]0
        [void][YmirWindowProbe]::GetWindowThreadProcessId($foreground, [ref]$owner)
        if ($owner -ne $process.Id) {
            break
        }
    }
    Start-Sleep -Milliseconds 150
    $foreground = [YmirWindowProbe]::GetForegroundWindow()
    $owner = [uint32]0
    [void][YmirWindowProbe]::GetWindowThreadProcessId($foreground, [ref]$owner)
    $foregroundPid = $owner
}
$process.Refresh()
$windowHandle = $process.MainWindowHandle
$windowTitle = $process.MainWindowTitle
$windowVisible = if ($windowHandle -eq [IntPtr]::Zero) { $false } else { [YmirWindowProbe]::IsWindowVisible($windowHandle) }
$windowMinimized = if ($windowHandle -eq [IntPtr]::Zero) { $false } else { [YmirWindowProbe]::IsIconic($windowHandle) }
Add-Content -LiteralPath $logPath -Value "pid=$($process.Id)", "main_window_handle=$windowHandle", "window_title=$windowTitle", "window_visible=$windowVisible", "window_minimized=$windowMinimized", "foreground_pid=$foregroundPid"
if ($foregroundPid -eq $process.Id) {
    Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
    throw "Ymir remained the foreground window after restoration; new test instance was stopped: PID $($process.Id)"
}
Write-Output ("PID: {0}" -f $process.Id)
Write-Output ("MainWindowHandle: {0}" -f $windowHandle)
Write-Output ("WindowTitle: {0}" -f $windowTitle)
Write-Output ("WindowVisible: {0}" -f $windowVisible)
Write-Output ("WindowMinimized: {0}" -f $windowMinimized)
Write-Output ("ForegroundWindowOwnerPID: {0}" -f $foregroundPid)
Write-Output ("WindowStyle: {0}" -f $WindowStyle)
Write-Output ("DebugTracing: {0}" -f [bool]$DebugTracing)
Write-Output ("Ymir stderr log: {0}" -f $stderrPath)
Write-Output ("Launch log: {0}" -f $logPath)
