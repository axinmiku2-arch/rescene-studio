"""Offline native stereoscopic capture-v2 processor. Never uploads or modifies input."""
import hashlib, importlib.util, json, math
from collections import OrderedDict
from pathlib import Path
import cv2
import numpy as np
from PIL import Image

SCHEMA = "rescene.stereo-panorama-sources.v2"
S = ("left","right")
QUEST_JPEG_POSE = ("Unity world head observation; per-eye SDK camera pose "
                   "retained, not asserted exposure synchronized")
QUEST_JPEG_EYE = ("Meta PassthroughCameraAccess.GetCameraPose observed with acquired "
                  "texture; not asserted exposure synchronized")
def quest_jpeg_principal_from_top(m):
    # PanoramaQuestV2 writes this exact provenance for its native JPEG path.
    # The SDK viewport convention and the saved JPEG convention are different.
    if (m.get("schema"),m.get("device"),m.get("clock_convention"),m.get("pose_convention")) != (
        SCHEMA,"Quest","quest_camera_unix_us",QUEST_JPEG_POSE):
        return False
    if any(s[side].get("pose_source")!=QUEST_JPEG_EYE for s in m["samples"] for side in S):
        raise ValueError("Inconsistent native Quest JPEG camera provenance")
    return True
def verify_capture(root):
    # Use exactly the same strict validator as Studio's manual transfer.
    p=Path(__file__).resolve().parents[1]/"exchange"/"panorama_v2.py"
    spec=importlib.util.spec_from_file_location("rescene_exchange_panorama_v2",p)
    mod=importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod.verify(root)
def v(d,keys="xyz"): return np.array([d[k] for k in keys],dtype=np.float64)
def rot(q):
    x,y,z,w=v(q,"xyzw"); x,y,z,w=np.array([x,y,z,w])/np.linalg.norm([x,y,z,w])
    return np.array([[1-2*(y*y+z*z),2*(x*y-z*w),2*(x*z+y*w)],
                     [2*(x*y+z*w),1-2*(x*x+z*z),2*(y*z-x*w)],
                     [2*(x*z-y*w),2*(y*z+x*w),1-2*(x*x+y*y)]],np.float32)
def angle(x,y): return math.degrees(math.acos(float(np.clip(np.dot(x,y)/(np.linalg.norm(x)*np.linalg.norm(y)),-1,1))))
def dvec(yaw,pitch):
    t,p=np.radians([yaw,pitch]);return np.array([math.sin(t)*math.cos(p),math.sin(p),math.cos(t)*math.cos(p)],np.float32)
def qval(a,p):return round(float(np.percentile(a,p)),5) if len(a) else None
def digest(f):
    with f.open("rb") as h: return hashlib.file_digest(h,"sha256").hexdigest()
def dump(p,x): p.write_text(json.dumps(x,ensure_ascii=False,allow_nan=False,indent=2)+"\n","utf8")
def k_eye(e, *, principal_from_top=False):
    k=json.loads(e["calibration_json"]); size=v(k["sensor_resolution"],"xy"); w,h=e["width"],e["height"]
    s=max(w/size[0],h/size[1]);f=v(k["sensor_focal_length"],"xy")*s
    # Use JPEG pixel centers after scaling and center cropping both axes.
    pp=v(k["sensor_principal_point"],"xy")*s-(size*s-[w,h])/2
    cx,cy=pp[0]-.5,(pp[1] if principal_from_top else h-pp[1])-.5
    if not (0<=cx<w and 0<=cy<h):raise ValueError("cropped optical center outside JPEG")
    return np.array([*f,cx,cy],np.float32)
