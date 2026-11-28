[CmdletBinding()]
param(
    [string]$SourcePath = 'work\extracted\original',
    [string]$OutputDirectory = 'output\baseline',
    [string]$Name = 'Dark Savior (Japan)',
    [string]$IpBinPath = 'work\staging\ip.bin'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$source = Join-Path $root $SourcePath
$outputDir = Join-Path $root $OutputDirectory
$ipbin = if ([IO.Path]::IsPathRooted($IpBinPath)) {
    $IpBinPath
} else {
    Join-Path $root $IpBinPath
}
$builder = Join-Path $root 'tools\rebuild_data_iso.py'
$rawConverter = Join-Path $root 'tools\iso_to_raw.py'
$originalTrack1 = Join-Path $root 'input\original\Dark Savior (Japan) (Track 1).bin'

if (-not (Test-Path -LiteralPath $source -PathType Container)) { throw "Missing extraction tree: $source" }
if (-not (Test-Path -LiteralPath $rawConverter)) { throw "Missing raw sector converter: $rawConverter" }

if (-not (Test-Path -LiteralPath $ipbin -PathType Leaf)) {
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $ipbin) | Out-Null
    $raw = [IO.File]::OpenRead($originalTrack1)
    $boot = [IO.File]::Create($ipbin)
    try {
        $sector = New-Object byte[] 2352
        for ($index = 0; $index -lt 16; $index++) {
            $read = 0
            while ($read -lt $sector.Length) {
                $n = $raw.Read($sector, $read, $sector.Length - $read)
                if ($n -le 0) { throw "Unexpected EOF while extracting IP.BIN." }
                $read += $n
            }
            $boot.Write($sector, 16, 2048)
        }
    }
    finally {
        $raw.Dispose()
        $boot.Dispose()
    }
}
$ipbin = (Resolve-Path -LiteralPath $ipbin).Path

New-Item -ItemType Directory -Force -Path $outputDir | Out-Null
$dataIso = Join-Path $outputDir "$Name (Data Track).iso"
& py -3 $builder --source $source --output $dataIso --ipbin $ipbin
if ($LASTEXITCODE -ne 0) { throw "ISO9660 builder failed with exit code $LASTEXITCODE." }

$track1 = Join-Path $outputDir "$Name (Track 1).bin"
$track2 = Join-Path $outputDir "$Name (Track 2).bin"
$finalCue = Join-Path $outputDir "$Name.cue"
# The patcher CLI rebuilds directories and drops external CDDA extents.
# Preserve ISO bytes, including numeric IDs, and generate EDC/P/Q parity.
& py -3 $rawConverter --source $dataIso --output $track1
if ($LASTEXITCODE -ne 0) { throw "Raw sector conversion failed with exit code $LASTEXITCODE." }
Copy-Item -LiteralPath (Join-Path $root 'input\original\Dark Savior (Japan) (Track 2).bin') -Destination $track2 -Force

$originalLength = (Get-Item -LiteralPath $originalTrack1).Length
$rebuiltLength = (Get-Item -LiteralPath $track1).Length
if ($rebuiltLength -lt $originalLength) {
    $tail = [IO.File]::OpenRead($originalTrack1)
    $rebuilt = [IO.File]::Open($track1, [IO.FileMode]::Append)
    try {
        $tail.Seek($rebuiltLength, [IO.SeekOrigin]::Begin) | Out-Null
        $buffer = New-Object byte[] (1024 * 1024)
        while (($read = $tail.Read($buffer, 0, $buffer.Length)) -gt 0) {
            $rebuilt.Write($buffer, 0, $read)
        }
    }
    finally {
        $tail.Dispose()
        $rebuilt.Dispose()
    }
}

$originalCue = Get-Content -LiteralPath (Join-Path $root 'input\original\Dark Savior (Japan).cue')
$cueText = @(
    'CATALOG 0000000000000'
    ('FILE "{0}" BINARY' -f (Split-Path -Leaf $track1))
    '  TRACK 01 MODE1/2352'
    '    INDEX 01 00:00:00'
    ('FILE "{0}" BINARY' -f (Split-Path -Leaf $track2))
    ($originalCue | Select-Object -Skip 5)
)
Set-Content -LiteralPath $finalCue -Value $cueText -Encoding ASCII

# The data ISO and any other files in this generated directory are packaging
# intermediates. Keep only the three files referenced by the final CUE.
$finalNames = @(
    (Split-Path -Leaf $track1),
    (Split-Path -Leaf $track2),
    (Split-Path -Leaf $finalCue)
)
Get-ChildItem -LiteralPath $outputDir -File |
    Where-Object { $finalNames -notcontains $_.Name } |
    Remove-Item -Force
Get-ChildItem -LiteralPath $outputDir -Directory |
    Remove-Item -Recurse -Force

Write-Host "Created full BIN/CUE baseline: $finalCue"
