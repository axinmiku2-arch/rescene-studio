param(
    [string]$Output,
    [string]$RoomLabService,
    [string]$BrushDir,
    [switch]$BaselineOnly,
    [switch]$VerifyOnly
)
$ErrorActionPreference = 'Stop'
if (-not $Output) {
    $appRoot=Split-Path (Split-Path $PSScriptRoot)
    $Output=Join-Path $appRoot 'local-engines\gaussian'
}
$Output=[IO.Path]::GetFullPath($Output)
if ($VerifyOnly) {
    $ledger=Get-Content -LiteralPath (Join-Path $Output 'engine-manifest.json') -Raw | ConvertFrom-Json
    if($ledger.schema -ne 'rescene-gaussian-local-engine/v1'){throw 'Invalid engine manifest'}
    foreach($f in $ledger.files){
        if($f.path -notmatch '^(brush|roomlab)/[a-zA-Z0-9_.-]+$'){throw 'Invalid manifest path'}
        $target=Join-Path $Output $f.path
        if((Get-Item -LiteralPath $target).Length -ne $f.bytes -or (Get-FileHash -LiteralPath $target).Hash -ne $f.sha256){
            throw "Hash or size mismatch: $($f.path)"
        }
    }
    Write-Output "Verified $($ledger.files.Count) engine files in $Output"
    exit 0
}
if (Test-Path -LiteralPath $Output) { throw "Refusing to overwrite existing engine directory: $Output" }
$local=$null
if(-not $RoomLabService){
    if(-not $local){throw 'Set -RoomLabService to the directory containing roomlab_worker.py'}
    $RoomLabService=Join-Path $local 'pc_processing_service'
}
if(-not $BrushDir){
    if(-not $local){throw 'Set -BrushDir to the directory containing brush_app.exe'}
    $BrushDir=Join-Path $local 'brush'
}
$room=@('roomlab_worker.py','pipeline.py','colmap_acceleration.py','live_progress.py','quest_pose_fast.py','quest_sensors.py',
         'quest_environment_depth.py','quest_depth_supervision.py','reconstruction_quality.py','bad_runtime.py')
$brush=@('brush_app.exe','LICENSE','README.md','CHANGELOG.md')
if(-not $BaselineOnly) {
    $brush+=@('brush_erank.exe','brush_erank.validated.json','brush_erank_depth.exe','brush_erank_depth.validated.json',
        'brush_density.exe','brush_density.validated.json','brush_spectral_mip.exe','brush_spectral_mip.validated.json','brush_scan_preview.exe')
}
$plan = @($room | ForEach-Object { @{path="roomlab/$_"; src=(Join-Path $RoomLabService $_)} }) +
        @($brush | ForEach-Object { @{path="brush/$_"; src=(Join-Path $BrushDir $_)} })
$ledgerFiles=@(foreach($f in $plan){
    $item=Get-Item -LiteralPath $f.src
    if($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)){
        throw "Not a regular source engine file: $($f.src)"
    }
    [pscustomobject]@{path=$f.path;bytes=$item.Length;sha256=(Get-FileHash -LiteralPath $f.src).Hash}
})
foreach($proof in $plan | Where-Object {$_.path -like '*.validated.json'}){
    $validated=Get-Content -LiteralPath $proof.src -Raw | ConvertFrom-Json
    $exePath=$proof.path -replace '\.validated\.json$','.exe'
    $row=$ledgerFiles | Where-Object {$_.path -eq $exePath}
    if($row.sha256 -ne $validated.sha256){throw "Hash gate mismatch: $exePath"}
    if($validated.exporter_sha256){
        $row=$ledgerFiles | Where-Object {$_.path -eq 'roomlab/quest_depth_supervision.py'}
        if($row.sha256 -ne $validated.exporter_sha256){throw 'Hash gate mismatch: calibrated depth exporter'}
    }
}
$base=[IO.Path]::GetPathRoot($Output)
$drive=[IO.DriveInfo]::new($base)
if($drive.AvailableFreeSpace -lt (($ledgerFiles | Measure-Object -Property bytes -Sum).Sum + 64MB)){
    throw 'Not enough disk space for local engine copy'
}
$partial=$Output+'.partial-'+[guid]::NewGuid().ToString('N')
New-Item -ItemType Directory -Path (Join-Path $partial 'roomlab'),(Join-Path $partial 'brush') -Force | Out-Null
try {
    foreach($f in $plan) {
        $copied=Join-Path $partial $f.path
        Copy-Item -LiteralPath $f.src -Destination $copied
        $row=$ledgerFiles | Where-Object {$_.path -eq $f.path}
        if((Get-FileHash -LiteralPath $copied).Hash -ne $row.sha256){throw "Copy failed integrity: $($f.path)"}
    }
    [ordered]@{
        schema='rescene-gaussian-local-engine/v1'
        preset=if($BaselineOnly){'baseline'}else{'full'}
        files=$ledgerFiles
        pythonABI='CPython 3.11 x64'
        pythonDeps=@{'pycolmap'='3.11.1';'Pillow'='12.3.0';'numpy'='2.4.6'}
        localReuseOnly=$true
        external=@('Windows GPU/Vulkan driver','optional COLMAP 3.11.1 CUDA at verified local registration',
                   'Python venv with the pinned dependencies','BAD-Gaussians WSL runtime (not enabled by adapter)')
    } | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath (Join-Path $partial 'engine-manifest.json') -Encoding utf8
    Move-Item -LiteralPath $partial -Destination $Output
} catch { throw "$($_.Exception.Message) (Incomplete staging, if any: $partial)" }
Get-Content -LiteralPath (Join-Path $Output 'engine-manifest.json') -Raw
