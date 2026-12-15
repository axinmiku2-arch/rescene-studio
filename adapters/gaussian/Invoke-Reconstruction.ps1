param(
    [ValidateSet('probe','inspect','preview','process')][string]$Mode='inspect',
    [string]$InputPath,
    [string]$OutputDir,
    [ValidateSet('fast','balanced','detail')][string]$Profile='balanced',
    [int]$Steps, [int]$Resolution, [int]$Splats, [int]$Threads=8,
    [switch]$CpuSfm,[switch]$Optimized,[string]$Python,[string]$RoomLabService,[string]$Brush
)
$ErrorActionPreference = 'Stop'
if (-not $Python) { $Python = $env:RESCENE_GAUSSIAN_PYTHON }
if (-not $Python) {
    $bundled = Join-Path $PSScriptRoot 'runtime\python.exe'
    $known = (Get-Command python -ErrorAction Stop).Source
    $Python = if (Test-Path -LiteralPath $bundled -PathType Leaf) { $bundled } elseif (Test-Path -LiteralPath $known -PathType Leaf) { $known } else { 'python' }
}
$argsList = @('-B',(Join-Path $PSScriptRoot 'reconstruct.py'),'--mode',$Mode.ToLowerInvariant(),'--profile',$Profile.ToLowerInvariant(),'--threads',"$Threads")
if ($InputPath) { $argsList += @('--input',$InputPath) }
if ($OutputDir) { $argsList += @('--output-dir',$OutputDir) }
if ($Steps) { $argsList += @('--steps',"$Steps") }
if ($Resolution) { $argsList += @('--resolution',"$Resolution") }
if ($Splats) { $argsList += @('--splats',"$Splats") }
if ($CpuSfm) { $argsList += '--cpu-sfm' }
if ($Optimized) { $argsList += '--optimized' }
if ($RoomLabService) { $argsList += @('--service',$RoomLabService) }
if ($Brush) { $argsList += @('--brush',$Brush) }
& $Python @argsList
exit $LASTEXITCODE
