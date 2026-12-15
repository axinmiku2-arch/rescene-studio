"""Explicit metric 3D Gaussian initialization from calibrated stereo and world anchors.
The output is a surface-conditioned radiance approximation, NOT a neural fit.
"""
from pathlib import Path
import hashlib,struct,time,math
import numpy as np
from scipy.spatial import cKDTree
from scipy.spatial.transform import Rotation
from rigfusion import Rig,normal,pct,dump,prod,require,log

RGS2_MAX=96000
METRIC_HEADER=struct.Struct('<8sI12fI')
FIELDS='x y z nx ny nz f_dc_0 f_dc_1 f_dc_2 opacity scale_0 scale_1 scale_2 rot_0 rot_1 rot_2 rot_3'.split()

def gridkeys(X,size):
    k=np.floor(X/size).astype(np.int64)
    if np.max(abs(k))>=2**19:raise ValueError('coordinate range exceeds fusion grid')
    return (k[:,0]<<40)+(k[:,1]<<20)+k[:,2]

def strongest(keys,quality):
    o=np.lexsort((-quality,keys));return o[np.r_[True,keys[o][1:]!=keys[o][:-1]]]

def gaussians(rig,voxel=.019,budget=310000):
    start=time.monotonic()
    slabs=[]
    for i in range(rig.n):
        xyz,weight=rig.unproject(i)
        if not len(xyz):continue
        cols=[];scores=[]
        for j in (0,1):
            u,v,score,agree,bad=rig.repro(xyz,i,j)
            cols.append(rig.color(i,j,u,v).astype('f'))
            scores.append(score)
        photo=np.max(abs(cols[0]-cols[1]),axis=1)
        q=weight*np.minimum(*scores)*np.exp(-.5*(photo/42)**2)*rig.blur[i]
        ok=(q>.065)&(photo<80)
        if ok.sum()<15:continue
        x=xyz[ok];rgb=np.clip((cols[0][ok]+cols[1][ok])[:,::-1]*.5*rig.gain[i]/255,0,1)
        k=strongest(gridkeys(x,voxel),q[ok])
        # Each station has at most ONE vote per voxel. Bound the total for long captures.
        quota=max(9000,min(38000,2100000//rig.n))
        if len(k)>quota:
            rng=np.random.default_rng(i+2341)
            k=k[rng.choice(len(k),size=quota,replace=False)]
        slabs.append(np.column_stack((x[k],rgb[k],q[ok][k],np.full(len(k),i,'f'))).astype('f'))
    require(len(slabs)>=3,'not enough independent usable views')
    data=np.concatenate(slabs);del slabs
    key=gridkeys(data[:,:3],voxel)
    o=np.argsort(key,kind='stable');data=data[o];key=key[o]
    edges=np.r_[0,np.flatnonzero(key[1:]!=key[:-1])+1,len(data)]
    counts=np.diff(edges)
    idx=edges[:-1]
    w=data[:,6]
    def aggregate(v,w):
        return np.add.reduceat(v*w[:,None],idx,axis=0)/np.maximum(1e-7,np.add.reduceat(w,idx)[:,None])
    avg=aggregate(data[:,:6],w)
    err=np.linalg.norm(data[:,3:6]-np.repeat(avg[:,3:6],counts,axis=0),axis=1)
    robust=w/(1+(err/.12)**2)
    avg=aggregate(data[:,:6],robust)
    quality=np.add.reduceat(robust,idx)
    # Keep duplicate-observation geometry, high quality isolated views only if
    # another view's independent projected depth corroborates it or a real anchor does.
    centered=avg[:,:3]
    measured=counts>=2
    roots=rig.C.mean(1)
    touched=np.zeros(len(counts),bool)
    prior=np.zeros_like(centered)
    if len(rig.anchors):
        tree=cKDTree(rig.anchors)
        gap,nn=tree.query(centered,distance_upper_bound=min(.060,voxel*2.5),workers=1)
        touched=np.isfinite(gap)&(quality>.24)
        # Coarse environment points are not synchronous pixels. Only a short-range,
        # bounded prior. Direct stereo observations dominate >=2-view surfaces.
        prior[touched]=(rig.anchors[nn[touched]]-centered[touched])*(.15/np.maximum(1,counts[touched,None]))
        centered+=prior
    # Surface voting uses measured depths; no interpolation through silhouettes.
    candidates=np.where(~measured&(quality>.21)&~touched)[0]
    src=data[idx,7].astype(np.int32)
    for i in range(rig.n):
        subset=candidates[src[candidates]==i]
        if not len(subset):continue
        dist=np.linalg.norm(roots-roots[i],axis=1)+.8*(1-rig.forward@rig.forward[i])
        for j in np.argsort(dist)[:6]:
            if j==i:continue
            subset=subset[~measured[subset]]
            if not len(subset):break
            x,y,score,agree,_=rig.repro(centered[subset],j)
            valid=agree&(score>.59)
            if not valid.any():continue
            color=rig.color(j,0,x[valid],y[valid])[:,::-1].astype('f')*rig.gain[j]/255
            measured[subset[valid]]=np.linalg.norm(color-avg[subset[valid],3:],axis=1)<.23
    valid=(measured|touched)&(quality>.115)
    rig.report['sparseDepth'].update(nearbyStereoVoxels=int(touched.sum()),acceptedAnchoredVoxels=int((valid&touched).sum()),
                                  maximumAdjustmentM=round(float(np.linalg.norm(prior,axis=1).max()),6))
    stats={'stereoSamples':len(data),'totalVoxels':len(avg),'twoStationExactVoxels':int((counts>=2).sum()),
             'multiViewOrAnchorSupported':int(valid.sum()),'voxelSizeM':voxel}
    require(valid.sum()>=100,'insufficient geometry for metric representation')
    xyz=centered[valid];rgb=avg[valid,3:];q=quality[valid];count=counts[valid]
    del data,centered,prior,avg,o,key
    tree=cKDTree(xyz)
    # Drop stray, unsupported particles; trim excess sampling with a deterministic
    # quality-weighted grid rather than stride sampling which causes holes.
    d=tree.query(xyz,k=[5],workers=1)[0][:,0]
    mask=(d<voxel*4.2)|((count>=4)&(d<.15))
    xyz,rgb,q,count=[a[mask] for a in (xyz,rgb,q,count)]
    require(len(xyz)>100,'cloud too sparse')
    q=q.astype('f')
    rows=fit_covariance(xyz,rgb,q,voxel,budget)
    stats.update(keptAfterIsolation=len(xyz),fullSplats=len(rows),seconds=round(time.monotonic()-start,3))
    rig.report['fusion']=stats
    log(stats)
    return rows

def select(X,q,budget,voxel):
    if len(X)<=budget:return np.arange(len(X))
    low,high=voxel*.7,voxel*10
    score=np.sqrt(q)+.08/(.2+np.linalg.norm(X-np.median(X,axis=0),axis=1))
    ids=None
    for _ in range(8):
        mid=(low+high)*.5
        k=strongest(gridkeys(X,mid),score)
        if len(k)>budget:low=mid
        else:ids=k;high=mid
    if ids is None:
        ids=strongest(gridkeys(X,high*2),score)
    if len(ids)>budget:
        ids=ids[np.argsort(-score[ids])[:budget]]
    elif len(ids)<budget:
        score[ids]=-1
        ids=np.r_[ids,np.argpartition(-score,budget-len(ids)-1)[:budget-len(ids)]]
    return ids

def fit_covariance(X,rgb,score,voxel,budget):
    keep=select(X,score,budget,voxel)
    X=X[keep];score=score[keep];rgb=rgb[keep]
    tree=cKDTree(X)
    rows=[]
    for pos in range(0,len(X),12000):
        sl=slice(pos,pos+12000)
        d,nn=tree.query(X[sl],k=12,workers=1)
        local=X[nn]-X[sl,None]
        # Suppress cross-layer covariances. Flat discs may span a local surface,
        # never an unconstrained world-space radius.
        radius=np.maximum(d[:,5],voxel*.8)
        wt=np.exp(-.5*(d/radius[:,None])**2)*np.minimum(2,score[nn]+.2)
        cov=np.einsum('nki,nkj,nk->nij',local,local,wt)/np.maximum(wt.sum(1)[:,None,None],1e-9)
        _,axes=np.linalg.eigh(cov)
        axes[:,:,0]=np.cross(axes[:,:,1],axes[:,:,2])
        rot=Rotation.from_matrix(axes).as_quat()[:,[3,0,1,2]]
        width=np.clip(radius*.61,.0035,.095)
        sigma=np.c_[np.clip(.24*width,.001,.021),width*.96,width*1.08]
        alpha=np.clip(.68+.24*(1-np.exp(-score[sl])),.52,.94)
        rows.append(np.column_stack([X[sl],sigma,rot,rgb[sl],alpha]).astype('<f4'))
    return np.concatenate(rows)

def model_ply(path,rows):
    h='ply\nformat binary_little_endian 1.0\ncomment RS Fusion metric: Unity axes, metres, DC-only geometric initialization\nelement vertex '+str(len(rows))+'\n'
    h+=''.join('property float '+k+'\n' for k in FIELDS)+'end_header\n'
    alpha=rows[:,13]
    rec=np.column_stack((rows[:,:3],np.zeros((len(rows),3)),(rows[:,10:13]-.5)/.28209479177387814,
                         np.log(alpha/(1-alpha)),np.log(rows[:,3:6]),rows[:,6:10])).astype('<f4')
    with path.open('xb') as f:
        f.write(h.encode('ascii'));f.write(rec.tobytes())

def proxy(rows,count):
    if len(rows)<=count:return rows
    sample=fit_covariance(rows[:,:3],rows[:,10:13],np.maximum(.2,rows[:,13]*3-1.9),.019,count)
    return sample

def export_metric(rig,out,rows):
    launch=rig.C[0].mean(0)
    forward=rig.forward[0].copy();forward[1]=0.
    if np.linalg.norm(forward)<.2:forward=np.array([0.,0.,1.])
    forward=normal(forward)
    # Rebase at the capture origin, retaining launch in the same metre coordinates.
    rel=rows.copy();rel[:,:3]-=launch
    require(np.isfinite(rel).all() and np.max(abs(rel[:,:3]))<100,'unsupported metric bounds')
    lo,hi=rel[:,:3].min(0),rel[:,:3].max(0)
    with (out/'metric.rgs').open('xb') as f:
        f.write(METRIC_HEADER.pack(b'RSGS2\0\0\0',len(rel),*lo,*hi,0.,0.,0.,*forward,1))
        f.write(rel.astype('<f4').tobytes())
    return dict(format='RSGS2',position='Unity metres relative to first stereo midpoint',quaternion='wxyz',
                launchPositionMeters=[0,0,0],launchForward=forward.tolist(),bounds=[lo.tolist(),hi.tolist()],
                meshSplats=len(rel),sourceOffsetMeters=launch.tolist(),color='SH DC only',sha256=prod.digest(out/'metric.rgs'))

def export_v1(out,rows):
    r=proxy(rows,36000).copy()
    lo,hi=np.percentile(r[:,:3],[2,98],axis=0)
    center=(lo+hi)/2;radius=max(max(hi-lo)/2,.001)
    r[:,:3]=(r[:,:3]-center)/radius
    r[:,3:6]=np.clip(r[:,3:6]/radius,.00005,.2)
    r=r[np.all(np.abs(r[:,:3])<=12,axis=1)]
    with (out/'preview.rgs').open('xb') as f:
        f.write(struct.pack('<8sI',b'RSGS1\0\0\0',len(r)));f.write(r.astype('<f4').tobytes())
    return len(r)

def emit(rig,out,profile='balanced'):
    out=Path(out);out.mkdir(exist_ok=True,parents=True)
    voxel,limit={'fast':(.028,170000),'balanced':(.019,310000),'detail':(.014,460000)}[profile]
    rows=gaussians(rig,voxel,limit)
    rig.check_sources()
    model_ply(out/'model.ply',rows)
    metric=export_metric(rig,out,proxy(rows,RGS2_MAX))
    n=export_v1(out,rows)
    report=dict(rig.report,operation='metric_stereo_gaussian_initialization',neuralTraining=False,
                sourceViews=rig.n*2,vertices=len(rows),modelSha256=prod.digest(out/'model.ply'),
                modelBytes=(out/'model.ply').stat().st_size,profile=profile,previewVertices=n,previewFormat='RSGS1',
                metricPreview=metric,previewColor='SH degree 0',previewIsProxy=True,
                limitations=['surface-conditioned 3D Gaussians, not an iterative photometric fit',
                    'visibility and depth uncertainty limit disoccluded regions','physical headset acceptance pending'])
    dump(out/'gaussian-report.json',report)
    return report
