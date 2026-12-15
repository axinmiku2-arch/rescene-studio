"""Offline Room Vision phone panorama: IMU priors, visual rotation refinement and safe GPano export."""
import argparse, hashlib, io, json, math, re, sys, warnings, zipfile
from pathlib import Path
import cv2
import numpy as np
from PIL import Image
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation
from scipy.sparse import lil_matrix

DEFAULT_ROADMAP=Path(__file__).resolve().parents[1]/"unity-panorama-roadmap"/"Roadmap"
sys.path.insert(0,str(DEFAULT_ROADMAP))
from roomvision_pose_stitch import compose
from roomvision_panorama_import import package

def normalize(x):
    return x/np.linalg.norm(x,axis=-1,keepdims=True)

def ray(p,k):
    fx,fy,cx,cy=k
    return normalize(np.column_stack(((p[:,0]-cx)/fx,(cy-p[:,1])/fy,np.ones(len(p)))))

def load(zpath, sample_edge):
    frames=[];seen=set();digests=set();kept=[];duplicates=[]
    with zipfile.ZipFile(zpath) as z:
        listing=z.infolist()
        if len(listing)>107 or len({x.filename for x in listing})!=len(listing):
            raise ValueError("duplicate or oversized archive directory")
        for f in listing:
            if f.filename!="phone-session.json" and not re.fullmatch(r"frame-[0-9]{3}-[a-f0-9]{8}\.jpg",f.filename):
                raise ValueError("unexpected archive member")
            if f.file_size>(256000 if f.filename=="phone-session.json" else 72_000_000):
                raise ValueError("oversized archive member")
        if sum(x.file_size for x in listing)>4_700_000_000:
            raise ValueError("archive exceeds 4.7 GB")
        meta=json.loads(z.read("phone-session.json"))
        if meta.get("schema")!="roomvision.phone-panorama.v1":
            raise ValueError("phone panorama schema mismatch")
        fs=meta.get("frames",[])
        if not 3<=len(fs)<=106:
            raise ValueError("requires 3–106 photos")
        for f in fs:
            leaf=f["image"]
            if leaf in seen or not re.fullmatch(r"frame-[0-9]{3}-[a-f0-9]{8}\.jpg",leaf):
                raise ValueError("invalid frame filename")
            seen.add(leaf)
            payload=z.read(leaf)
            digest=hashlib.sha256(payload).digest()
            if digest in digests:
                duplicates.append(leaf);continue
            digests.add(digest)
            # The shared panorama importer sets a 48 MP warning; source stills
            # are checked against their own 66 MP bound before pixel decode.
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", Image.DecompressionBombWarning)
                source=Image.open(io.BytesIO(payload))
            with source as im:
                w,h=im.size
                if im.format!="JPEG" or w*h>66_000_000 or min(w,h)<128 or [w,h]!=[f["width"],f["height"]]:
                    raise ValueError("unsupported still dimensions")
                # Camera2 supplies raw raster coordinates. Never EXIF-rotate before applying this matrix.
                ratio=min(1.0,sample_edge/max(w,h))
                im.draft("RGB",(max(1,math.ceil(w*ratio)),max(1,math.ceil(h*ratio))))
                im.thumbnail((sample_edge,sample_edge),Image.Resampling.LANCZOS)
                rgb=np.array(im.convert("RGB"))
            hh,ww=rgb.shape[:2]; sx=ww/w;sy=hh/h
            r=np.asarray(f["cameraToWorld"],dtype=float)
            k=np.asarray([f["fx"]*sx,f["fy"]*sy,(f["cx"]+.5)*sx-.5,(f["cy"]+.5)*sy-.5])
            if r.shape!=(3,3) or not np.isfinite(r).all() or np.linalg.det(r)<.997 or not np.allclose(r.T@r,np.eye(3),atol=.003):
                raise ValueError("invalid orientation")
            if not np.isfinite(k).all() or min(k[:2])<min(hh,ww)*.18 or max(k[:2])>max(hh,ww)*5 or not (0<=k[2]<ww and 0<=k[3]<hh):
                raise ValueError("invalid nominal intrinsics")
            frames.append((rgb,r,k));kept.append(f)
        if len(kept)<3:raise ValueError("fewer than three distinct JPEG frames")
        meta["frames"]=kept
        meta["exactDuplicatePhotos"]=duplicates
    return meta,frames

def fit_rot(a,b):
    u,_,v=np.linalg.svd(b.T@a)
    if np.linalg.det(u@v)<0:u[:,-1]*=-1
    return u@v

def angular_deg(a,b):
    return np.degrees(2*np.arcsin(np.minimum(1,np.linalg.norm(a-b,axis=-1)*.5)))

