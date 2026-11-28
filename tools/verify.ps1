[CmdletBinding()]
param(
    [string]$CuePath = 'output\baseline\Dark Savior (Japan).cue'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$cue = (Resolve-Path -LiteralPath $CuePath).Path
$dir = Split-Path -Parent $cue
$lines = Get-Content -LiteralPath $cue
$files = [System.Collections.Generic.List[string]]::new()
$trackTypes = [System.Collections.Generic.List[string]]::new()
foreach ($line in $lines) {
    if ($line -match '^FILE\s+"(?<name>[^"]+)"\s+BINARY\s*$') {
        $files.Add($Matches['name'])
    }
    if ($line -match '^\s*TRACK\s+\d+\s+(?<type>\S+)') {
        $trackTypes.Add($Matches['type'])
    }
}

if ($files.Count -ne 2) { throw "Expected 2 BIN files in CUE, found $($files.Count)." }
foreach ($file in $files) {
    $path = Join-Path $dir $file
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing CUE file: $path" }
}

$track1 = [IO.FileInfo](Join-Path $dir $files[0])
$track2 = [IO.FileInfo](Join-Path $dir $files[1])
if (($track1.Length % 2352) -ne 0) { throw 'Track 1 is not a whole number of MODE1/2352 sectors.' }
if (($track2.Length % 2352) -ne 0) { throw 'Track 2 is not a whole number of AUDIO sectors.' }
if ($trackTypes -notcontains 'MODE1/2352' -or $trackTypes -notcontains 'AUDIO') {
    throw 'CUE does not contain MODE1/2352 and AUDIO tracks.'
}

$stream = [IO.File]::OpenRead($track1.FullName)
try {
    $stream.Seek((16 * 2352) + 17, [IO.SeekOrigin]::Begin) | Out-Null
    $signature = New-Object byte[] 5
    [void]$stream.Read($signature, 0, 5)
    if ([Text.Encoding]::ASCII.GetString($signature) -ne 'CD001') {
        throw 'Track 1 has no ISO9660 CD001 signature at LBA 16.'
    }
}
finally {
    $stream.Dispose()
}

$root = Split-Path -Parent $PSScriptRoot
$sourceAudio = Join-Path $root 'input\original\Dark Savior (Japan) (Track 2).bin'
$sourceHash = (Get-FileHash -LiteralPath $sourceAudio -Algorithm SHA256).Hash
$outputHash = (Get-FileHash -LiteralPath $track2.FullName -Algorithm SHA256).Hash
if ($sourceHash -ne $outputHash) { throw 'Output audio track differs from the original audio track.' }

Write-Host "Verified CUE: $cue"
Write-Host "Track 1 sectors: $([int64]($track1.Length / 2352))"
Write-Host "Track 2 sectors: $([int64]($track2.Length / 2352))"
Write-Host "Audio SHA256: $outputHash"
