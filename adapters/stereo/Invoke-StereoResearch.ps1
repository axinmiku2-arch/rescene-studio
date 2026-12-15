param(
 [Parameter(Mandatory)][ValidateSet('doctor','level3')][string]$Workflow,
 [string]$InputPath,[string]$OutputDirectory,[string]$StereoCrafterRoot,
 [string]$PipelineRoot,[string]$FfmpegDirectory,
 [ValidateSet(392,504,518)][int]$DepthInput=392,
 [ValidateRange(4,25)][int]$Steps=8,
 [ValidateRange(5,25)][int]$Window=13,
 [ValidateRange(1,10)][int]$Overlap=4,
 [switch]$ResearchOnly
)
$ErrorActionPreference='Stop'
$sourceRoot=$env:RESCENE_STEREO_ROOT
if (!$StereoCrafterRoot) {$StereoCrafterRoot=Join-Path $sourceRoot 'stereocrafter-studio-v1'}
if (!$PipelineRoot) {$PipelineRoot=Join-Path $sourceRoot 'offline-stereo-lab\level3'}
if (!$FfmpegDirectory) {$FfmpegDirectory=$env:RESCENE_FFMPEG_DIR}
$vendor=Join-Path $StereoCrafterRoot 'studio'
$python=Join-Path $StereoCrafterRoot 'venv\Scripts\python.exe'
$weights=Join-Path $StereoCrafterRoot 'weights'
$vda=Join-Path $weights 'Video-Depth-Anything'
$engine=Join-Path $PipelineRoot 'run_level3.py'
foreach($file in @($python,$engine,(Join-Path $FfmpegDirectory 'ffprobe.exe'),(Join-Path $FfmpegDirectory 'ffmpeg.exe'))){
 if(!(Test-Path -LiteralPath $file -PathType Leaf)){throw "Missing Level 3 dependency: $file"}
}
$oldPath=$env:PATH
$oldPythonPath=$env:PYTHONPATH
$oldWeights=$env:STEREOCRAFTER_WEIGHTS
$oldHf=$env:HF_HUB_OFFLINE
$oldTransformers=$env:TRANSFORMERS_OFFLINE
$oldTelemetry=$env:HF_HUB_DISABLE_TELEMETRY
try {
 $env:PATH="$FfmpegDirectory;$oldPath"
 $env:PYTHONPATH=$vendor
 $env:STEREOCRAFTER_WEIGHTS=$weights
 $env:HF_HUB_OFFLINE='1'
 $env:TRANSFORMERS_OFFLINE='1'
 $env:HF_HUB_DISABLE_TELEMETRY='1'
 $probe=@"
import json, sys
from pathlib import Path
from studio.model_catalog import missing_message, model_dir
import torch
weights=Path(sys.argv[1])/'video_depth_anything_vitl.pth'
missing=missing_message(("svd","stereocrafter"))
ready=weights.is_file() and weights.stat().st_size==1538392012 and not missing and torch.cuda.is_available()
print(json.dumps(dict(event="doctor", workflow="stereo-video-level3-research", ready=ready,
  python=sys.executable, torch=torch.__version__, cuda=torch.version.cuda,
  vda_large=str(weights), svd=model_dir("svd"), stereocrafter=model_dir("stereocrafter"),
  missing=missing, license="Academic, research, or education use only.")))
sys.exit(0 if ready else 2)
"@
 & $python -B -c $probe $vda
 $status=$LASTEXITCODE
 if($status -ne 0 -or $Workflow -eq 'doctor'){exit $status}
 if(!$ResearchOnly){throw 'Use -ResearchOnly to confirm eligible academic, research, or educational use.'}
 if(!$InputPath -or !$OutputDirectory){throw 'InputPath and OutputDirectory are required.'}
 if($Overlap*2 -ge $Window){throw 'Use a window larger than twice the overlap.'}
 $src=(Resolve-Path -LiteralPath $InputPath).Path
 if(!(Test-Path -LiteralPath $src -PathType Leaf)){throw 'Source must be a regular media file.'}
 $out=$ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
 if(Test-Path -LiteralPath $out){throw "Output already exists; refusing to overwrite: $out"}
 $params=@('-B','-u',$engine,'full','--source',$src,'--weights',$vda,'--output',$out,
 '--size',"$DepthInput",'--steps',"$Steps",'--window',"$Window",'--overlap',"$Overlap",
 '--backend','sdpa','--encoder','nvenc')
 & $python @params
 $status=$LASTEXITCODE
 if($status -ne 0){exit $status}
 $timing=Join-Path $out 'timing.json'
 if(!(Test-Path -LiteralPath $timing -PathType Leaf)){throw 'Missing Level 3 timing output.'}
 $report=Get-Content -LiteralPath $timing -Raw -Encoding utf8 | ConvertFrom-Json
 if(!(Test-Path -LiteralPath $report.final -PathType Leaf)){throw 'Missing Level 3 finished clip.'}
 @{event='complete'; workflow='stereo-video-level3-research'; output=$out; primary=$report.final; report=$timing} | ConvertTo-Json -Compress
} finally {
 $env:PATH=$oldPath
 $env:PYTHONPATH=$oldPythonPath
 $env:STEREOCRAFTER_WEIGHTS=$oldWeights
 $env:HF_HUB_OFFLINE=$oldHf
 $env:TRANSFORMERS_OFFLINE=$oldTransformers
 $env:HF_HUB_DISABLE_TELEMETRY=$oldTelemetry
}