def robust_pair(a,b,prior,rng):
    if len(a)<16:return None
    best=None; tol=math.radians(.65); budget=72
    for ids in [np.arange(len(a))]+[rng.choice(len(a),4,replace=False) for _ in range(budget)]:
        fit=fit_rot(a[ids],b[ids])
        if Rotation.from_matrix(fit@prior.T).magnitude()>math.radians(16):continue
        agree=np.linalg.norm(a@fit.T-b,axis=1)<tol
        if best is None or agree.sum()>best.sum():best=agree
    if best is None or best.sum()<max(14,len(a)*.32):return None
    fit=fit_rot(a[best],b[best]);agree=np.linalg.norm(a@fit.T-b,axis=1)<tol
    if agree.sum()<14:return None
    # Reject collapse to only one tiny image patch.
    if np.max(np.std(a[agree],axis=0))<.047 or np.max(np.std(b[agree],axis=0))<.047:return None
    return np.flatnonzero(agree)

def refine(frames):
    rng=np.random.default_rng(7123)
    feature=cv2.SIFT_create(nfeatures=2600,contrastThreshold=.024)
    bf=cv2.BFMatcher(cv2.NORM_L2); features=[]; edges=[]; row_meta=[]
    poses=np.stack([f[1] for f in frames])
    for im,_,k in frames:
        gray=cv2.cvtColor(im,cv2.COLOR_RGB2GRAY)
        h,w=gray.shape
        factor=min(1.,1200/max(w,h))
        if factor<1:gray=cv2.resize(gray,(round(w*factor),round(h*factor)),interpolation=cv2.INTER_AREA)
        pts,desc=feature.detectAndCompute(gray,None)
        pix=np.asarray([p.pt for p in pts],dtype=float).reshape(-1,2)
        pix=(pix+.5)/[gray.shape[1]/w,gray.shape[0]/h]-.5
        features.append((pix,desc,ray(pix,k)))
    def ratios (di,dj):
        return {m.queryIdx:m.trainIdx for pair in bf.knnMatch(di,dj,k=2) if len(pair)==2 for m,n in [pair] if m.distance<.77*n.distance}
    for i,(pix_i,di,ri) in enumerate(features):
        if di is None:continue
        for j in range(i+1,len(frames)):
            if poses[i,:,2]@poses[j,:,2]<math.cos(math.radians(77)):continue
            pix_j,dj,rj=features[j]
            if dj is None:continue
            p=poses[j].T@poses[i]
            fwd,back=ratios(di,dj),ratios(dj,di)
            matches=[(x,y) for x,y in fwd.items() if back.get(y)==x and np.linalg.norm(ri[x]@p.T-rj[y])<.29]
            if len(matches)<16:continue
            ij=np.asarray(matches);a=ri[ij[:,0]];b=rj[ij[:,1]]
            keep=robust_pair(a,b,p,rng)
            if keep is None:continue
            if len(keep)>130:keep=rng.choice(keep,130,replace=False)
            edges.append((i,j,a[keep],b[keep]))
            row_meta.append((i,j,pix_i[ij[keep,0]],pix_j[ij[keep,1]]))
    if not edges:
        return poses,edges,[],dict(inliers=0,beforeMedianDegrees=None,afterMedianDegrees=None,afterP90Degrees=None,anchoredFrames=[])
    rows=sum(len(x[2])*3 for x in edges)
    sparsity=lil_matrix((rows+3*(len(poses)-1),3*(len(poses)-1)),dtype=np.int8)
    off=0
    for i,j,a,b in edges:
        n=3*len(a)
        for k in [i,j]:
            if k:sparsity[off:off+n,3*(k-1):3*k]=1
        off+=n
    for k in range(3*(len(poses)-1)):sparsity[rows+k,k]=1
    def rotated(x):return Rotation.from_rotvec(np.vstack(([0,0,0],x.reshape(-1,3)))).as_matrix()@poses
    def residual(x):
        rs=rotated(x)
        return np.hstack([(a@rs[i].T-b@rs[j].T).ravel() for i,j,a,b in edges]+[x*.13])
    x=np.zeros(3*(len(poses)-1))
    ls=least_squares(residual,x,jac_sparsity=sparsity.tocsr(),loss="soft_l1",f_scale=.008,bounds=(-.22,.22),max_nfev=65)
    rr=rotated(ls.x)
    pre=np.concatenate([angular_deg(a@poses[i].T,b@poses[j].T) for i,j,a,b in edges])
    after=np.concatenate([angular_deg(a@rr[i].T,b@rr[j].T) for i,j,a,b in edges])
    seen={0}
    for _ in range(len(frames)):
        more={j for i,j,*_ in edges if i in seen}|{i for i,j,*_ in edges if j in seen}
        if more<=seen:break
        seen |= more
    return rr,edges,row_meta,dict(inliers=len(after),beforeMedianDegrees=float(np.median(pre)),afterMedianDegrees=float(np.median(after)),afterP90Degrees=float(np.quantile(after,.90)),anchoredFrames=sorted(seen))

