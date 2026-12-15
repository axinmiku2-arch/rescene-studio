"""Room Vision panorama R2: joint focal/rotation fit, held-out checks, seam A/B."""
import argparse, json, time
from pathlib import Path
import numpy as np
import cv2
from PIL import Image
from scipy.optimize import least_squares
from scipy.sparse import lil_matrix
from scipy.spatial.transform import Rotation
from roomvision_phone_stitch import load, refine, compensate, normalize
from roomvision_seam_ab import composite
from roomvision_vio_prior import pair_weights

def fit_poses(frames, matches, calibrated=True, train=None, weights=None):
    poses=np.stack([f[1] for f in frames])
    intrinsics=np.stack([f[2] for f in frames])
    rng=np.random.default_rng(33)
    i,j,a,b,hold=[],[],[],[],[]
    for u,v,x,y in matches:
        n=len(x)
        i.extend([u]*n); j.extend([v]*n); a.extend(x); b.extend(y)
        hold.extend(rng.permutation(n)<max(2,int(n*.25)))
    i,j,a,b,hold=map(np.asarray,(i,j,a,b,hold))
    cols=(len(frames)-1)*3
    def rays(points,k,s):
        return normalize(np.c_[(points[:,0]-k[:,2])/k[:,0]/s,
                               (k[:,3]-points[:,1])/k[:,1]/s, np.ones(len(points))])
    def residual(rr,s,flag):
        u,v=i[flag],j[flag]
        return (np.einsum('nij,nj->ni',rr[u],rays(a[flag],intrinsics[u],s))
                -np.einsum('nij,nj->ni',rr[v],rays(b[flag],intrinsics[v],s)))
    w=np.sqrt(np.array([(weights or {}).get((u,v),1.0) for u,v in zip(i,j)]))
    train=~hold if train is None else np.ones_like(hold)
    rows=3*int(train.sum())
    S=lil_matrix((rows+cols+int(calibrated),cols+int(calibrated)),dtype=np.int8)
    for k,(u,v) in enumerate(zip(i[train],j[train])):
        for d in (u,v):
            if d:S[3*k:3*k+3,3*d-3:3*d]=1
    for l in range(cols):S[rows+l,l]=1
    if calibrated:S[:rows,-1]=1;S[-1,-1]=1
    def decode(x):
        return Rotation.from_rotvec(np.vstack(([0,0,0],x[:cols].reshape(-1,3)))).as_matrix()@poses, float(np.exp(x[-1])) if calibrated else 1.
    def fun(x):
        r,s=decode(x)
        return np.r_[(residual(r,s,train)*w[train,None]).ravel(),x[:cols]*.16,([x[-1]*.15] if calibrated else [])]
    bounds=np.r_[np.full(cols,.22),([.40] if calibrated else [])]
    ans=least_squares(fun,np.zeros(len(bounds)),jac_sparsity=S.tocsr(),loss='soft_l1',f_scale=.008,bounds=(-bounds,bounds),max_nfev=85)
    r,s=decode(ans.x)
    def score(flag):
        e=np.degrees(2*np.arcsin(np.minimum(1,np.linalg.norm(residual(r,s,flag),axis=1)*.5)))
        return dict(count=len(e),median=float(np.median(e)),p90=float(np.quantile(e,.9)),p95=float(np.quantile(e,.95)),over3=int(np.sum(e>3)))
    return r,s,dict(focalScale=s,holdout=score(hold),allMatches=score(np.ones_like(hold)),focalAtBound=bool(calibrated and abs(ans.x[-1])>.395))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('capture',type=Path);p.add_argument('output',type=Path)
    p.add_argument('--width',type=int,choices=[2048,4096,8192],default=4096)
    p.add_argument('--source-edge',type=int,default=None)
    p.add_argument('--preview-only',action='store_true',help='Only save the direct graph-cut render')
    a=p.parse_args(); started=time.perf_counter()
    source_edge=a.source_edge or (4096 if a.width==8192 else 3200)
    if not 512<=source_edge<=4608: p.error("source-edge must be 512–4608 for this memory-bounded renderer")
    meta,small=load(a.capture,1440)
    _,_,matches,raw=refine(small)
    if not matches:raise RuntimeError('No verified photo pairs')
    _,_,baseline=fit_poses(small,matches,False)
    _,_,test=fit_poses(small,matches)
    weights,vio=pair_weights(meta['frames'],matches)
    if weights:
        _,_,weighted=fit_poses(small,matches,weights=weights)
        vio['weightedHoldout']=weighted['holdout']
        vio['accepted']=weighted['holdout']['p90']<=test['holdout']['p90']
        if not vio['accepted']:weights={}
    rr,s,full=fit_poses(small,matches,train='all',weights=weights)
    gains=compensate(small,matches)
    anchored=set(raw['anchoredFrames'])
    del small
    print('Registration:',json.dumps(dict(baseline=baseline['holdout'], revised=test,full=full)),flush=True)
    _,high=load(a.capture,source_edge)
    direct_only=a.width>=8192 or a.preview_only
    # Low-confidence frames are not allowed to dominate; if needed, fall back to all
    # only for the uncovered pixels. Never let a fallback qualify for gallery export.
    def render_inputs(only_anchored):
        out=[]
        for idx,((im,_,k),r,g) in enumerate(zip(high,rr,gains)):
            if only_anchored and idx not in anchored:continue
            k=np.asarray(k)*[s,s,1,1]
            out.append((np.clip(im.astype(np.float32)*g,0,255).astype(np.uint8) if np.any(abs(g-1)>.012) else im,r,k,None))
        return out
    good=render_inputs(True)
    multi,hard,single,coverage,fallback=composite(good,a.width,blend=not direct_only)
    rendered=[(hard,"r2-graphcut")] if direct_only else [(multi,"r2-multiband"),(hard,"r2-graphcut"),(single,"r2-single-source")]
    anchored_cov=float(coverage.mean())
    if not coverage.all():
        del good
        _,_,backup,inclusive,_=composite(render_inputs(False),a.width,blend=False)
        for im,_ in rendered:im[~coverage]=backup[~coverage]
        coverage|=inclusive
    a.output.mkdir(parents=True,exist_ok=False)
    for im,name in rendered:
        Image.fromarray(im).save(a.output/(name+'.jpg'),quality=97,subsampling=0)
    Image.fromarray(coverage.astype(np.uint8)*255).save(a.output/'coverage.png')
    stats=dict(photos=len(high),pairs=len(matches),width=a.width,height=a.width//2,sourceEdgeLimit=source_edge,
               exactDuplicatePhotos=meta.get("exactDuplicatePhotos",[]),
               outputSamplingPixelsPerDegree=a.width/360.,seamRenderMode="direct-graphcut" if direct_only else "seam-ab",
               baseline=baseline,calibrated=test,renderFit=full,
               finalCoverage=float(coverage.mean()),verifiedFrameCoverage=anchored_cov,
               lowConfidenceFrames=[n+1 for n in range(len(high)) if n not in anchored],
               seamFallbackFraction=fallback,seconds=time.perf_counter()-started,
               grade='review',autoExport=False,visualInertial=vio)
    (a.output/'r2-report.json').write_text(json.dumps(stats,indent=2),encoding='utf8')
    print(json.dumps(stats),flush=True)
if __name__=='__main__':main()
