param(
 [Parameter(Mandatory)][ValidateSet('doctor','spatial-photo','stereo-video')][string]$Workflow,
 [string]$InputPath,[string]$OutputDirectory,
 [string]$Python,[string]$PhotoRoot,[string]$VideoRoot,
 [string]$VdaCheckpoint,[string]$Ffmpeg,[string]$D2SRoot,
 [ValidateSet(392,504,700,896,1008)][int]$Inference=504,
 [ValidateRange(0.15,3.0)][double]$Disparity=1.2,
 [ValidateRange(0.0,1.0)][double]$Convergence=0.35,
 [ValidateRange(0,30)][double]$PreviewSeconds=0,
 [switch]$QuestPreview,[switch]$VerifyHashes
)
$ErrorActionPreference='Stop'
$localPython=Join-Path $PSScriptRoot 'runtime\python\python.exe'
if (!$Python) { $Python=$env:RESCENE_STEREO_PYTHON }
if (!$Python) { if(Test-Path -LiteralPath $localPython -PathType Leaf){$Python=$localPython}else{$Python=(Get-Command python -ErrorAction Stop).Source} }
if (!(Test-Path -LiteralPath $Python -PathType Leaf)) {
  Write-Error "Stereo Python missing. Select the verified CUDA runtime with -Python. Checked: $Python"
}
$culture=[System.Globalization.CultureInfo]::InvariantCulture
$args0=@('-B',(Join-Path $PSScriptRoot 'stereo_jobs.py'),$Workflow,'--inference',"$Inference",
  '--disparity',$Disparity.ToString($culture),'--convergence',$Convergence.ToString($culture),
  '--preview-seconds',$PreviewSeconds.ToString($culture))
foreach ($item in @(
 @('--input',$InputPath),@('--output',$OutputDirectory),@('--photo-root',$PhotoRoot),
 @('--video-root',$VideoRoot),@('--vda-checkpoint',$VdaCheckpoint),@('--ffmpeg',$Ffmpeg),@('--d2s-root',$D2SRoot)
)) {if($item[1]){$args0+=@($item[0],$item[1])}}
if($QuestPreview){$args0+='--quest-preview'}
if($VerifyHashes){$args0+='--verify-hashes'}
& $Python @args0
exit $LASTEXITCODE
