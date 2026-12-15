"""Measured-depth branch for committed Quest stereo HEVC clips.
Only the file the user explicitly selects is decoded. No audio is read. Native
depth is separately posed: never resize an OpenXR depth map onto RGB pixels.
"""
from __future__ import annotations
import hashlib,json,math,os,subprocess,shutil
from pathlib import Path
import cv2,numpy as np
from rigfusion import Eye,prod,scan,require,plain,treepath,choose,F,log,pct
from recover_long import pose,number
DETECT='roomvision.raw-stereo-clip.v1'
MAX_PAIRS=1050
def fields(row,keys):
    require(all(number(row.get(k)) for k in keys),'invalid numeric observation')
def checked(root,rel,maxsize,evidence):
    p=root/rel
    require(0<plain(p).st_size<=maxsize,'unsupported file size: '+rel)
    evidence[rel]=prod.digest(p)
    return p
def matrix(row,fov,eye,world_to_local=None):
    m=row['tracking_from_depth_camera']
    require(isinstance(m,list) and len(m)==16 and all(number(x) for x in m),'invalid depth pose')
    require(isinstance(fov,list) and len(fov)==4 and all(number(x) and .001<x<=12 for x in fov),'invalid depth FOV')
    m=np.asarray(m,dtype='f8').reshape(4,4)
    # NativeDepthCapture serializes Matrix4x4.TRS(position,rotation,(1,1,-1))
    # in row-major order. The point convention is (x,+y,-z,1).
    require(np.allclose(m[3],[0,0,0,1],atol=1e-5) and
        np.allclose(m[:3,:3].T@m[:3,:3],np.eye(3),atol=.001) and np.linalg.det(m[:3,:3])<-.999,'invalid depth basis')
    if world_to_local is not None:m=world_to_local@m
    orient=m[:3,:3]@np.diag([1.,1.,-1.])
    theta=math.degrees(math.acos(float(np.clip((np.trace(orient.T@eye.R@F)-1)*.5,-1,1))))
    require(np.linalg.norm(m[:3,3]-eye.C)<=.221 and theta<=24.05,'excess RGB-depth pose disagreement')
    return m
def read_depth(root,eyes,rows,md,evidence,order=None,world_to_local=None):
    depth={};seen=0
    for j,key in enumerate(['left','right']):
        folder='environment_depth'+('_right' if j else '')
        f=root/(folder+'.jsonl')
        count=md.get('native_'+key,0)
        require(type(count)is int and 0<=count<=len(eyes),'invalid depth count')
        if not f.exists():
            require(not count,'missing depth record file');continue
        treepath(root/folder)
        checked(root,f.name,8<<20,evidence)
        last=-1;stamp=0;read=0
        for r in scan.lines(f,8<<20,len(eyes)):
            i=r.get('stereo_pair_id')
            require(type(i)is int and last<i<len(eyes),'invalid or duplicate depth pair ID')
            last=i
            require((r.get('schema'),r.get('coordinate_space'),r.get('time_basis'),r.get('encoding'),r.get('eye'))==
                ('dot.environment_depth.v1','unity_tracking_meters','monotonic_arrival','float32_le_z_m',key),
                'unsupported depth convention')
            rel=f'{folder}/{i:06d}.f32'
            require(r.get('path')==rel and r.get('frame')==rows[2*i+j]['image'],'unexpected depth path or frame')
            target=i if order is None else order[i]
            eye=eyes[target][j]
            unstamped=(r.get("timestamp_source")=="not_provided" and r.get("source")=="XR_META_environment_depth" and
                       r.get("timestamp_ns")==0 and r.get("exposure_synchronized") is False)
            require(type(r.get('timestamp_ns'))is int and (unstamped or stamp<r['timestamp_ns']<2**63) and
                    r.get('rgb_timestamp_us')==eye.stamp,'invalid native-depth timestamp or RGB association')
            stamp=max(stamp,r['timestamp_ns'])
            fields(r,['near_clip_m','far_clip_m','association_delta_ms','rgb_observed_monotonic_s','depth_observed_monotonic_s'])
            a,b=r['rgb_observed_monotonic_s'],r['depth_observed_monotonic_s']
            require(abs(a-rows[2*i+j]['rgb_observed_monotonic_s'])<.001 and
                0<=r['association_delta_ms']<=30 and abs(abs(a-b)*1000-r['association_delta_ms'])<.1,
                'unverified RGB-depth timing or skew >30 ms')
            w,h=r.get('width'),r.get('height')
            require(type(w)is int and type(h)is int and 16<=w<=1024 and 16<=h<=1024,'invalid depth image size')
            # Quest encodes an infinite far plane as zero, not as a physical zero range.
            require(0<r['near_clip_m']<8 and (r['far_clip_m']==0 or
                r['near_clip_m']<r['far_clip_m'] and r['far_clip_m']>=.35),'invalid near/far planes')
            require(checked(root,rel,4*w*h,evidence).stat().st_size==4*w*h,'truncated depth pixels')
            m=matrix(r,r['fov_tan'],eye,world_to_local)
            if "sha256" in r or order is not None:
                require(r.get("sha256")==evidence[rel],"native depth payload checksum mismatch")
                D=np.fromfile(root/rel,dtype='<f4',count=w*h)
                require(D.size==w*h and np.isfinite(D).all() and np.all((D==0)|((D>.25)&(D<=8))) and
                        np.count_nonzero(D)==r.get("valid_pixels") and np.count_nonzero(D)*25>=w*h,
                        "depth validity or pixel count mismatch")
            depth[(target,j)]=(r,m);read+=1;seen+=1
        require(read==count,'depth receipt count mismatch')
    require(seen>0,'no native RGB-D observations: choose a stereo scan or a calibrated v2 panorama')
    return depth

