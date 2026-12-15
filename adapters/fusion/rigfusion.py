"""RS Fusion: checked Quest stereo rigs, image-constrained rigid refinement and LR depth.
Coordinates: metres, Unity +Y up, +Z forward, JPEG pixel centre (0,0) top left.
R maps OpenCV local directions to that Unity frame, hence det(R)=-1.
"""
from __future__ import annotations
from collections import OrderedDict
from pathlib import Path
from dataclasses import dataclass
import hashlib, json, math, time, sys
import numpy as np
import cv2
from PIL import Image
from scipy.spatial.transform import Rotation
from scipy.optimize import least_squares
from scipy.sparse import coo_matrix

ADAPTERS=Path(__file__).resolve().parents[1]
for folder in ('panorama','gaussian'):
    sys.path.insert(0,str(ADAPTERS/folder))
import stereo_stitch_v2 as prod
import import_scan_folder as scan
from recover_long import require,plain,treepath
F=np.diag([1.,-1.,1.])
MIB=1024*1024
def log(msg):print('[RS Fusion] '+str(msg),file=sys.stderr,flush=True)
def pct(x,percentiles=(50,90,95)):
    return np.round(np.percentile(x,percentiles),5).tolist() if len(x) else []
def normal(v):return v/np.maximum(np.linalg.norm(v,axis=-1,keepdims=True),1e-8)
def hvec(points):return np.c_[points,np.ones(len(points))]
def dump(f,data):prod.dump(Path(f),data)
def raw_image(e):
    data=e.path.read_bytes()
    require(hashlib.sha256(data).hexdigest()==e.sha,'source image changed during processing')
    im=cv2.imdecode(np.frombuffer(data,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
    require(im is not None and im.shape==(e.h,e.w,3),'source image dimensions changed')
    return im

@dataclass
class Eye:
    path:Path
    sha:str
    w:int
    h:int
    K:np.ndarray
    R:np.ndarray
    C:np.ndarray
    stamp:int

    def scaleK(self,w,h):
        a=self.K.copy()
        a[:2,2]+=.5
        a[0]*=w/self.w
        a[1]*=h/self.h
        a[:2,2]-=.5
        return a

def eye(path,sha,k,origin,basis,top):
    with Image.open(path) as im:
        require(im.format=='JPEG' and im.getexif().get(274,1)==1,'JPEG orientation must be explicit')
        w,h=im.size
    require((w,h)==(k['width'],k['height']) and 160<=min(w,h) and max(w,h)<=4096,'unsupported capture size')
    require(not any(k.get(t) for t in ('distortion_coefficients','distortion','lens_distortion')),
            'Distorted data requires an explicit rectification model before fusion')
    ek=dict(width=w,height=h,calibration_json=json.dumps(k))
    fx,fy,cx,cy=prod.k_eye(ek,principal_from_top=top)
    require(.15*w<fx<5*w and .15*h<fy<5*h,'implausible focal length')
    K=np.array([[fx,0,cx],[0,fy,cy],[0,0,1.]],float)
    return Eye(path,sha,w,h,K,basis.T@prod.rot(k['rotation_unity'])@F,
               basis.T@(prod.v(k['position_unity'])-origin),k['camera_timestamp_us'])

def read_inputs(root,native=None):
    """Honor the two capture contracts. Never treat a head pose as an optical pose."""
    root=treepath(Path(root))
    eyes=[]; anchors=np.empty((0,3)); evidence={}
    if native is not None:
        eyes,_,evidence,dense=native
        kind='quest_rgbd_clip'
    elif (root/'scan_meta.json').is_file():
        receipt,names,meta,hashes,evidence=scan.inspect(root)
        md=scan.obj(root/'scan_meta.json',2*MIB)
        rows=list(scan.lines(root/'trajectory.jsonl',3+2*len(names)*60000,2*len(names)))
        origin=np.zeros(3);basis=np.eye(3)
        for i,row in enumerate(names):
            eyes.append([eye(root/name,hashes[2*i+j],rows[2*i+j],origin,basis,True)
                         for j,name in enumerate(row)])
        if 'depth_surface_points.json' in meta:
            obj=scan.obj(root/'depth_surface_points.json',4*MIB)
            require(obj.get('coordinate_space')=='unity_tracking_meters' and
                    obj.get('source')=='quest_mruk_environment_raycast' and
                    isinstance(obj.get('points'),list) and len(obj['points'])<=4100,
                    'unrecognized sparse depth coordinates/source')
            anchors=np.array([prod.v(p) for p in obj['points']],float).reshape(-1,3)
            require(np.isfinite(anchors).all() and np.all(np.abs(anchors)<300),'invalid sparse depth')
        kind='quest_scan'
    else:
        prod.verify_capture(root)
        md=scan.obj(root/'capture.json',30_000_000)
        require(md.get('device')=='Quest','No verified optical-to-world transform for this device')
        top=prod.quest_jpeg_principal_from_top(md)
        origin=prod.v(md['pivot']);basis=prod.rot(md['zero_yaw']).astype(float)
        evidence['capture.json']=prod.digest(root/'capture.json')
        for sr in sorted(md['samples'],key=lambda t:t['cell']):
            pair=[]
            for side in prod.S:
                e=sr[side];k=json.loads(e['calibration_json'])
                pair.append(eye(root/e['file'],e['sha256'],k,origin,basis,top))
            eyes.append(pair)
        kind='quest_panorama'
    n=len(eyes)
    require(8<=n and (kind=='quest_scan' or n<=1050) and len({e.sha for pair in eyes for e in pair})==2*n,'incomplete or duplicated observations')
    sizes={(e.w,e.h) for pair in eyes for e in pair}
    require(len(sizes)==1,'mixed camera resolutions')
    skew=np.array([abs(l.stamp-r.stamp) for l,r in eyes])
    require(max(skew)<=9000,'pair skew exceeds 9 ms')
    baseline=np.array([np.linalg.norm(r.C-l.C) for l,r in eyes])
    require(.025<=min(baseline) and max(baseline)<=.16 and np.ptp(baseline)<=.018,'unstable stereo scale')
    require(all(np.dot(r.C-l.C,l.R[:,0])>.75*np.linalg.norm(r.C-l.C) for l,r in eyes),
            'reversed stereo rig')
    report=dict(kind=kind,observedPairs=n,baselineMeters=pct(baseline),skewUs=pct(skew),
                metadataSha256=evidence,coordinateSystem='Unity metres; +x right +y up +z forward; pixel centres +y down',
                distortion='native SDK pinhole JPEG; no unmeasured lens correction',
                cameraTiming='measured stereo timestamps; exposure-to-pose synchrony NOT asserted',
                sparseDepth=dict(inputPoints=len(anchors),scope='coarse unpaired world samples, NOT a dense image or an exposure timestamp'))
    if native is not None:
        report['nativeDepth']=dense;report['observedPairs']=dense['originalPairs']
        report['distortion']='native pinhole HEVC frame; lossless PNG staging; no unmeasured lens model'
    return eyes,anchors,report

def still_depth(root,eyes,report):
    """Load sparse-in-time, dense-in-space attachments without changing RGB calibration.
    Pair IDs are acquisition order; panorama cells need not be captured in numeric order.
    """
    pano=report['kind']=='quest_panorama'
    md=scan.obj(root/('capture.json' if pano else 'scan_meta.json'),30_000_000)
    members=scan.native_members(root,md)
    if not members:return None
    evidence=report['metadataSha256']
    evidence['native_depth_diagnostics.json']=prod.digest(members['native_depth_diagnostics.json'])
    if not md.get('native_left') and not md.get('native_right'):
        report['depthDiagnostic']='No committed native maps; stereo-only depth'
        return None
    rows=[];world_to_local=None
    if pano:
        order=[s['cell'] for s in md['samples']]
        for shot in md['samples']:
            for side in prod.S:
                e=shot[side]
                k=json.loads(e['calibration_json'])
                rows.append(dict(k,image=e['file']))
        basis=prod.rot(md['zero_yaw']).astype(float)
        world_to_local=np.eye(4);world_to_local[:3,:3]=basis.T
        world_to_local[:3,3]=-basis.T@prod.v(md['pivot'])
    else:
        rows=list(scan.lines(root/'trajectory.jsonl',3+2*len(eyes)*60000,2*len(eyes)))
        order=list(range(len(eyes)))
    from dense_clip import read_depth
    return read_depth(root,eyes,rows,md,evidence,order,world_to_local)

def choose(eyes,limit):
    if len(eyes)<=limit:return list(range(len(eyes)))
    # Coverage-preserving max-min selection in metric position and optical direction.
    x=np.stack([np.r_[.5*(l.C+r.C),.60*l.R[:,2]] for l,r in eyes])
    selected=[0];dist=np.full(len(x),np.inf)
    for _ in range(limit-1):
        dist=np.minimum(dist,((x-x[selected[-1]])**2).sum(1));dist[selected]=-1
        selected.append(int(dist.argmax()))
    return sorted(selected)

def mutual(a,b):
    x,d=a;y,e=b
    if d is None or e is None or min(len(d),len(e))<2:return np.empty((2,0),int)
    matcher=cv2.BFMatcher()
    left=matcher.knnMatch(d,e,k=2);right=matcher.knnMatch(e,d,k=2)
    good=[(p.queryIdx,p.trainIdx) for p,q in left if p.distance<.74*q.distance
          and right[p.trainIdx][0].trainIdx==p.queryIdx
          and right[p.trainIdx][0].distance<.74*right[p.trainIdx][1].distance]
    return np.array(good,int).reshape(-1,2).T

class Rig:
    def __init__(self,root,edge=640,limit=144,exclude=(),workspace=None):
        cv2.setNumThreads(1);cv2.ocl.setUseOpenCL(False);cv2.setRNGSeed(23)
        self.root=Path(root)
        native=None
        if (self.root/"manifest.json").is_file() and not any((self.root/n).exists() for n in ["scan_meta.json","capture.json"]):
            from dense_clip import load
            require(workspace is not None and not exclude,"native clip must have an isolated RGB workspace")
            native=load(self.root,workspace,limit)
        self.hardware=native[1] if native is not None else None
        eyes,self.anchors,self.report=read_inputs(root,native)
        if native is None:
            self.hardware=still_depth(self.root,eyes,self.report)
        ids=choose(eyes,limit)
        self.ids=[i for i in ids if i not in exclude]
        if native is None and self.hardware:
            selected=[r for (k,_),(r,m) in self.hardware.items() if k in self.ids]
            self.report['nativeDepth']=dict(originalPairs=len(eyes),originalIndices=self.ids,
                receiptMaps=len(self.hardware),selectedMaps=len(selected),
                runtimeTimestampMaps=sum(r["timestamp_ns"]>0 for r in selected),
                associationDeltaMs=pct([r["association_delta_ms"] for r in selected],[50,95,100]),
                timeBasis='monotonic arrival; exposure synchronization not claimed',
                encoding='XR_META_environment_depth float32 axial Z metres; per-eye pose, FOV, top row +Y')
        self.eyes=[eyes[i] for i in self.ids]; self.n=len(self.eyes)
        assert self.n>=4
        self.report.update(selectedPairs=self.n,sourceIndices=native[3]["originalIndices"] if native is not None else self.ids,
                           imageSha256=[[e.sha for e in pair] for pair in self.eyes])
        e=eyes[0][0]
        self.w=min(e.w,edge);self.h=round(e.h*self.w/e.w)
        self.report['workSize']=[self.w,self.h]
        self.K=np.array([[e.scaleK(self.w,self.h)for e in p] for p in self.eyes])
        self.C=np.array([[e.C for e in p] for p in self.eyes])
        self.R=np.array([[e.R for e in p] for p in self.eyes])
        self.rawR=self.R.copy();self.rawC=self.C.copy()
        self.forward=self.R[:,0,:,2]
        self.gain=np.ones(self.n)
        self.blur=np.ones(self.n)
        self.cache=OrderedDict();self.bytes=0
        self.depths=None;self.conf=None
        self.rect=[]

    def load(self,i,j):
        key=int(i),int(j);data=self.cache.pop(key,None)
        if data is None:
            data=raw_image(self.eyes[i][j])
            while self.cache and self.bytes+data.nbytes>220*MIB:
                self.bytes-=self.cache.popitem(last=False)[1].nbytes
            self.bytes+=data.nbytes
        self.cache[key]=data
        return data

    def small(self,i,j):
        return cv2.resize(self.load(i,j),(self.w,self.h),interpolation=cv2.INTER_AREA)

    def rectify(self,i):
        l,r=self.R[i];pl,pr=self.C[i]
        k,b=self.K[i];rel=r.T@l;t=r.T@(pl-pr)
        a,c,p,q,_,_,_=cv2.stereoRectify(k,None,b,None,(self.w,self.h),rel,t.reshape(3,1),
                                        flags=cv2.CALIB_ZERO_DISPARITY,alpha=0)
        require(q[0,3]<-.1 and np.isfinite(p).all() and .15*self.w<p[0,0]<5*self.w,'invalid rectified stereo geometry')
        return (a,c),p[:,:3],-q[0,3]

    def triangulate(self,i,L,R):
        U,P,fB=self.rect[i]
        pts=[cv2.undistortPoints(a.reshape(-1,1,2),self.K[i,j],None,R=U[j],P=P).reshape(-1,2)
             for j,a in enumerate((L,R))]
        d=pts[0]-pts[1];z=fB/np.maximum(.001,d[:,0])
        rays=hvec(pts[0])@np.linalg.inv(P).T@U[0]@self.R[i,0].T
        return self.C[i,0]+rays*z[:,None],(d[:,0]>1.25)&(z>.22)&(z<14)&(abs(d[:,1])<2),abs(d[:,1])

    def calibrate(self):
        timer=time.monotonic()
        sift=cv2.SIFT_create(nfeatures=1150)
        features=[];self.rect=[];skews=[];matches=[]
        for i in range(self.n):
            pair=[];sharp=[]
            for j in (0,1):
                g=cv2.cvtColor(self.small(i,j),cv2.COLOR_BGR2GRAY)
                k,desc=sift.detectAndCompute(g,None)
                pair.append((np.float32([v.pt for v in k]).reshape(-1,2),desc))
                sharp.append(np.var(cv2.Laplacian(g,cv2.CV_32F)))
            self.blur[i]=min(sharp)
            features.append(pair)
            self.rect.append(self.rectify(i))
            u,v=mutual(*pair)
            if len(u)>=8:
                _,mask=cv2.findFundamentalMat(pair[0][0][u],pair[1][0][v],cv2.FM_RANSAC,1.35,.995)
                if mask is not None:
                    u,v=u[mask.ravel()>0],v[mask.ravel()>0]
                if len(u)>=8:skews.extend(self.triangulate(i,pair[0][0][u],pair[1][0][v])[2])
            matches.append((u,v))
        self.blur=np.clip(np.sqrt(self.blur/max(1,np.median(self.blur))),.32,1.25)
        self.report['epipolar']={'matches':len(skews),'verticalPx':pct(skews),'scaleWidth':self.w}
        require(len(skews)>=36 and np.median(skews)<1.5 and np.percentile(skews,95)<4.0,
                'insufficient calibrated stereo agreement; use a calibrated scene or visual SfM, not invented metric depth')
        centers=self.C.mean(axis=1)
        rays=self.forward
        obs=[]
        rng=np.random.default_rng(17)
        cache={}
        def assoc(a,b):
            if (a,b) in cache:return cache[a,b]
            if (b,a) in cache:return cache[b,a][::-1]
            z=mutual(features[a][0],features[b][0]);cache[a,b]=z
            return z
        for i in range(self.n):
            u,v=matches[i]
            if len(u)<6:continue
            x,ok,_=self.triangulate(i,features[i][0][0][u],features[i][1][0][v])
            ang=rays@rays[i]
            distance=np.linalg.norm(centers-centers[i],axis=1)
            cost=(1-ang)+.18*distance
            near=[int(j) for j in np.argsort(cost) if j!=i and ang[j]>.45][:7]
            for j in near:
                lm=dict(zip(*assoc(i,j)));rm=dict(zip(*mutual(features[i][1],features[j][0])))
                ids=[k for k in np.flatnonzero(ok) if u[k] in lm and lm[u[k]]==rm.get(v[k])]
                if len(ids)<5:continue
                if len(ids)>115:ids=rng.choice(ids,115,replace=False)
                key=f'{min(i,j)}:{max(i,j)}'
                fold=int(hashlib.sha256(key.encode()).hexdigest()[:8],16)%5
                for k in ids:obs.append((i,j,x[k],features[j][0][0][lm[u[k]]],fold))
        self._refine(obs,centers)
        self.report['calibrationSeconds']=round(time.monotonic()-timer,3)
        log(self.report['rigAdjustment'])
        return self

    def _refine(self,obs,O):
        n=self.n;z=np.zeros((n,6));cap=np.array([.03]*3+[.045]*3)
        info=self.report['rigAdjustment']={'accepted':False,'observations':len(obs),
              'method':'single rigid transform per stereo pair; deterministic edge split 60% fit, 20% guard, 20% untouched audit',
              'scaleWidth':self.w,'heldOutType':'unordered edges; not a fully unseen scene'}
        if len(obs)<60:
            info['reason']='too few cycles; source poses retained'
            return
        src,dst,xyz,xy,fold=map(np.asarray,zip(*obs))
        ids=np.flatnonzero(fold>=2);gate=np.flatnonzero(fold==1);test=np.flatnonzero(fold==0)
        info.update(trainingN=len(ids),selectionN=len(gate),testN=len(test))
        if min(len(ids),len(gate),len(test))<20:
            info['reason']='inadequate independent checks; source poses retained'
            return
        def mul(A,X):return np.einsum('nij,nj->ni',A,X)
        R=self.R[:,0].copy();C=self.C[:,0].copy();K=self.K[:,0]
        def error(params,index,rotation_only=False):
            Z=params.reshape(n,6);RU=Rotation.from_rotvec(Z[:,:3]).as_matrix();t=Z[:,3:]
            I,J=src[index],dst[index]
            if rotation_only:
                Y=xyz[index]-C[I]
            else:
                X=mul(RU[I],xyz[index]-O[I])+O[I]+t[I]
                Y=mul(RU[J].transpose(0,2,1),X-O[J]-t[J])+O[J]-C[J]
            pr=mul(K[J],mul(R[J].transpose(0,2,1),Y))
            return pr[:,:2]/np.maximum(pr[:,2:],.001)-xy[index]
        def residual(th):return np.r_[error(th,ids).ravel(),th/np.tile([.0036]*3+[.005625]*3,n)]
        rows=np.repeat(np.arange(2*len(ids)),12)
        cols=np.repeat(np.concatenate([src[ids,None]*6+np.arange(6),dst[ids,None]*6+np.arange(6)],1),2,axis=0).ravel()
        rows=np.r_[rows,np.arange(6*n)+2*len(ids)];cols=np.r_[cols,np.arange(6*n)]
        sparse=coo_matrix((np.ones(len(rows),bool),(rows,cols)),shape=(2*len(ids)+6*n,6*n)).tocsr()
        scale=np.tile([.01]*3+[.014]*3,n)
        fit=least_squares(residual,z.ravel(),jac_sparsity=sparse,x_scale=scale,
                          loss='soft_l1',f_scale=1.1,max_nfev=15,ftol=3e-5)
        T=np.clip(fit.x.reshape(n,6),-cap,cap)
        ok=np.isfinite(T).all()
        T[~np.isfinite(T)]=0
        before=np.linalg.norm(error(z,gate),axis=1);after=np.linalg.norm(error(T,gate),axis=1)
        accept=bool(ok and np.median(after)<np.median(before)*.98 and np.percentile(after,95)<=np.percentile(before,95)*1.02)
        if not accept:T=z
        info.update(accepted=accept,selectionBefore=pct(before),selectionProposed=pct(after),
                    testBefore=pct(np.linalg.norm(error(z,test),axis=1)),
                    testRotationOnly=pct(np.linalg.norm(error(z,test,True),axis=1)),
                    testAfter=pct(np.linalg.norm(error(T,test),axis=1)),
                    metersCorrection=pct(np.linalg.norm(T[:,3:],axis=1)),
                    degreesCorrection=pct(np.degrees(np.linalg.norm(T[:,:3],axis=1))),
                    supportedPairs=int(len(np.unique(np.r_[src[ids],dst[ids]]))))
        U=Rotation.from_rotvec(T[:,:3]).as_matrix()
        self.R=U[:,None]@self.R
        self.C=(U[:,None]@(self.C-O[:,None])[...,None])[...,0]+O[:,None]+T[:,None,3:]
        self.forward=self.R[:,0,:,2]

    @staticmethod
    def refine_disparity(images,j,d,xx,yy):
        # Two bounded, robust 1D Lucas-Kanade updates in rectified coordinates.
        # Exposure offset is removed in the patch. Updates without horizontal
        # gradient evidence or straddling a disparity step are not trusted.
        src=images[1-j].astype('f')
        target=images[j].astype('f')
        sign=1 if j else -1
        grad=cv2.Sobel(src,cv2.CV_32F,1,0,ksize=3,scale=.125)
        box=lambda a:cv2.boxFilter(a,-1,(7,7))
        avg=box(d);variance=np.maximum(0,box(d*d)-avg*avg)
        stable=(variance<.38)&(d>=1.75)
        current=d.copy()
        for _ in range(2):
            mapped=xx+sign*current
            expected=cv2.remap(src,mapped,yy,cv2.INTER_LINEAR)
            slope=sign*cv2.remap(grad,mapped,yy,cv2.INTER_LINEAR)
            err=expected-target;err-=box(err)
            robust=1/(1+(err/24)**2)
            w=box(robust*slope*slope)
            step=-box(robust*err*slope)/np.maximum(8,w)
            current+=np.where(stable&(w>28),np.clip(.78*step,-.34,.34),0)
        # Validate on the actual resampled patch and retain the original where
        # confidence did not improve. Never invent a previously invalid match.
        def cost(delta):
            e=cv2.remap(src,xx+sign*delta,yy,cv2.INTER_LINEAR)-target
            return box(np.minimum((e-box(e))**2,42**2))
        return np.where(stable&(cost(current)<cost(d)*.985),current,d).astype('f')

    def depths_lr(self,subpixel=False):
        timer=time.monotonic();w,h=self.w,self.h
        num=max(16,min(160,(int(w*.16)//16)*16))
        def make(minimum):
            return cv2.StereoSGBM_create(minDisparity=minimum,numDisparities=num,blockSize=5,P1=200,P2=800,
                disp12MaxDiff=2,preFilterCap=31,uniquenessRatio=10,speckleWindowSize=64,
                speckleRange=2,mode=cv2.STEREO_SGBM_MODE_SGBM_3WAY)
        ml=make(0);mr=make(-num)
        yy,xx=np.indices((h,w),np.float32)
        self.depths=np.zeros((self.n,2,(h+1)//2,(w+1)//2),np.float16)
        self.conf=np.zeros_like(self.depths,dtype=np.uint8)
        valid=[]
        for i in range(self.n):
            U,P,fB=self.rect[i]
            g=[]
            for j in range(2):
                mapx,mapy=cv2.initUndistortRectifyMap(self.K[i,j],None,U[j],P,(w,h),cv2.CV_32FC1)
                rect=cv2.remap(self.small(i,j),mapx,mapy,cv2.INTER_LINEAR)
                g.append(cv2.cvtColor(rect,cv2.COLOR_BGR2GRAY))
            a=ml.compute(g[0],g[1]).astype('f')/16
            b=-mr.compute(g[1],g[0]).astype('f')/16
            if subpixel:
                a=self.refine_disparity(g,0,a,xx,yy);b=self.refine_disparity(g,1,b,xx,yy)
            for j,(d,other) in enumerate(((a,b),(b,a))):
                ix=xx+(1 if j else -1)*d
                cross=cv2.remap(other,ix,yy,cv2.INTER_NEAREST,borderMode=cv2.BORDER_CONSTANT,borderValue=-127)
                im=g[j]
                ld=cv2.remap(g[1-j],ix,yy,cv2.INTER_LINEAR)
                err=abs(ld.astype('f')-im)
                texture=cv2.blur(abs(cv2.Sobel(im,cv2.CV_32F,1,0))+abs(cv2.Sobel(im,cv2.CV_32F,0,1)),(7,7))
                z=fB/np.maximum(.01,d)
                diff=abs(cross-d)
                ok=(d>=1.75)&(d<=num-2)&(diff<1.1)&(texture>9)&(z>.23)&(z<14)&(err<55)
                ok&=(yy>4)&(yy<h-5)&(xx>4)&(xx<w-5)
                self.depths[i,j]=np.where(ok,z,0)[::2,::2]
                q=np.clip(texture/40,.15,1)*np.exp(-.5*(diff/.75)**2-.5*(err/32)**2)
                self.conf[i,j]=np.rint(np.where(ok,q*255,0)[::2,::2])
                valid.append(float(ok.mean()))
        self.report['lrDepth']={'patchRefinement':bool(subpixel),'validFraction':pct(valid,(5,50,95)), 'processingSeconds':round(time.monotonic()-timer,3),
            'source':'calibrated horizontal SGBM stereo, left/right consistency + texture + appearance; unobserved pixels invalid'}
        require(np.median(valid)>.015,'no reliable stereo depth; input may be dark or textureless')
        log(self.report['lrDepth'])
        if self.hardware is not None:
            from dense_clip import fuse
            fuse(self,self.hardware)
        return self

    def unproject(self,i,j=0,stride=1):
        U,P,_=self.rect[i];z=self.depths[i,j].astype('f');q=self.conf[i,j]
        y,x=np.where((z[::stride,::stride]>0)&(q[::stride,::stride]>10))
        y*=stride;x*=stride
        rays=hvec(np.stack([2*x,2*y],axis=1))@np.linalg.inv(P).T@U[j]@self.R[i,j].T
        return (rays*z[y,x,None]+self.C[i,j]).astype('f'),q[y,x].astype('f')/255

    def repro(self,X,i,j=0):
        U,P,_=self.rect[i]
        local=(X-self.C[i,j].astype('f'))@self.R[i,j].astype('f')
        a=local@U[j].T.astype('f')
        z=a[...,2];nz=np.maximum(z,.001)
        u=((a[...,0]/nz*P[0,0]+P[0,2])*.5).astype('f')
        v=((a[...,1]/nz*P[1,1]+P[1,2])*.5).astype('f')
        valid=(u>=1)&(u<self.w*.5-1)&(v>=1)&(v<self.h*.5-1)&(z>0)
        x=np.clip(np.rint(u).astype(np.int32),0,self.depths.shape[3]-1)
        y=np.clip(np.rint(v).astype(np.int32),0,self.depths.shape[2]-1)
        observed=self.depths[i,j,y,x].astype('f')
        known=valid&(observed>0)
        gap=np.abs(z-observed);tol=.038+.039*nz
        agree=known&(gap<=tol)
        reject=known&~agree
        k=self.K[i,j];zz=np.maximum(local[...,2],.001)
        x=(local[...,0]/zz*k[0,0]+k[0,2]).astype('f')
        y=(local[...,1]/zz*k[1,1]+k[1,2]).astype('f')
        margin=np.minimum(np.minimum(x,self.w-1-x)/self.w,np.minimum(y,self.h-1-y)/self.h)
        ok=(margin>.01)&(local[...,2]>.05)&~reject
        front=local[...,2]/np.maximum(np.linalg.norm(local,axis=-1),.01)
        return x,y,np.where(ok,front*np.clip(margin/.12,0,1),-1).astype('f'),agree,reject

    def color(self,i,j,x,y,full=True):
        e=self.eyes[i][j];src=self.load(i,j)
        if full:
            x=(x+.5)*(e.w/self.w)-.5;y=(y+.5)*(e.h/self.h)-.5
        else:src=cv2.resize(src,(self.w,self.h),interpolation=cv2.INTER_AREA)
        shape=x.shape
        if x.ndim==1:
            step=16000
            return np.concatenate([cv2.remap(src,x[a:a+step,None],y[a:a+step,None],cv2.INTER_LINEAR)[:,0]
                             for a in range(0,x.size,step)],axis=0) if x.size else np.empty((0,3),np.uint8)
        return cv2.remap(src,x.astype('f'),y.astype('f'),cv2.INTER_LINEAR)

    def balance(self):
        # Robust log-luminance graph with one bounded gain per binocular pair.
        rows=[];rhs=[];wg=[];deltas=[]
        for i in range(self.n):
            X,_=self.unproject(i,stride=4)
            if len(X)<32:continue
            ix,iy,sc,_,_=self.repro(X,i);base=self.color(i,0,ix,iy).mean(1)
            cost=(1-self.forward@self.forward[i])+.18*np.linalg.norm(self.C[:,0]-self.C[i,0],axis=1)
            for j in np.argsort(cost)[:8]:
                if j<=i:continue
                x,y,score,match,_=self.repro(X,j)
                ok=match&(sc>.64)&(score>.64)&(base>25)&(base<226)
                if ok.sum()<30:continue
                value=self.color(j,0,x[ok],y[ok]).mean(1)
                r=np.log(base[ok]/np.maximum(value,1))
                r=r[(value>25)&(value<226)&(abs(r)<.6)]
                if len(r)<30:continue
                b=np.median(r)
                if np.median(abs(r-b))>.14:continue
                row=np.zeros(self.n);row[j]=1;row[i]=-1
                rows.append(row);rhs.append(b);wg.append(min(1,len(r)/200))
        if rows:
            w=np.sqrt(wg)
            A=np.vstack([np.asarray(rows)*w[:,None],np.eye(self.n)*.25])
            b=np.r_[np.array(rhs)*w,np.zeros(self.n)]
            g=np.linalg.lstsq(A,b,rcond=None)[0]
            self.gain=np.exp(np.clip(g,-.17,.17))
        self.report['exposure']={'pairedScalarGains':pct(self.gain,(0,50,100)),'edgeCount':len(rows)}
        return self

    def check_sources(self):
        for key,digest in self.report['metadataSha256'].items():
            require(prod.digest(self.root/key)==digest,'metadata changed during reconstruction')
        for pair in self.eyes:
            for e in pair:require(prod.digest(e.path)==e.sha,'capture changed during processing')

    def save_intermediate(self,path):
        with Path(path).open('xb') as fh:
            np.savez(fh,report=json.dumps(self.report),depth=self.depths,confidence=self.conf,
                     C=self.C,R=self.R,gain=self.gain,blur=self.blur)
    def restore(self,path):
        # Only for local offline QA rerenders, never accepted as a capture input.
        with np.load(path,allow_pickle=False) as data:
            r=json.loads(str(data['report']))
            for k in ['metadataSha256','imageSha256','sourceIndices','workSize']:
                require(self.report[k]==r[k],'mismatched cached QA evidence')
            self.report=r
            self.depths=data['depth'];self.conf=data['confidence']
            self.C=data['C'];self.R=data['R'];self.blur=data['blur'];self.gain=data['gain']
            self.forward=self.R[:,0,:,2];self.rect=[self.rectify(i) for i in range(self.n)]
        return self
