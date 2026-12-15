"""Quest native stereo still: rectify with embedded optical geometry and verify on the real image pair."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import cv2
import numpy as np


def vector(obj, keys, lo, hi):
    a=np.asarray(tuple(float(obj[k]) for k in keys),dtype=np.float64)
    if not np.isfinite(a).all() or not ((a>=lo)&(a<=hi)).all():
        raise ValueError("bad optical value")
    return a


def qmat(q):
    q=q/np.linalg.norm(q)
    x,y,z,w=q
    return np.array([[1-2*(y*y+z*z),2*(x*y-z*w),2*(x*z+y*w)],
                     [2*(x*y+z*w),1-2*(x*x+z*z),2*(y*z-x*w)],
                     [2*(x*z-y*w),2*(y*z+x*w),1-2*(x*x+y*y)]])


def eye(row,w,h):
    k=vector(row["sensor_focal_length"],"xy",1,10000)
    c=vector(row["sensor_principal_point"],"xy",0,10000)
    sz=vector(row["sensor_resolution"],"xy",64,3840)
    scale=max(w/sz[0],h/sz[1]); k*=scale; c=c*scale-(sz*scale-[w,h])*.5
    if not (.2*w<c[0]<.8*w and .2*h<c[1]<.8*h and .30*w<k[0]<2*w and .30*h<k[1]<2*h):
        raise ValueError("optical center or focal invalid after capture crop")
    K=np.array([[k[0],0,c[0]],[0,k[1],c[1]],[0,0,1.]])
    pos=vector(row["position_unity"],"xyz",-300,300)
    q=vector(row["rotation_unity"],"xyzw",-1.01,1.01)
    if not .98<=np.linalg.norm(q)<=1.02:
        raise ValueError("camera pose quaternion not tracked")
    F=np.diag([1.,-1.,1.])
    return K, F@pos, F@qmat(q)@F


def imread(path):
    value=cv2.imdecode(np.fromfile(path,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
    if value is None:
        raise ValueError("unreadable eye image")
    return value


def correspond(left,right):
    # Real scene correspondence is separate evidence from nominal IMU/extrinsics.
    feature=cv2.SIFT_create(nfeatures=2500,contrastThreshold=.015)
    bf=cv2.BFMatcher(cv2.NORM_L2)
    A,ad=feature.detectAndCompute(cv2.cvtColor(left,cv2.COLOR_BGR2GRAY),None)
    B,bd=feature.detectAndCompute(cv2.cvtColor(right,cv2.COLOR_BGR2GRAY),None)
    if ad is None or bd is None or min(len(ad),len(bd))<24:
        raise ValueError("not enough image features")
    def best(p,q):
        return {pair[0].queryIdx:pair[0].trainIdx for pair in bf.knnMatch(p,q,k=2) if len(pair)==2 and pair[0].distance < .72*pair[1].distance}
    ab,ba=best(ad,bd),best(bd,ad)
    xy=[(A[i].pt,B[j].pt) for i,j in ab.items() if ba.get(j)==i]
    if len(xy)<24:
        raise ValueError("not enough independent cross-eye feature matches")
    l,r=np.float32(xy).transpose(1,0,2)
    FM,mask=cv2.findFundamentalMat(l,r,cv2.USAC_MAGSAC,1.3,.997,3000)
    if FM is None or mask is None or int(mask.sum())<24:
        raise ValueError("unverified captured epipolar correspondences")
    good=mask.ravel()==1
    return l[good].astype(np.float64),r[good].astype(np.float64)


def rectify(left,right,row,out):
    if left.shape!=right.shape:
        raise ValueError("eye dimensions differ")
    h,w=left.shape[:2]
    a,Ca,Ra=eye(row["l"],w,h); b,Cb,Rb=eye(row["r"],w,h)
    rel=Rb.T@Ra
    off=Rb.T@(Ca-Cb)
    if not .025<=np.linalg.norm(off)<=.14 or off[0]>-.015 or abs(off[1])>.012 or abs(off[2])>.02:
        raise ValueError("optical geometry is not a forward stereo camera rig")
    zero=np.zeros((5,),np.float64)
    L,R,PL,PR,_,ra,rb=cv2.stereoRectify(a,zero,b,zero,(w,h),rel,off.reshape(3,1),flags=cv2.CALIB_ZERO_DISPARITY,alpha=0.0)
    if PR[0,3]>=0 or abs(PR[1,3])>1e-5 or not .55<=PL[0,0]/a[0,0]<=1.55 or min(ra[2]*ra[3],rb[2]*rb[3])<.92*w*h:
        raise ValueError("unusable horizontal stereo projections or lost overlap")
    xyL,xyR=correspond(left,right)
    ul=cv2.undistortPoints(xyL.reshape(-1,1,2),a,zero,R=L,P=PL).reshape(-1,2)
    ur=cv2.undistortPoints(xyR.reshape(-1,1,2),b,zero,R=R,P=PR).reshape(-1,2)
    valid=np.logical_and.reduce([ul[:,0]>8,ul[:,0]<w-8,ur[:,0]>8,ur[:,0]<w-8,ul[:,1]>8,ul[:,1]<h-8,ur[:,1]>8,ur[:,1]<h-8])
    ul,ur=ul[valid],ur[valid]
    if len(ul)<24 or np.ptp(ul[:,0])<.22*w or np.ptp(ul[:,1])<.22*h:
        raise ValueError("stereo matches insufficiently spread across both frames")
    dy=np.abs(ul[:,1]-ur[:,1]); dx=ul[:,0]-ur[:,0]
    scale=min(w,h)/1200
    if np.median(dy)>max(.7,scale*.8) or np.percentile(dy,90)>max(1.8,scale*2.0) or (dx>=-1.5).mean()<.92:
        raise ValueError(f"rectification evidence fails: vertical p90={np.percentile(dy,90):.2f}, positive={(dx>=-1.5).mean():.3f}")
    for name,img,K,basis,P in (("left",left,a,L,PL),("right",right,b,R,PR)):
        remap=cv2.initUndistortRectifyMap(K,zero,basis,P,(w,h),cv2.CV_16SC2)
        result=cv2.remap(img,*remap,cv2.INTER_LINEAR,borderMode=cv2.BORDER_CONSTANT)
        ok,data=cv2.imencode(".jpg",result,[cv2.IMWRITE_JPEG_QUALITY,97])
        if not ok:raise ValueError("JPEG export unsuccessful")
        with (out/(name+".jpg")).open("xb") as f: f.write(data.tobytes())
    return dict(matches=int(len(ul)),vertical_px_median=float(np.median(dy)),vertical_px_p90=float(np.percentile(dy,90)),
                nonnegative_fraction=float((dx>=-1.5).mean()),baseline_m=float(np.linalg.norm(off)),width=w,height=h,
                focal_px=float(PL[0,0]),principal_x=float(PL[0,2]),principal_y=float(PL[1,2]))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("left",type=Path);p.add_argument("right",type=Path);p.add_argument("index",type=Path);p.add_argument("output",type=Path)
    a=p.parse_args()
    cv2.setNumThreads(2)
    with a.index.open(encoding="utf-8-sig") as f:
        row=json.loads(f.readline())
    try:
        report=rectify(imread(a.left),imread(a.right),row,a.output)
    except (ValueError,KeyError,TypeError,cv2.error) as e:
        print(json.dumps({"verified":False,"detail":str(e)}));return
    print(json.dumps({"verified":True,**report},allow_nan=False))


if __name__=="__main__":
    main()