def compensate(frames, matches):
    """Robust per-channel overlap gain, clamped; ignores clipped pixels and strong local disagreement."""
    n=len(frames); a=[]; b=[]
    for i,j,p,q in matches:
        im,_,_=frames[i]; jm,_,_=frames[j]
        xy=np.round(p).astype(int); uv=np.round(q).astype(int)
        x=im[np.clip(xy[:,1],0,im.shape[0]-1),np.clip(xy[:,0],0,im.shape[1]-1)].astype(float)
        y=jm[np.clip(uv[:,1],0,jm.shape[0]-1),np.clip(uv[:,0],0,jm.shape[1]-1)].astype(float)
        valid=np.all((x>24)&(x<235)&(y>24)&(y<235),axis=1)
        if valid.sum()<12:continue
        values=np.log(y[valid]/x[valid]); mid=np.median(values,axis=0)
        if np.max(np.median(np.abs(values-mid),axis=0))>.22:continue
        row=np.zeros(n);row[i]=1;row[j]=-1;a.append(row);b.append(np.clip(mid,-.3,.3))
    if not a:return np.ones((n,3))
    return np.exp(np.clip(np.linalg.lstsq(np.vstack((a,np.eye(n)*.35)),np.vstack((b,np.zeros((n,3)))),rcond=None)[0],-.24,.24))

def run(infile,out,width=4096,sample_edge=2240,title=None):
    meta,frames=load(infile,sample_edge)
    rr,edges,match,stats=refine(frames)
    gains=compensate(frames,match)
    fx=[(np.clip(im.astype(np.float32)*g,0,255).astype(np.uint8) if np.any(abs(g-1)>.012) else im,r,k,None) for (im,_,k),r,g in zip(frames,rr,gains)]
    frames.clear()
    im,mask=compose(fx,width,360)
    binmask=mask>0; edge=max(1,mask.shape[0]//12)
    report={**stats,"photos":len(rr),"expectedPlanPhotos":meta.get("targetCount"),"pairs":len(edges),"workingImageMaxEdge":sample_edge,
            "captureTier":meta.get("captureTier","standard"),"sourcePhotoSizes":sorted({(f["width"],f["height"]) for f in meta["frames"]}),"panoramaSize":[width,width//2],"coverage":float(binmask.mean()),"north":float(binmask[:edge].mean()),"south":float(binmask[-edge:].mean()),
            "geometryModel":"fixed optical center (translation not measured)", "rectilinearCalibration":"nominal camera metadata; distortion and lens migration not separately optimized",
            "requestOrientationFrames":sum(f.get("poseQuality")!="exposure_timestamp" for f in meta["frames"]),
            "lowTextureFrames":[i+1 for i,f in enumerate(meta["frames"]) if f.get("lowTexture")],
            "unanchoredFrames":[i+1 for i in range(len(rr)) if i not in stats["anchoredFrames"]],"pairLinks":[[i+1,j+1] for i,j,*_ in edges]}
    good=bool(binmask.all() and not report["unanchoredFrames"] and len(edges)>=len(rr)-1 and stats["afterP90Degrees"] is not None and stats["afterP90Degrees"]<.7)
    report["autoExport"]=good
    out.mkdir(parents=True,exist_ok=False)
    Image.fromarray(mask).save(out/"coverage.png")
    jpg=out/"panorama-review.jpg"
    Image.fromarray(im).save(jpg,quality=97,subsampling=0)
    if good:
        dest=package(jpg,out/"RoomVisionPanoramas",coverage=360,title=title or "Room Vision 手机全景",long_edge=width,source="phone")
        report["galleryPackage"]=Path(dest).name
    (out/"stitch-report.json").write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding="utf-8")
    return report

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("capture_zip",type=Path);p.add_argument("output",type=Path)
    p.add_argument("--width",type=int,choices=[2048,4096],default=4096)
    p.add_argument("--sample-edge",type=int,choices=[1440,2240,3200,4096],default=2240)
    p.add_argument("--title")
    x=p.parse_args();q=run(x.capture_zip,x.output,x.width,x.sample_edge,x.title)
    print(json.dumps(q,ensure_ascii=True,indent=2));return 0 if q["autoExport"] else 2

if __name__=="__main__":raise SystemExit(main())
