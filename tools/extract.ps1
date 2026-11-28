[CmdletBinding()]
param(
    [string]$CuePath = 'input\original\Dark Savior (Japan).cue',
    [string]$OutputPath = 'work\extracted\original'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$runtimeCommand = Get-Command dotnet -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if ($null -eq $runtimeCommand) { throw 'Missing dotnet in PATH. Install .NET Runtime 5.0 x64.' }
$runtime = $runtimeCommand.Source
$cli = Join-Path $root 'tools\debug\SegaSaturnPatcher\CLR\CLR.dll'
$cue = Join-Path $root $CuePath
$output = Join-Path $root $OutputPath

if (-not (Test-Path -LiteralPath $cli)) { throw "Missing Sega Saturn Patcher CLI: $cli" }
if (-not (Test-Path -LiteralPath $cue)) { throw "Missing CUE file: $cue" }

New-Item -ItemType Directory -Force -Path $output | Out-Null
& $runtime $cli -image $cue -extract $output
if ($LASTEXITCODE -ne 0) { throw "Sega Saturn Patcher failed with exit code $LASTEXITCODE." }

Write-Host "Extracted image to: $output"
