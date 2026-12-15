"""Photometric 3DGS fit on the measured rig. The full PLY stays in COLMAP axes.
Only the Quest proxy is basis-converted, reduced and DC-encoded.
"""
from __future__ import annotations
import math, os, subprocess, time
from pathlib import Path
import numpy as np
import cv2
from scipy.spatial.transform import Rotation
from rigfusion import F,Rig,normal,pct,dump,prod,require,log
from metric_gaussian import gaussians,export_metric,export_v1,select,RGS2_MAX
BRUSH_SHA='37e46cbf808b9983dd15a5f9a25328dbe43e7e06d53c4f59fbeaeb10e3a5b34a'
PROFILES={'fast':(640,1200,175000,1,.026,92000),
          'balanced':(960,3200,320000,2,.019,150000),
          'detail':(1440,8000,490000,3,.014,220000)}

def locate():
    configured=os.environ.get('RESCENE_BRUSH','')
    paths=([Path(configured)] if configured else [])+[Path(__file__).resolve().parents[2]/'local-engines/gaussian/brush/brush_app.exe',
       Path(__file__).resolve().parents[2]/'local-engines'/'gaussian'/'brush'/'brush_app.exe']
    for p in paths:
        if p.is_absolute() and p.is_file() and prod.digest(p)==BRUSH_SHA:return p
    raise RuntimeError('No approved Brush binary. Set RESCENE_BRUSH to the verified local brush_app.exe, or use geometric preview.')

