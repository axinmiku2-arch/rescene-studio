"""Studio's native Quest reconstruction command. No automatic device write."""
from __future__ import annotations
import os,sys,argparse,time,shutil,json
from pathlib import Path
for k in ['OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS']:os.environ[k]='1'
from rigfusion import Rig,dump,prod,require,log,cv2,ADAPTERS,plain,treepath
from metric_gaussian import emit
import brushfit
def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--input',required=True,type=Path)
    cli.add_argument('--output',required=True,type=Path)
    cli.add_argument('--profile',choices=list(brushfit.PROFILES),default='balanced')
    cli.add_argument('--mode',choices=['process','preview'],default='process')
    a=cli.parse_args()
    src=a.input.absolute()
    if src.is_file():plain(src)
    root=src.parent if src.is_file() and src.name.lower() in ('capture.json','scan_meta.json','manifest.json') else src
    out=a.output.resolve()
    require(root.resolve()!=out and root.resolve() not in out.parents and out not in root.resolve().parents,'output must be separate')
    out.mkdir(exist_ok=True,parents=True);treepath(out)
    require(not any(out.iterdir()),'output must be empty')
    require(shutil.disk_usage(out).free>3*1024**3,'insufficient disk space for reconstruction')
    if root.is_file() and root.suffix.lower()=='.zip':
        sys.path.insert(0,str(ADAPTERS.parent/'production'))
        from mediaflow.headset_capture import extract_capture,MAX_ARCHIVE
        require(root.stat().st_size<=MAX_ARCHIVE,'capture ZIP exceeds USB limit; select a verified local folder instead')
        extract_capture(root,out/'unpacked',member_limit=6004)
        root=out/'unpacked'
    cv2.setNumThreads(1);cv2.ocl.setUseOpenCL(False)
    start=time.monotonic()
    if a.mode=='process':brushfit.locate();brushfit.gpu_check()
    edge={'fast':512,'balanced':640,'detail':800}[a.profile]
    limit={'fast':100,'balanced':144,'detail':192}[a.profile]
    rig=Rig(treepath(root),edge=edge,limit=limit,workspace=out)
    log('Verified '+str(rig.n)+' selected stereo pairs from '+str(rig.report['observedPairs']))
    rig.calibrate().depths_lr(subpixel=rig.report["kind"] in ("quest_scan","quest_rgbd_clip")).balance().check_sources()
    log('Evaluated measured optics, multiview poses, left-right depth and exposure')
    report=emit(rig,out,a.profile) if a.mode=='preview' else brushfit.fit(rig,out,a.profile)
    rig.check_sources()
    from handoff import make
    report['offlineQuest']=make(out/'metric.rgs',report,out/'Quest-6DoF-Local.zip')
    report.update(schema='rescene.studio.fusion-report.v1',trainedThisRun=report['neuralTraining'],
        inputKind=rig.report['kind'],totalSeconds=round(time.monotonic()-start,3),
        reviewRequired=True,autoPush=False,sourceModified=False)
    dump(out/'gaussian-report.json',report)
    print(json.dumps({k:report[k] for k in ['operation','sourceViews','vertices','totalSeconds','neuralTraining','modelSha256','metricPreview']}))
if __name__=='__main__':main()
