"""Visibility-aware stereo panorama. Both target eyes select the same real camera
pair. No synthetic eye, no JSON-only pass and no implicit color in unobserved regions.
"""
from __future__ import annotations
import math, time, warnings
from pathlib import Path
import numpy as np
from scipy import ndimage
import cv2
from rigfusion import Rig,normal,pct,dump,prod,require,log

def uv_grid(xyz,width):
    r=np.maximum(1e-5,np.linalg.norm(xyz,axis=-1))
    u=((np.arctan2(xyz[...,0],xyz[...,2])/(2*np.pi)+.5)*width-.5)
    v=(.5-np.arcsin(np.clip(xyz[...,1]/r,-1,1))/np.pi)*(width//2)-.5
    return (np.rint(v).astype(np.int32).clip(0,width//2-1), np.rint(u).astype(np.int32)%width),r

def closest(mask,pad):
    a=np.pad(mask,((0,0),(pad,pad)),mode='wrap')
    dst,(y,x)=ndimage.distance_transform_edt(~a,return_indices=True)
    return dst[:,pad:-pad],(y[:,pad:-pad],(x[:,pad:-pad]-pad)%mask.shape[1])

def near_sphere(mask,rays,rad):
    # A degree of longitude near the pole is much smaller than one at the equator.
    # Use Cartesian angular distances at high latitude rather than trusting an ERP map.
    from scipy.spatial import cKDTree
    dst,(y,x)=closest(mask,rad+2)
    H,W=mask.shape
    for pole in (1,-1):
        candidate=(pole*rays[...,1]>.82)&(dst>1.5)
        active=mask&(pole*rays[...,1]>.50)
        if not active.any() or not candidate.any():continue
        sy,sx=np.where(active);cy,cx=np.where(candidate)
        tree=cKDTree(rays[sy,sx])
        d,k=tree.query(rays[cy,cx],workers=1,distance_upper_bound=2*math.sin(math.pi*rad/W))
        improve=np.isfinite(d)&(d<dst[cy,cx]*2*math.pi/W)
        cy,cx,k=cy[improve],cx[improve],k[improve]
        dst[cy,cx]=np.arcsin(.5*d[improve])*W/math.pi
        x[cy,cx]=sx[k];y[cy,cx]=sy[k]
    return dst,(y,x)

def plane_support(depth,mask,rays):
    """Local hypotheses are never counted as stereo-measured geometry."""
    rng=np.random.default_rng(314159)
    cloud=rays[mask]*depth[mask,None]
    cloud=cloud[rng.choice(len(cloud),size=min(24000,len(cloud)),replace=False)]
    score=np.full(depth.shape,-1e6,np.float32);res=np.full(depth.shape,np.nan,np.float32)
    plane_metrics=[]
    for step in range(20):
        if len(cloud)<290:break
        q=cloud[rng.integers(0,len(cloud),(320,3))]
        n=np.cross(q[:,1]-q[:,0],q[:,2]-q[:,0]);norm=np.linalg.norm(n,axis=1);n/=np.maximum(norm[:,None],1e-5)
        k=(n*q[:,0]).sum(1);good=(norm>.075)&(abs(k)>.12)
        if not good.any():break
        n=n[good];k=k[good]
        votes=(abs(cloud@n.T-k)<.025).sum(0)
        j=votes.argmax();keep=np.abs(cloud@n[j]-k[j])<.027
        if keep.sum()<160:break
        for _ in range(3):
            C=cloud[keep];mean=C.mean(0)
            _,_,v=np.linalg.svd(C-mean,full_matrices=False)
            vel=v[-1];b=vel@mean;keep=abs(cloud@vel-b)<.023
        cloud=cloud[~keep]
        den=rays@vel
        plane=b/np.where(abs(den)>.22,den,np.nan)
        valid=(plane>.32)&(plane<10)
        aligned=valid&mask&(abs(plane-depth)<.023+.022*plane)
        density=cv2.boxFilter(aligned.astype('f'),-1,(7,7));support=aligned&(density>.23)
        if support.sum()<115:continue
        rad=max(22,int(depth.shape[1]*.056))
        dst,_=near_sphere(support,rays,rad)
        target=-dst+12*density
        improve=(target>score)&valid&(dst<rad)
        score[improve]=target[improve];res[improve]=plane[improve]
        plane_metrics.append(int(support.sum()))
    return res,plane_metrics

def scene_depth(rig,width=1024):
    start=time.monotonic();h=width//2
    center=np.median(rig.C.mean(1),axis=0).astype('f')
    z=np.full((rig.n,h,width),np.nan,'f2')
    for i in range(rig.n):
        layer=np.full(h*width,np.inf,'f')
        for j in (0,1):
            X,conf=rig.unproject(i,j);X=X[conf>.085]
            (y,x),r=uv_grid(X-center,width)
            np.minimum.at(layer,y*width+x,r)
        layer[~np.isfinite(layer)]=np.nan
        z[i]=layer.reshape(h,width)
    med=np.empty((h,width),'f')
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        for y in range(0,h,32):
            med[y:y+32]=np.nanmedian(z[:,y:y+32].astype('f'),axis=0)
    support=np.zeros_like(med,'u2');sumz=np.zeros_like(med)
    for di in z:
        ok=abs(di-med)<.04+.04*med
        support+=ok;sumz+=np.where(ok,di,0)
    del z
    strict=support>=2
    require(strict.mean()>.12,'insufficient independent geometry for a stereo panorama')
    measured=np.where(strict,sumz/np.maximum(support,1),np.nan)
    rays=prod.rays(width,0,width,0,h)
    nearest,indices=near_sphere(strict,rays,max(80,width//8))
    approx=measured[indices]
    plane,supports=plane_support(measured,strict,rays)
    spacing=width/1024
    # A coarse hypothesis can only survive texture selection if independently
    # corroborated by multiple real camera pairs. Unknown rays are never promoted.
    cls=np.select([strict,nearest<=2.5*spacing,np.isfinite(plane),nearest<=48*spacing],
                  [4,3,2,1],default=0).astype('u1')
    depth=np.where(cls==2,plane,approx)
    # Edge-aware smoothing limits disparity flutter on flat walls, not across discontinuities.
    pad=np.pad(depth,((0,0),(4,4)),mode='wrap')
    smooth=cv2.bilateralFilter(pad.astype('f'),5,.038,1.25)[:,4:-4]
    depth=np.where(abs(smooth-depth)<.04,smooth,depth).astype('f')
    if len(rig.anchors):
        (ay,ax),dist=uv_grid(rig.anchors-center,width)
        ok=(abs(depth[ay,ax]-dist)<.055)&(cls[ay,ax]>=3)
        depth[ay[ok],ax[ok]]=.9*depth[ay[ok],ax[ok]]+.1*dist[ok]
        rig.report['sparseDepth']['corroboratedOnPanorama']=int(ok.sum())
    rig.report['rangeFusion']=dict(radialSize=[width,h],observedTwoOrMore=float(strict.mean()),
        planeSupport=supports,classes={'0':'no depth','1':'local hypothesis','2':'plane hypothesis',
           '3':'short interpolation','4':'multiple independent stereo pairs'},seconds=round(time.monotonic()-start,3))
    return center,depth,cls

def sample_depth(depth,cls,vec):
    (y,x),_=uv_grid(vec,depth.shape[1])
    return depth[y,x],cls[y,x]

def project_eyes(d,center,depth,cls,ipd,attenuation):
    # ODS direct projection for each eye. The effective target pupil baseline
    # tapers smoothly with latitude (distinct physical inputs remain distinct).
    tangent=np.stack([d[...,2],np.zeros_like(d[...,0]),-d[...,0]],-1)
    strength=np.power(np.clip(1-d[...,1]**2,0.,1.),attenuation)
    radial,labels=sample_depth(depth,cls,d);points=[]
    # Bound excessive near disparity for comfortable head turns. This is disclosed
    # virtual ODS compression, not a synthetic second eye.
    strength=strength/np.sqrt(1+(.65/np.maximum(.18,radial))**4)
    o=tangent*(np.float32(.5*ipd)*strength[...,None])
    r0=radial.copy();common=labels.copy()
    for sign in [-1,1]:
        p=sign*o;rho=r0
        for _ in range(2):
            X=p+rho[...,None]*d
            z,cl=sample_depth(depth,cls,X)
            common=np.minimum(common,cl)
            rho=np.sqrt(np.maximum(.002,z*z-(p*p).sum(axis=-1)))
        points.append((center+p+rho[...,None]*d).astype('f'))
    return points,common

def sweep_missing(rig,center,depth,cls,ipd,attenuation,work,thumb,owner,weights,cov,classes):
    """Resolve isolated low-support rays with an inverse-depth sweep across paired
    observations. Do not paint missing pixels, extrapolate colour, or reuse one eye.
    Retain confidence label 1: hypothesis, not direct range data."""
    y,x=np.where(cov==0)
    extra=np.zeros_like(weights)
    report={'attempted':0,'recovered':0,'rule':'three independent real pairs in color consensus, or two with measured depth'}
    if len(x)==0 or len(x)>min(.06*cov.size,75000):return extra,report
    # Process one spherical neighborhood at a time, retaining occlusion checks
    # as well as both RGB channels from the same source pair.
    tile=(y//96)*(work//128+1)+x//128
    order=np.argsort(tile);yy,xx=y[order],x[order]
    lon=((xx+.5)/work-.5)*(2*np.pi)
    lat=(.5-(yy+.5)/(work//2))*np.pi
    dirs=np.stack([np.cos(lat)*np.sin(lon),np.sin(lat),np.cos(lat)*np.cos(lon)],-1).astype('f')
    for a in np.r_[0,np.flatnonzero(np.diff(tile[order]))+1]:
        end=np.searchsorted(tile[order],tile[order[a]],side='right')
        for start in range(a,end,420):
            sl=slice(start,min(end,start+420))
            v=dirs[sl];sy,sx=yy[sl],xx[sl]
            old,k=sample_depth(depth,cls,v)
            # Restrict this refinement to local surfaces rather than inventing
            # distant geometry when the source set has no coverage.
            good=(k>0)&(old>.3)
            if not good.any():continue
            v=v[good];sy=sy[good];sx=sx[good];old=old[good]
            report['attempted']+=len(v)
            sub=np.flatnonzero(rig.forward@normal(v.mean(0))>.34)
            if len(sub)<2:continue
            candidate=np.clip(old[:,None]*np.array([1,.985,1.015,.96,1.04,.91,1.09,.82,1.18,.71,1.32,.6,1.55,.45,1.8],dtype='f'),.31,9.5)
            pts=points_at_radius(v[:,None,:],candidate,center,ipd,attenuation)
            quality=[];colors=[];measure=[]
            for i in sub:
                samples=[];scores=[];agree=[]
                for j in range(2):
                    u,t,q,ok,_=rig.repro(pts[j],i,j)
                    samples.append(np.clip(cv2.remap(thumb[i][j],u,t,cv2.INTER_LINEAR).astype('f')*float(rig.gain[i]),0,255))
                    scores.append(q);agree.append(ok)
                score=np.minimum(*scores)
                quality.append(score);colors.append(samples);measure.append(agree[0]&agree[1])
            q=np.stack(quality);color=np.stack(colors);measured=np.stack(measure)
            mask=q>.27
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                mid=np.nanmedian(np.where(mask[:,None,:,:,None],color,np.nan),axis=0)
            error=np.max(np.abs(color-np.nan_to_num(mid,nan=-100)),axis=(1,4))
            reliable=mask&(error<21)
            counts=reliable.sum(0)
            paired=(measured&reliable).sum(0)
            viable=(counts>=3)|((counts>=2)&(paired>=1))
            rank=np.where(reliable,q+.12*measured-.35*np.minimum(error/21,1),-100)
            score=np.where(viable,rank.max(0)+.12*np.minimum(counts,5)+.15*np.minimum(paired,2)
                   -.45*np.abs(np.log(candidate/old[:,None])),-100)
            ix=np.where(viable.any(1))[0]
            if not len(ix):continue
            col=np.argmax(score,axis=1)[ix]
            ranked=np.argsort(rank[:,ix,col],axis=0);p=ranked[-1];b=ranked[-2]
            Y,X=sy[ix],sx[ix]
            owner[0,Y,X]=sub[p]
            runner=rank[p,ix,col]-rank[b,ix,col]<.06
            owner[1,Y,X]=np.where(runner,sub[b],-1)
            weights[Y,X]=0
            classes[Y,X]=1;cov[Y,X]=255
            extra[Y,X]=candidate[ix,col];report['recovered']+=len(ix)
    return extra,report

def points_at_radius(d,radial,center,ipd,attenuation):
    tangent=np.stack([d[...,2],np.zeros_like(d[...,0]),-d[...,0]],-1)
    strength=np.power(np.clip(1-d[...,1]**2,0.,1.),attenuation)/np.sqrt(1+(.65/np.maximum(.18,radial))**4)
    offset=tangent*(np.float32(.5*ipd)*strength[...,None])
    rho=np.sqrt(np.maximum(.002,radial**2-(offset*offset).sum(-1)))
    return [(center+rho[...,None]*d+sign*offset).astype('f') for sign in [-1,1]]

def compose(rig,width,*,attenuation=1.45,depth_cache=None):
    t=time.monotonic();height=width//2
    center,depth,cls=scene_depth(rig) if depth_cache is None else depth_cache
    ipd=float(np.median(np.linalg.norm(rig.C[:,1]-rig.C[:,0],axis=1)))
    thumb=[[rig.small(i,j) for j in range(2)] for i in range(rig.n)]
    rig.cache.clear();rig.bytes=0
    work=width;h=work//2
    owner=np.full((2,h,work),-1,'i2');classes=np.zeros((h,work),'u1')
    weights=np.zeros((h,work),'f')
    cov=np.zeros((h,work),'u1')
    obs=0;visibility=0;disagree=0
    for sy in range(0,h,96):
        for sx in range(0,work,128):
            d=prod.rays(work,sx,min(sx+128,work),sy,min(sy+96,h))
            a,b=d.shape[:2];sl=(slice(sy,sy+a),slice(sx,sx+b))
            X,cl=project_eyes(d,center,depth,cls,ipd,attenuation)
            directions=rig.forward@d[a//2,b//2]
            sub=np.flatnonzero(directions>.33)
            if not len(sub):continue
            rank=[];colors=[];trusted=[]
            for i in sub:
                qs=[];ims=[];match=[]
                for j in (0,1):
                    u,v,q,ok,conflict=rig.repro(X[j],i,j)
                    ims.append(cv2.remap(thumb[i][j],u,v,cv2.INTER_LINEAR))
                    qs.append(q);match.append(ok)
                    visibility+=int(conflict.sum());obs+=int((ok|conflict).sum())
                score=np.minimum(*qs)
                rank.append(score);trusted.append(match[0]&match[1])
                colors.append(ims)
            geom=np.stack(rank)
            pixels=np.asarray(colors)
            gains=rig.gain[sub].astype('f')[:,None,None]
            brightness=np.minimum(255,pixels.mean(axis=(1,-1),dtype=np.float32)*gains)
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                median=np.nanmedian(np.where(geom>.58,brightness,np.nan),axis=0)
            delta=abs(brightness-np.nan_to_num(median,nan=-100))
            # Pair-tied owner selection: near-ties favor sharp, geometry-consistent exposures.
            support=((delta<17)&(geom>.54)).sum(0)
            admissible=(cl>=3)|((cl==2)&(support>=3))|((cl==1)&(support>=4))
            # Discourage speckled source switches in uniform texture.
            affinity=.036*np.stack(trusted)-.16*np.minimum(1,delta/28)
            prior=np.stack([cv2.GaussianBlur(v.astype('f'),(7,7),1.65) for v in affinity])
            score=geom+.4*affinity+.6*prior+.042*(rig.blur[sub,None,None]-1)
            score=np.where(geom>0,score,-10)
            ids=np.argsort(score,axis=0)
            u,v=np.indices((a,b))
            p,q=ids[-1],ids[-2] if len(sub)>1 else ids[-1]
            s0=score[p,u,v];s1=score[q,u,v]
            one=admissible&(cl>0)&(s0>0)
            two=one&(s1>0)&(p!=q)
            # Do not double edges: photometrically inconsistent contenders never blend.
            agreement=abs(brightness[p,u,v]-brightness[q,u,v])
            w=.5*np.clip(1-(s0-s1)/.045,0,1)*np.clip(1-agreement/24,0,1)*two
            disagree+=int((two&(agreement>24)).sum())
            owner[(0,)+sl]=np.where(one,sub[p],-1)
            # Retain the runner-up around seams for independent observed texture QA.
            owner[(1,)+sl]=np.where(two&((s0-s1)<.06),sub[q],-1)
            weights[sl]=w;classes[sl]=np.where(one,cl,0)
            cov[sl]=one.astype('u1')*128+two.astype('u1')*127
        if sy%384==0:log('spherical source voting row '+str(sy))
    extra,report=sweep_missing(rig,center,depth,cls,ipd,attenuation,work,thumb,owner,weights,cov,classes)
    rig.report["secondarySweep"]=report
    log(report)
    del thumb
    color=[np.zeros((height,width,3),'u1') for j in (0,1)]
    seam_samples=[];per_cam={}
    # Native JPEG sampling only. Keep the source L and R separate for every ray.
    for start in range(0,height,192):
        end=min(height,start+192)
        d=prod.rays(width,0,width,start,end);vv,_=project_eyes(d,center,depth,cls,ipd,attenuation)
        revise=extra[start:end]>0
        if revise.any():
            pts=points_at_radius(d[revise],extra[start:end][revise],center,ipd,attenuation)
            for j in range(2):vv[j][revise]=pts[j]
        subset=owner[:,start:end];alpha=weights[start:end]
        for j in (0,1):
            result=np.zeros((*subset.shape,3),'u1')
            for i in np.unique(subset):
                if i<0:continue
                k,y,x=np.where(subset==i)
                u,v,q,ok,conflict=rig.repro(vv[j][y,x],i,j)
                samples=np.clip(rig.color(i,j,u,v)*rig.gain[i]+.5,0,255).astype('u1')
                good=q>0
                result[k[good],y[good],x[good]]=samples[good]
                if (~good).any():
                    invalid=(~good)&(k==0)
                    cov[start+y[invalid],x[invalid]]=0;classes[start+y[invalid],x[invalid]]=0
                    bad=(~good)&(k==1);alpha[y[bad],x[bad]]=0
            final=result[0]*(1-alpha[...,None])+result[1]*alpha[...,None]
            color[j][start:end]=np.clip(final+.5,0,255).astype('u1')
            valid=(subset[1,::6,::6]>=0)&(cov[start:end:6,::6]>0)
            delta=np.abs(result[0,::6,::6].astype('i2')-result[1,::6,::6]).max(-1)
            sm=subset[0,::6,::6];seam_samples.extend(delta[valid].tolist())
            for i in np.unique(sm[valid]):
                per_cam.setdefault(int(i),[]).extend(delta[valid&(sm==i)].tolist())
    for im in color:im[cov==0]=0
    owner0=np.where(cov>0,owner[0].astype(np.int32),65535).astype('u2')
    cm=dict(coveredFraction=round(float((cov>0).mean()),7),observationOverlapFraction=round(float((cov==255).mean()),7),
      polarCoverageMin=round(float(min((cov[:height//12]>0).mean(),(cov[-height//12:]>0).mean())),7),
      seamSamples=len(seam_samples),seamChannelDiffP50=prod.qval(seam_samples,50),
      seamChannelDiffP90=prod.qval(seam_samples,90),
      worstSlotSeamMedian=max([prod.qval(v,50) for v in per_cam.values() if len(v)>15] or [255]))
    rig.report['render']=dict(coverage=cm,conflictingZ=visibility,comparedZ=obs,
        largeDisagreements=disagree,requestedWidth=width,rankingWidth=work,
        targetBaselineM=ipd,nearBaselineTaper="1 / sqrt(1 + (0.65m / radius)^4)",latitudeTaper='cos(latitude) ^ '+str(1+2*attenuation),
        classFraction={str(i):round(float((classes==i).mean()),7) for i in range(5)},
        seconds=round(time.monotonic()-t,3))
    log(rig.report['render'])
    return color,cov,owner0,cm,classes