def geometry(m,root):
    cams=[];baseline=[];alignment=[];mid=[];aim=[];tilts=[]; seen=set()
    principal_from_top=quest_jpeg_principal_from_top(m)
    basis=rot(m['zero_yaw'])
    for s in sorted(m['samples'],key=lambda row:row['cell']):
        rs=[];ps=[];eyes=[]
        for side in S:
            e=s[side]; f=root/e['file']
            if e["sha256"] in seen:raise ValueError("repeated camera image in different slots")
            seen.add(e["sha256"])
            if not (64<=e["width"]<=8192 and 64<=e["height"]<=8192):raise ValueError("unsupported stereo image dimensions")
            with Image.open(f) as im:
                if im.getexif().get(274,1)!=1:raise ValueError("undocumented EXIF rotation/reflection")
            R=basis.T@rot(e["orientation"]); p=basis.T@(v(e['position'])-v(m['pivot'])); kk=k_eye(e,principal_from_top=principal_from_top)
            eyes.append((R,kk,e['width'],e['height'],f,e["sha256"]));rs.append(R);ps.append(p)
        # Gates concern headset/reported optical geometry, not assuming the eyes have identical axes.
        hr=basis.T@rot(s["anchor_observed_rotation"])
        bl=ps[1]-ps[0];baseline.append(float(np.linalg.norm(bl)));alignment.append(angle(bl,hr[:,0]))
        mid.append((ps[0]+ps[1])/2);t=m['targets'][s['cell']];aim.append(angle(hr[:,2],dvec(t['yaw'],t['pitch'])))
        tilts.append(max(angle(hr[:,2],r[:,2]) for r in rs))
        cams.append(eyes)
    pts=np.array(mid);drift=np.linalg.norm(pts-np.median(pts,axis=0),axis=1)
    return cams,dict(principalPointOrigin="jpeg-top-left" if principal_from_top else "viewport-bottom-left",
       baselineMedianM=qval(baseline,50),baselineSpanM=round(max(baseline)-min(baseline),5),
       baselineHeadingMaxDeg=qval(alignment,100),anchorAimMaxDeg=qval(aim,100),sensorVsHeadMaxDeg=qval(tilts,100),
       opticalMidpointDriftP95M=qval(drift,95), opticalMidpointDriftMaxM=qval(drift,100))