def gpu_check():
    sysdir=Path(os.environ.get('SystemRoot','C:/Windows'))/'System32'
    query=subprocess.run([str(sysdir/'nvidia-smi.exe'),'--query-gpu=memory.free,utilization.gpu','--format=csv,noheader,nounits'],
          capture_output=True,text=True,timeout=8,check=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    free,load=map(int,query.stdout.strip().splitlines()[0].split(','))
    require(free>=5120 and load<85,'GPU busy or <5 GiB VRAM free. Retry later or select geometric preview.')
    return {'availableMiB':free,'load':load}

def prepare(rig,out,seed,maxres):
    dest=Path(out)/'dataset'
    images=dest/'images';sparse=dest/'sparse'
    images.mkdir(parents=True);sparse.mkdir()
    obs=[];cams=[];num=0;written=[]
    fmt=lambda arr:' '.join(f'{v:.12g}' for v in arr)
    for i in range(rig.n):
        for j in (0,1):
            num+=1;e=rig.eyes[i][j]
            scale=min(1.,maxres/max(e.w,e.h))
            w,h=round(e.w*scale),round(e.h*scale)
            K=e.scaleK(w,h)
            # COLMAP uses centres at (0.5,0.5) rather than (0,0).
            cams.append(f'{num} PINHOLE {w} {h} '+fmt([K[0,0],K[1,1],K[0,2]+.5,K[1,2]+.5]))
            rot=rig.R[i,j].T@F
            require(np.linalg.det(rot)>.999,'invalid pose handedness')
            q=Rotation.from_matrix(rot).as_quat()[[3,0,1,2]]
            t=-rig.R[i,j].T@rig.C[i,j]
            filename=f'p{rig.ids[i]:05d}_{"LR"[j]}.png'
            obs.append(f'{num} '+fmt(q)+' '+fmt(t)+f' {num} {filename}\n')
            im=rig.load(i,j)
            if scale<1:im=cv2.resize(im,(w,h),interpolation=cv2.INTER_AREA)
            rgb=np.clip(im*float(rig.gain[i])+.5,0,255).astype('u1')
            with (images/filename).open('xb') as f:
                ok,png=cv2.imencode('.png',rgb,[cv2.IMWRITE_PNG_COMPRESSION,1]);require(ok,'PNG write failed')
                f.write(png)
            written.append({'sourceIndex':int(rig.report['sourceIndices'][i]),'eye':j,'sha256':e.sha,'file':filename})
    (sparse/'cameras.txt').write_text('\n'.join(cams)+'\n',encoding='ascii')
    (sparse/'images.txt').write_text('\n'.join(obs)+'\n',encoding='ascii')
    with (sparse/'points3D.txt').open('x',encoding='ascii') as f:
        xyz=seed[:,:3]@F;col=np.rint(seed[:,10:13]*255)
        np.savetxt(f,np.column_stack([np.arange(1,len(seed)+1),xyz,col,np.zeros(len(seed))]),
                   fmt='%d %.8g %.8g %.8g %d %d %d %d')
    dump(Path(out)/'train-index.json',{'inputs':written,'coordinateConversion':'F=diag(1,-1,1). x_cam=R^T F x_colmap-R^T C',
                                 'initialPoints':len(seed),'maxEdge':maxres})
    rig.cache.clear();rig.bytes=0
    log('COLMAP optical poses: '+str(num)+' images, '+str(len(seed))+' triangulated seeds')
    return dest

def train(out,profile='balanced'):
    out=Path(out).resolve();edge,steps,budget,degree,_,_=PROFILES[profile]
    exe=locate()
    exported=out/'trained';exported.mkdir()
    stats=gpu_check()
    t=time.monotonic()
    cmd=[str(exe),str(out/'dataset'),'--max-resolution',str(edge),'--total-steps',str(steps),
        '--sh-degree',str(degree),'--max-splats',str(budget),'--export-every',str(steps),
        '--export-path',str(exported),'--export-name','neural.ply','--seed','42']
    env=os.environ.copy();env.update(RUST_LOG='info',RAYON_NUM_THREADS='4')
    log('Starting local 3DGS fit: '+profile+', '+str(steps)+' steps')
    with (out/'train.log').open('xb') as fh:
        p=subprocess.run(cmd,cwd=out,env=env,stdout=fh,stderr=subprocess.STDOUT,timeout=7200,
                         creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    file=exported/'neural.ply'
    require(p.returncode==0 and file.is_file() and file.stat().st_size>1024,'Brush training unsuccessful; inspect train.log')
    stats.update(seconds=round(time.monotonic()-t,3),seed=42,steps=steps,shDegree=degree,edge=edge,
                 budget=budget,brushSha256=BRUSH_SHA)
    return file,stats

def read_splats(file):
    fields=[]
    with Path(file).open('rb') as f:
        require(f.readline().strip()==b'ply' and f.readline().strip()==b'format binary_little_endian 1.0',
                'expected binary Gaussian PLY')
        count=0
        while f.tell()<65536:
            line=f.readline(1024).decode('ascii').strip().split()
            require(line,'truncated PLY')
            if line[0]=='end_header':break
            if line[0] in ('comment','obj_info'):continue
            if line[:2]==['element','vertex']:
                require(count==0,'duplicate vertex element');count=int(line[2]);continue
            require(len(line)==3 and line[0]=='property' and line[1] in ('float','float32'),'unsupported PLY field')
            fields.append(line[2])
        require(64<=count<=1500000 and 14<=len(fields)<=128 and len(set(fields))==len(fields),'invalid trained payload')
        require(file.stat().st_size==f.tell()+4*count*len(fields),'truncated trained payload')
        data=np.fromfile(f,dtype='<f4').reshape(count,-1)
    require(np.isfinite(data).all(),'nonfinite PLY data')
    def a(prefix,n):return data[:,[fields.index(prefix+'_'+str(k)) for k in range(n)]]
    xyz=data[:,[fields.index(k) for k in 'xyz']]
    rgba=np.clip(a('f_dc',3)*.28209479177387814+.5,0,1)
    alpha=1/(1+np.exp(-np.clip(data[:,fields.index('opacity')],-20,20)))
    rot=a('rot',4);q=rot/np.maximum(.000001,np.linalg.norm(rot,axis=1,keepdims=True))
    sigma=np.exp(np.clip(a('scale',3),-16,4))
    return np.column_stack([xyz,sigma,q,rgba,alpha]).astype('f')

def to_unity(rows):
    rows=rows.copy()
    # Covariance conjugation F R F, not a reflection of the quaternion itself.
    rows[:,[1,7,9]]*=-1
    return rows

def reduce_for_quest(rows,rig):
    n=len(rows)
    offset=rig.C[0].mean(0)
    dist=np.linalg.norm(rows[:,:3]-offset,axis=1)
    sigma=rows[:,3:6]
    keep=(dist<35)&(dist>.11)&(np.max(sigma,axis=1)<.48)&(rows[:,13]>.018)&(np.linalg.norm(rows[:,6:10],axis=1)>.998)
    rows=rows[keep].copy();dist=dist[keep]
    require(len(rows)>=64,'no trustworthy splats after spatial filtering')
    rows[:,3:6]=np.clip(rows[:,3:6],.00005,.175)
    # Reserve a spatially stratified core for room coverage. Spend the remainder
    # on projected area and opacity, not stride sampling or refitted isotropic dots.
    if len(rows)>RGS2_MAX:
        q=rows[:,13]*np.sqrt(np.prod(np.sort(rows[:,3:6],axis=1)[:,1:],axis=1))/np.maximum(.38,dist)
        core=select(rows[:,:3],q*128,int(RGS2_MAX*.70),.023)
        score=q.copy();score[core]=-1
        keep=np.r_[core,np.argpartition(-score,RGS2_MAX-len(core)-1)[:RGS2_MAX-len(core)]]
        rows=rows[keep]
    return rows,{'original':n,'withinBudgets':len(dist),'exported':len(rows)}

def finish(rig,out,file,stats,profile):
    out=Path(out);rows=to_unity(read_splats(file))
    proxy,trim=reduce_for_quest(rows,rig)
    rig.check_sources()
    model=out/'model.ply';require(not model.exists(),'model already exists')
    file.rename(model)
    metric=export_metric(rig,out,proxy)
    n=export_v1(out,proxy)
    report=dict(rig.report,operation='stereo_seeded_photometric_3dgs',neuralTraining=True,photometric=stats,
                sourceViews=rig.n*2,vertices=len(rows),modelSha256=prod.digest(model),modelBytes=model.stat().st_size,
                profile=profile,previewVertices=n,previewFormat='RSGS1',previewIsProxy=True,metricPreview=metric,
                modelCoordinates='COLMAP metres; F=diag(1,-1,1) maps PLY to Unity, subtract sourceOffsetMeters for RSGS2',
                reduction=trim,limitations=['Quest proxy retains anisotropic covariance and opacity; color uses SH DC only',
                'coverage and exposure constrain novel views','physical Quest acceptance pending'])
    dump(out/'gaussian-report.json',report)
    return report

def fit(rig,out,profile='balanced'):
    out=Path(out);out.mkdir(exist_ok=True,parents=True)
    edge,steps,budget,degree,voxel,seed=PROFILES[profile]
    locate();gpu_check()
    rows=gaussians(rig,voxel,seed)
    prepare(rig,out,rows,edge)
    rig.check_sources()
    file,stats=train(out,profile)
    return finish(rig,out,file,stats,profile)