def load(root,out,limit):
    root=treepath(root);evidence={}
    receipt=checked(root,'manifest.json',65536,evidence)
    md=scan.obj(receipt,65536);n=md.get('pairs')
    require(md.get('schema')==DETECT and md.get('state')=='complete' and md.get('image_encoding')=='hevc_sbs_mp4' and
        md.get('sync')=='sensor_timestamp_plus_monotonic_arrival' and md.get('fixture_still') is not True and
        type(n)is int and 8<=n<=MAX_PAIRS and md.get('encoded_pairs')==n,'unsupported or incomplete Quest HEVC clip')
    rows=list(scan.lines(checked(root,'trajectory.jsonl',8<<20,evidence),8<<20,2*n))
    pairs=list(scan.lines(checked(root,'pairs.jsonl',8<<20,evidence),8<<20,n))
    require(len(rows)==2*n and len(pairs)==n,'incomplete RGB index')
    eyes=[];clock=[0,0]
    for i,pair in enumerate(pairs):
        e=[]
        for j,name in enumerate(['left','right']):
            row=rows[2*i+j]
            require(row==pair['lr'[j]] and row.get('image')=='stereo.mp4' and row.get('stereo_pair_id')==i and
                row.get('camera_eye')==name,'trajectory and pair journal disagree')
            stamp=row['camera_timestamp_us']
            require(type(stamp)is int and clock[j]<stamp<2**63,'stale RGB time');clock[j]=stamp
            fields(row,['rgb_observed_monotonic_s'])
            pose(row.get('position_unity'),row.get('rotation_unity'))
            w,h=row['width'],row['height']
            require(all(type(q)is int and 160<=q<=2048 for q in (w,h)),'invalid clip resolution')
            require(all(scan.xy(row.get(k)) for k in ['sensor_resolution','sensor_focal_length','sensor_principal_point']) and
                min(row['sensor_resolution'].values())>0 and not any(row.get(t) for t in
                ['distortion_coefficients','distortion','lens_distortion']),'unsupported raw intrinsics')
            fx,fy,cx,cy=prod.k_eye(dict(width=w,height=h,calibration_json=json.dumps(row)),principal_from_top=True)
            require(.15*w<fx<5*w and .15*h<fy<5*h,'implausible focal length')
            K=np.array([[fx,0,cx],[0,fy,cy],[0,0,1.]],float)
            e.append(Eye(None,None,w,h,K,prod.rot(row['rotation_unity'])@F,prod.v(row['position_unity']),stamp))
        require(abs(clock[0]-clock[1])==pair['skew_us'] and pair['skew_us']<=9000,'wrong RGB skew')
        eyes.append(e)
    require(len({(e.w,e.h) for pair in eyes for e in pair})==1,'RGB dimensions changed')
    depth=read_depth(root,eyes,rows,md,evidence)
    ids=choose(eyes,limit)
    # Allocate one quarter of the budget to stations carrying a native depth map
    # when spatial max-min selection would otherwise omit sparse RGB-D observations.
    candidates=sorted({i for i,j in depth})
    guaranteed={candidates[i] for i in np.linspace(0,len(candidates)-1,min(len(candidates),limit//4)).astype(int)}
    for k in sorted(guaranteed-set(ids)):
        replace=[a for a in ids if a not in guaranteed and a!=0]
        if not replace:break
        ids.remove(min(replace,key=lambda a:abs(a-k)));ids.append(k)
    ids.sort()
    clip=checked(root,'stereo.mp4',4<<30,evidence)
    ffprobe=Path(os.environ.get('RESCENE_FFPROBE',__import__('shutil').which('ffprobe') or 'ffprobe'))
    require(ffprobe.is_absolute() and ffprobe.is_file(),'local FFprobe is required for native clips')
    # Inspect video PTS, not nominal FPS or unrelated wall-clock domains.
    cmd=[str(ffprobe),'-v','error','-protocol_whitelist','file','-select_streams','v:0','-show_entries',
        'stream=codec_name,width,height:packet=pts_time','-of','json',str(clip)]
    res=subprocess.run(cmd,stdin=subprocess.DEVNULL,capture_output=True,timeout=120,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    require(res.returncode==0 and len(res.stdout)<256000,'unverified video stream')
    probe=json.loads(res.stdout);stream,=probe['streams']
    require(stream['codec_name']=='hevc' and (stream['width'],stream['height'])==(2*w,h),'expected native HEVC SBS video')
    pts=np.array(sorted(float(p['pts_time']) for p in probe['packets']))
    rgb=np.array([p[0].stamp for p in eyes],dtype=np.int64)
    require(len(pts)==n and np.isfinite(pts).all() and np.all(np.diff(pts)>0),'video frame count or PTS mismatch')
    err=abs((pts-pts[0])*1000-(rgb-rgb[0])*.001)
    require(err.max()<=4,'video presentation times do not match the recorded RGB clock')
    workspace=out/'decoded-rgb';workspace.mkdir()
    require(shutil.disk_usage(out).free>len(ids)*w*h*6+(2<<30),'insufficient space for lossless colour frames')
    video=cv2.VideoCapture(str(clip),cv2.CAP_FFMPEG)
    try:
        require(video.isOpened(),'no local HEVC decoder')
        selected=set(ids)
        for i in range(n):
            ok,frame=video.read()
            require(ok and frame.shape==(h,2*w,3),'corrupt or rotated HEVC frame')
            if i not in selected:continue
            for j in (0,1):
                e=eyes[i][j];e.path=workspace/f'{i:06d}_{"LR"[j]}.png'
                valid,data=cv2.imencode('.png',frame[:,j*w:(j+1)*w],[cv2.IMWRITE_PNG_COMPRESSION,1])
                require(valid,'lossless RGB staging failed')
                with e.path.open('xb') as f:f.write(data)
                e.sha=prod.digest(e.path)
        require(not video.read()[0],'undeclared video frame')
    finally:video.release()
    summary=dict(originalPairs=n,originalIndices=ids,receiptMaps=len(depth),selectedMaps=sum(i in selected for i,j in depth),
               ptsVsRgbMs=pct(err,[50,95,100]),timeBasis='monotonic arrival; exposure synchronization not claimed',
               encoding='OpenXR float32 axial Z metres, independently posed tangent frusta, top row +Y')
    return [eyes[k] for k in ids],depth,evidence,summary

def fuse(rig,records):
    # Transform physical pixels through the recorded depth pose, then reproject
    # into the correct *rectified* RGB frustum. Pose corrections apply after
    # this step to both modalities together.
    stats=rig.report['nativeDepth'];count=changed=rejected=0;before=[];deltas=[]
    for i,original in enumerate(stats['originalIndices']):
        for j in (0,1):
            if (original,j) not in records:continue
            r,M=records[(original,j)]
            data=(rig.root/r['path']).read_bytes()
            require(hashlib.sha256(data).hexdigest()==rig.report['metadataSha256'][r['path']],'depth changed during fusion')
            w,h=r['width'],r['height'];D=np.frombuffer(data,'<f4').reshape(h,w)
            require(np.isfinite(D).all() and np.all((D==0)|((D>.25)&(D<=8))),'invalid depth values')
            # Avoid occlusion edges and zero/near/far clipping.
            clean=(D>max(.32,r['near_clip_m']))&(D<min(7.9,r['far_clip_m'] or 7.9))&(
                cv2.dilate(D,None)-cv2.erode(D,None)<.035+.025*D)
            y,x=np.where(clean);z=D[y,x];a,b,u,d=r['fov_tan']
            local=np.stack([(x+.5)*(a+b)/w-a,u-(y+.5)*(u+d)/h,-np.ones(len(x))],1)*z[:,None]
            X=local@M[:3,:3].T+M[:3,3]
            U,P,_=rig.rect[i]
            camera=(X-rig.rawC[i,j])@rig.rawR[i,j]@U[j].T
            p=camera@P.T
            pix=np.rint(.5*p[:,:2]/np.maximum(.001,p[:,2:])).astype(int)
            k=rig.depths[i,j];vh,vw=k.shape
            ok=(p[:,2]>.23)&(pix[:,0]>=0)&(pix[:,0]<vw)&(pix[:,1]>=0)&(pix[:,1]<vh)
            layer=np.full_like(k,np.inf,dtype='f')
            np.minimum.at(layer,(pix[ok,1],pix[ok,0]),p[ok,2])
            both=np.isfinite(layer)&(k>0)
            agree=both&(np.abs(k-layer)<.032+.042*layer)
            overlap=int(both.sum());good=int(agree.sum())
            count+=overlap;rejected+=overlap-good
            if good<50 or good<.55*overlap:continue
            diff=layer[agree]-k[agree].astype('f')
            weight=.34*np.exp(-.5*(r['association_delta_ms']/15)**2)
            # Depth samples are a bounded prior, never a replacement for an
            # occluded RGB pixel or the sole evidence of surface colour.
            step=np.clip(weight*diff,-.025,.025)
            k[agree]=(k[agree].astype('f')+step).astype('f2')
            before.extend(abs(diff[::24]).tolist());deltas.extend(abs(step[::24]).tolist());changed+=good
    stats.update(comparedPixels=count,corroboratedPixels=changed,rejectedOrOccluded=rejected,
                 zDisagreementM=pct(before),absoluteAdjustmentM=pct(deltas),unknownRGBFilled=0,
                 policy='skip frame with <55% z agreement; 3x3 edge rejection, z-buffer, motion-weighted max 25mm adjustment')
    log(stats)
    return rig