class Cache:
    """Bounded decoded-image byte LRU, BGR storage. Revalidate before use."""
    def __init__(self): self.data=OrderedDict();self.bytes=0
    def read(self,e):
        _,_,w,h,f,expected=e
        im=self.data.pop(f,None)
        if im is None:
            b=f.read_bytes()
            if hashlib.sha256(b).hexdigest()!=expected: raise ValueError("input changed during render")
            im=cv2.imdecode(np.frombuffer(b,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
            if im is None or im.shape!=(h,w,3):raise ValueError("JPEG decode or dimensions changed")
            while self.data and self.bytes+im.nbytes>160*1024*1024:
                self.bytes-=self.data.popitem(last=False)[1].nbytes
            self.bytes+=im.nbytes
        self.data[f]=im;return im
def rays(w,x0,x1,y0,y1):
    t=((np.arange(x0,x1,dtype=np.float32)+.5)/w-.5)*2*np.pi
    p=(.5-(np.arange(y0,y1,dtype=np.float32)+.5)/(w//2))*np.pi
    co=np.cos(p)[:,None]
    return np.stack((co*np.sin(t),np.broadcast_to(np.sin(p)[:,None],(y1-y0,x1-x0)),co*np.cos(t)),axis=-1)
def project(d,e):
    R,k,w,h,_,_=e
    x,y,z=np.moveaxis(d@R,-1,0);iz=1/np.maximum(z,.0001)
    u=x*iz*k[0]+k[2]; v_=k[3]-y*iz*k[1]
    margin=np.minimum(np.minimum(u,w-1-u)/w,np.minimum(v_,h-1-v_)/h)
    return u,v_,np.where((margin>.003)&(z>0),z*np.minimum(margin/.11,1),0)
def compose(cams,w):
    """Rank common owners with both optical frusta; mix only narrow owner boundaries."""
    h=w//2;ims=[np.zeros((h,w,3),np.uint8) for _ in S]; cover=np.zeros((h,w),np.uint8);owner=np.full((h,w),65535,np.uint16)
    cache=Cache();delta=[]; per_cam={}; sky=[]
    forward=np.array([c[0][0][:,2] for c in cams]); cones=[]
    for l,r in cams:
        _,(fx,fy,cx,cy),sw,sh,_,_=l
        cones.append(math.atan(math.hypot(max(cx,sw-cx)/fx,max(cy,sh-cy)/fy)))
    for y in range(0,h,128):
      for x in range(0,w,192):
        d=rays(w,x,min(w,x+192),y,min(h,y+128));hh,ww=d.shape[:2]
        ctr=d[hh//2,ww//2]; radius=math.acos(float(np.clip((d@ctr).min(),-1,1)))
        subset=np.flatnonzero(forward@ctr>=np.cos(np.minimum(np.pi,np.array(cones)+radius+.01)))
        ranks=np.zeros((2,hh,ww),np.float32);ids=np.full((2,hh,ww),-1,np.int16)
        for i in subset:
            score=np.minimum(project(d,cams[i][0])[2],project(d,cams[i][1])[2]); first=score>ranks[0];second=(~first)&(score>ranks[1])
            ranks[1]=np.where(first,ranks[0],np.where(second,score,ranks[1]));ids[1]=np.where(first,ids[0],np.where(second,i,ids[1]))
            ranks[0]=np.where(first,score,ranks[0]);ids[0]=np.where(first,i,ids[0])
        ok=ids[0]>=0;ok2=ids[1]>=0; denom=.035
        alpha=.5*np.clip(1-(ranks[0]-ranks[1])/denom,0,1)*ok2
        sl=(slice(y,y+hh),slice(x,x+ww));cover[sl]=np.uint8(ok)*128+np.uint8(ok2)*127
        owner[sl]=np.where(ok,ids[0],65535)
        for j in range(2):
            rgb=np.zeros((2,hh,ww,3),np.uint8)
            for i in np.unique(ids):
                if i<0:continue
                sel=(ids[0]==i)|(ids[1]==i)
                ys,xs=np.where(sel); sy=slice(ys.min(),ys.max()+1);sx=slice(xs.min(),xs.max()+1)
                e=cams[i][j];uu,vv,_=project(d[sy,sx],e)
                a=cv2.remap(cache.read(e),uu,vv,cv2.INTER_LINEAR,borderMode=cv2.BORDER_REPLICATE)
                for rank in (0,1):
                    z=ids[rank,sy,sx]==i;rgb[rank,sy,sx][z]=a[z]
            scale=alpha[:,:,None]
            ims[j][sl]=np.clip(rgb[0]*(1-scale)+rgb[1]*scale+.5,0,255).astype(np.uint8)
            # Compare adjacent observed projections, not invented pixels. Include the actual seam neighborhood.
            gap=(ok2 & ((ranks[0]-ranks[1])<.06))[::6,::6]
            de=np.max(np.abs(rgb[0,::6,::6].astype(np.int16)-rgb[1,::6,::6]),axis=2)
            if np.any(gap):
                delta.extend(de[gap].tolist()); who=ids[0,::6,::6]
                for k in np.unique(who[gap]): per_cam.setdefault(int(k),[]).extend(de[gap&(who==k)].tolist())
    q=dict(coveredFraction=round(float((cover>0).mean()),7),observationOverlapFraction=round(float((cover==255).mean()),7),
           polarCoverageMin=round(float(min((cover[:max(1,h//12)]>0).mean(),(cover[-max(1,h//12):]>0).mean())),7),
           seamSamples=len(delta),seamChannelDiffP50=qval(delta,50),seamChannelDiffP90=qval(delta,90),
           worstSlotSeamMedian=max([qval(v,50) for v in per_cam.values() if len(v)>15] or [255]))
    return ims,cover,owner,q
def stereo_metrics(left,right):
    """Bidirectional LK using eight rectilinear yaw pairs at 3 latitudes plus polar views.
    P95 vertical parallax measured in normalized camera pixels, not misleading polar ERP pixels."""
    W=320;f=190.;yy,xx=np.mgrid[:W,:W].astype(np.float32);local=np.stack(((xx-(W-1)/2)/f,-(yy-(W-1)/2)/f,np.ones_like(xx)),axis=-1)
    diffs=[];dxs=[];confidence=[];sectors=[];eye_color=[]; H,EW=left.shape[:2]
    for pitch,yaws in ((0,range(0,360,45)),(52,range(0,360,90)),(-52,range(0,360,90)),(80,[0,180]),(-80,[0,180])):
      for yaw in yaws:
        axis=dvec(yaw,pitch);rightaxis=dvec(yaw+90,0);up=np.cross(axis,rightaxis);v=local@np.stack((rightaxis,up,axis));v/=np.linalg.norm(v,axis=2)[:,:,None]
        u=((np.arctan2(v[:,:,0],v[:,:,2])/(2*np.pi)+.5)*EW-.5).astype(np.float32)
        z=np.clip((.5-np.arcsin(np.clip(v[:,:,1],-1,1))/np.pi)*H-.5,0,H-1).astype(np.float32)
        colors=[cv2.remap(eye,u,z,cv2.INTER_LINEAR,borderMode=cv2.BORDER_WRAP) for eye in (left,right)]
        a,b=[cv2.cvtColor(im,cv2.COLOR_BGR2GRAY) for im in colors]
        # Only use the middle area where tangent-camera vertical coincides closely with viewing vertical.
        mask=np.zeros_like(a);mask[70:-70,70:-70]=255
        pts=cv2.goodFeaturesToTrack(a,180,.013,6,mask=mask)
        dy=np.array([]);dx=np.array([]); fraction=0
        if pts is not None and len(pts)>=8:
            B,T,E=cv2.calcOpticalFlowPyrLK(a,b,pts,None,winSize=(17,17),maxLevel=3)
            A,U,E2=cv2.calcOpticalFlowPyrLK(b,a,B,None,winSize=(17,17),maxLevel=3)
            keep=(T.ravel()>0)&(U.ravel()>0)&(np.linalg.norm(A-pts,axis=2).ravel()<.65)&(E.ravel()<35)
            D=(B-pts).reshape(-1,2)[keep]; fraction=float(keep.mean()); dx=D[:,0];dy=np.abs(D[:,1])
            if len(D):
                ax,ay=np.rint(pts.reshape(-1,2)[keep]).astype(int).T; bx,by=np.clip(np.rint(B.reshape(-1,2)[keep]),0,W-1).astype(int).T
                lc,rc=[cv2.GaussianBlur(im,(5,5),1.2) for im in colors]
                eye_color.extend(np.max(np.abs(lc[ay,ax].astype(np.int16)-rc[by,bx]),axis=1).tolist())
        sectors.append(dict(yaw=yaw,pitch=pitch,matches=len(dy),trackedFraction=round(fraction,4),verticalP95Px=qval(dy,95)))
        if len(dy)>=8:
            confidence.append(fraction);diffs.extend(dy.tolist());dxs.extend(dx.tolist())
    return dict(views=sectors,usableViews=len(confidence),trackedFractionMedian=qval(confidence,50),goodTracks=len(diffs),
                verticalP95Px=qval(diffs,95),horizontalAbsP90Px=qval(np.abs(dxs),90),
                medianSignedHorizontalPx=qval(dxs,50),matchedColorDiffP50=qval(eye_color,50),matchedColorDiffP95=qval(eye_color,95),qaFocalPx=f,qaViewSizePx=W)
def save_rgb(path,bgr,quality): Image.fromarray(cv2.cvtColor(bgr,cv2.COLOR_BGR2RGB)).save(path,quality=quality,subsampling=0)
def review(out,manifest_sha,metrics,fields,issues):
    from html import escape
    # No remote resources, no executable input or unconstrained source paths.
    body=''.join('<figure><figcaption>'+escape(k)+'</figcaption><img style="max-width:94vw" src="'+escape(v,quote=True)+'"></figure>' for k,v in fields.items() if k in ('left','right','coverage','seams','comparison','depthSupport'))
    html='<!doctype html><meta charset="utf-8"><title>ReScene · Stereo QC</title><h1>双目全景检查</h1><p>左、右来自独立相机。覆盖图：白=至少两组共同覆盖，灰=仅一组，黑=无观测；红线标出拼缝。深度支持图从深到浅：未观测、局部假设、平面假设、短距插值、多站双目；并非都由深度传感器实测。</p><p>'+escape('; '.join(issues) or '工程门槛已通过；仍需戴头显检查近景、两极、运动物体和舒适度。')+'</p>'+body+'<a href="stereo-qc.json">完整数值报告</a>'
    (out/'review.html').write_text(html,'utf8');fields.update(report="stereo-qc.json",reviewHtml="review.html")
    dump(out/'stereo-qc.json',dict(sourceManifestSha256=manifest_sha,metrics=metrics,blockingIssues=issues))
def process(root,out,width):
    cv2.setNumThreads(1);cv2.ocl.setUseOpenCL(False)
    if width not in (2048,4096):raise ValueError("Stereo per-eye width must be 2048 or 4096")
    verify_capture(root);p=root/'capture.json';start_sha=digest(p);m=json.loads(p.read_text('utf-8-sig'))
    base=dict(engine="rescene-stereo-pose-fusion-v1",inputType=SCHEMA,sourceDevice=m["device"],requestedPerEyeWidth=width,
              sourceManifestSha256=start_sha,requiresHeadsetReview=True,autoPush=False,sourceModified=False,stereoReview={})
    fields=base['stereoReview'];issues=[];q={}
    if m['device']!='Quest':
        issues.append("PICO SDK optical extrinsics are not a calibrated SDK optical-to-Unity world transform; export blocked. No eye images rendered.")
        review(out,start_sha,q,fields,issues);base.update(status="preview-only",reviewReason=issues[0],metricsReport="stereo-qc.json")
        return base
    cams,g=geometry(m,root);q['geometry']=g
    translated=bool(quest_jpeg_principal_from_top(m) and
        (g['opticalMidpointDriftP95M']>.055 or g['opticalMidpointDriftMaxM']>.11))
    # A large translation is NEVER routed through the rotation-only algorithm.
    # Outside the bounded common sphere we still require a new capture.
    if translated:
        base['engine']='rescene-depth-ods-v2'
        if g['opticalMidpointDriftP95M']>.70 or g['opticalMidpointDriftMaxM']>1.:
            issues.append('camera path exceeds the depth-aware panorama envelope')
    eff=float(np.median([min(e[1][0],e[1][1])*2*np.pi for pair in cams for e in pair]))
    q['sampling']=dict(requestedPerEyeWidth=width,sourceCentralEquivalentERPWidth=int(round(eff)),upscalingLikely=eff<width,scope='central angular sampling estimate, not measured optical resolution')
    for check,ok in [
      ("implausible or unstable stereo baseline",.025<=g['baselineMedianM']<=.16 and g['baselineSpanM']<=.018),
      ("optical center order or rig angle inconsistent",g['baselineHeadingMaxDeg']<=35 and g['sensorVsHeadMaxDeg']<=50),
      ("recorded plan does not match observed head orientation",g['anchorAimMaxDeg']<=19),
      ("excess camera translation for rotation-based stitch",translated or g['opticalMidpointDriftP95M']<=.14 and g['opticalMidpointDriftMaxM']<=.23)]:
        if not ok:issues.append(check)
    if issues:
        review(out,start_sha,q,fields,issues);return dict(base,status="preview-only",reviewReason="; ".join(issues),metricsReport="stereo-qc.json")
    if translated:
        import sys
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"fusion"))
        try:
            from pano_fusion import Rig,compose as depth_compose
            rig=Rig(root,edge=640).calibrate().depths_lr().balance()
            # Vote and sample on the same native grid. Even 2K delivery is
            # anti-aliased from a 4K ray grid to reduce periodic texture aliasing.
            ims,coverage,owner,cm,classes=depth_compose(rig,4096)
            if width==2048:
                ims=[cv2.resize(a,(2048,1024),interpolation=cv2.INTER_AREA) for a in ims]
                # Never promote an unknown subray as observed.
                coverage=coverage.reshape(1024,2,2048,2).min(axis=(1,3))
                classes=classes.reshape(1024,2,2048,2).min(axis=(1,3))
                owner=owner[::2,::2].copy()
                for a in ims:a[coverage==0]=0
                cm=dict(cm,coveredFraction=round(float((coverage>0).mean()),7),
                        observationOverlapFraction=round(float((coverage==255).mean()),7),
                        polarCoverageMin=round(float(min((coverage[:85]>0).mean(),(coverage[-85:]>0).mean())),7))
            rig.check_sources()
            rig.report['outputSampling']={'perEyeWidth':width,'subraysPerPixel':4 if width==2048 else 1,
                'depthClassFile':'depth-support.png','seamScope':'native source pair disagreements at 4096 before filtering'}
            Image.fromarray(classes*63).save(out/'depth-support.png',compress_level=1)
            fields['depthSupport']='depth-support.png'
            q['fusion']=rig.report
        except (ImportError,RuntimeError,ValueError,MemoryError) as exc:
            issues.append('No reliable metric reconstruction ('+type(exc).__name__+'); rotation-only fallback prohibited.')
            review(out,start_sha,q,fields,issues)
            return dict(base,status="preview-only",reviewReason=issues[-1],metricsReport="stereo-qc.json")
    else:
        ims,coverage,owner,cm=compose(cams,width)
    q['overlap']=cm
    sm=stereo_metrics(*ims);q['disparity']=sm
    for check,ok in [
      ('left-right color/exposure mismatch',sm['matchedColorDiffP50'] is not None and sm['matchedColorDiffP50']<=14 and sm['matchedColorDiffP95']<=35),
      ('significant reversed stereo parallax',sm['medianSignedHorizontalPx'] is not None and sm['medianSignedHorizontalPx']<=.6),
      ('missing common-eye coverage or insufficient seam overlap',cm['coveredFraction']>=.999 and cm['polarCoverageMin']>=.997 and cm['observationOverlapFraction']>=.96),
      ('neighboring imagery/color mismatch or insufficient overlap measurements',cm['seamSamples']>900 and cm['seamChannelDiffP90'] is not None and cm['seamChannelDiffP90']<=55 and cm['worstSlotSeamMedian']<=30),
      ('too few reliable left/right point correspondences',sm['usableViews']>=16 and sm['goodTracks']>=300 and sm['trackedFractionMedian'] is not None and sm['trackedFractionMedian']>=.60),
      ('excess vertical disparity',sm['verticalP95Px'] is not None and sm['verticalP95Px']<=2.2 and all(s['verticalP95Px']<=4 for s in sm['views'] if s['matches']>=15)),
      ('unmeasurable parallax or excessive displacement',sm['horizontalAbsP90Px'] is not None and .10<=sm['horizontalAbsP90Px']<=18)]:
        if not ok:issues.append(check)
    if digest(p)!=start_sha:raise ValueError("capture changed during render")
    fields.update(left="left-review.jpg",right="right-review.jpg",coverage="coverage.png",seams="seams.jpg",comparison="comparison.jpg")
    # Full resolution independent-eye JPEGs are diagnostics (not an export) until all gates pass.
    for side,img in zip(S,ims):save_rgb(out/fields[side],img,96)
    rw=1024; rh=rw//2
    small=[cv2.resize(i,(rw,rh),interpolation=cv2.INTER_AREA) for i in ims]
    Image.fromarray(coverage).save(out/fields["coverage"],optimize=False,compress_level=1)
    border=(owner!=np.roll(owner,1,axis=1)) | (owner!=np.vstack([owner[:1],owner[:-1]]))
    overlay=small[0].copy(); edge=cv2.resize(border.astype(np.float32),(rw,rh),interpolation=cv2.INTER_AREA)>.025
    overlay[edge]=(40,45,255);save_rgb(out/fields["seams"],overlay,91)
    compare=np.vstack((small[0],small[1]));save_rgb(out/fields["comparison"],compare,90)
    base.update(status="preview-only",pixelSize=[width,width//2],coverageDegrees=360,projection="equirectangular",rawFrameCount=2*len(cams),
                metricsReport="stereo-qc.json",preview=fields['left'],coverageMask=fields['coverage'],reviewReason='; '.join(issues))
    review(out,start_sha,q,fields,issues)
    if not issues:
        # Lossless stack of the uncompressed rendering, no pseudo-stereo from a single eye.
        prod=out/'stereo-delivery';prod.mkdir(exist_ok=False);f=prod/'top-bottom.png'
        rgb=Image.new('RGB',(width,width))
        for j,eye in enumerate(ims): rgb.paste(Image.fromarray(cv2.cvtColor(eye,cv2.COLOR_BGR2RGB)),(0,j*width//2))
        rgb.save(f,compress_level=2)
        sha=digest(f);items={k:dict(path=fields[k],sha256=digest(out/fields[k])) for k in ('left','right','coverage','seams','comparison','report','reviewHtml')}
        data=dict(schema="rescene.studio.stereo-erp.v1",projection="equirectangular",coverageDegrees=360,
                  stereoLayout="top-bottom",topEye="left",bottomEye="right",perEyeSize=[width,width//2],
                  image="top-bottom.png",sha256=sha,sourceManifestSha256=start_sha,
                  sourceDevice=m["device"],observedStereo=True,manualHeadsetReviewRequired=True,autoPush=False,
                  notCompatibleWithLegacyMonoGallery=True,reviewFilesRelativeToJob=items)
        dump(prod/'manifest.json',data)
        base.update(status="export-ready",stereoProduct="stereo-delivery/top-bottom.png",stereoManifest="stereo-delivery/manifest.json",
                    stereoLayout="top-bottom",stereoProductSha256=sha,reviewReason="Passed measured stereo gates; headset comfort not tested")
    return base
