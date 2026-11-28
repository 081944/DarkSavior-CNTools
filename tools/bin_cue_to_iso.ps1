[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$CuePath,

    [Parameter(Mandatory = $true)]
    [string]$OutputPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$cue = (Resolve-Path -LiteralPath $CuePath).Path
$cueDir = Split-Path -Parent $cue
$lines = Get-Content -LiteralPath $cue

$dataFile = $null
for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i] -match '^FILE\s+"(?<name>[^"]+)"\s+BINARY\s*$') {
        $fileName = $Matches['name']
        if (($i + 1) -lt $lines.Count -and
            $lines[$i + 1] -match '^\s*TRACK\s+01\s+MODE1/2352\s*$') {
            $dataFile = Join-Path $cueDir $fileName
            break
        }
    }
}

if (-not $dataFile -or -not (Test-Path -LiteralPath $dataFile -PathType Leaf)) {
    throw "Could not find TRACK 01 MODE1/2352 in '$cue'."
}

$source = [IO.FileInfo]((Resolve-Path -LiteralPath $dataFile).Path)
if (($source.Length % 2352) -ne 0) {
    throw "Data track size is not divisible by 2352 bytes: $($source.Length)."
}

$destination = [IO.Path]::GetFullPath($OutputPath)
$parent = Split-Path -Parent $destination
New-Item -ItemType Directory -Force -Path $parent | Out-Null

$sector = New-Object byte[] 2352
$sectorCount = [int64]($source.Length / 2352)
$input = [IO.File]::OpenRead($source.FullName)
$output = [IO.File]::Create($destination)
try {
    for ($lba = 0; $lba -lt $sectorCount; $lba++) {
        $read = 0
        while ($read -lt $sector.Length) {
            $n = $input.Read($sector, $read, $sector.Length - $read)
            if ($n -le 0) { throw "Unexpected EOF at LBA $lba." }
            $read += $n
        }
        $output.Write($sector, 16, 2048)
    }
}
finally {
    $input.Dispose()
    $output.Dispose()
}

$check = [IO.File]::OpenRead($destination)
try {
    $check.Seek((16 * 2048) + 1, [IO.SeekOrigin]::Begin) | Out-Null
    $signature = New-Object byte[] 5
    [void]$check.Read($signature, 0, 5)
    if ([Text.Encoding]::ASCII.GetString($signature) -ne 'CD001') {
        throw "The generated ISO has no ISO9660 CD001 signature at LBA 16."
    }
}
finally {
    $check.Dispose()
}

Write-Host "Created data ISO: $destination"
Write-Host "Sectors: $sectorCount"
