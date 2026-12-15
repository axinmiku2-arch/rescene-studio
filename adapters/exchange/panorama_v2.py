"""Validate local RS pano-v2 directory for manual transfer; v1 is not reclassified.
Standalone, stdlib + Pillow; not an automatic uploader."""
from pathlib import Path
import hashlib,json,math,sys,stat,os,re
from PIL import Image
class Invalid(ValueError):pass
def require(x,msg):
    if not x:raise Invalid(msg)
def plain(path):
    a=path.lstat();require(not path.is_symlink() and not (getattr(a,'st_file_attributes',0)&0x400),'linked package member')
def num(x):return type(x) in (int,float) and math.isfinite(x)
def vec(v,keys):return isinstance(v,dict) and all(num(v.get(k)) for k in keys)
def nodup(pairs):
    d={}
    for k,v in pairs:
        require(k not in d,'duplicate metadata key');d[k]=v
    return d
def parse(s):return json.loads(s,object_pairs_hook=nodup,parse_constant=lambda n:require(False,'nonfinite number'))
def unit(q):return vec(q,'xyzw') and abs(sum(q[k]**2 for k in 'xyzw')-1)<.01
def calib(device,e):
    k=parse(e['calibration_json']); require(isinstance(k,dict),'no calibration')
    if device=='PICO':
        require(e.get('extrinsics_valid') is True and k.get('extrinsics_valid') is True and k.get('intrinsics_valid') is True and e.get('world_pose_valid') is False,'PICO SDK optical extrinsics unavailable')
        focal,size,center=(k[x] for x in ('focal_px','reported_resolution','principal_px'))
        require(vec(k.get('camera_position_sdk'),'xyz') and unit(k.get('camera_rotation_sdk')),'PICO optical pose')
        origin=k['camera_position_sdk']
    else:
        require(e.get('world_pose_valid') is True and unit(e.get('orientation')) and vec(e.get('position'),'xyz'),'Quest optical pose')
        focal,size,center=(k[x] for x in ('sensor_focal_length','sensor_resolution','sensor_principal_point'))
        require(k.get('width')==e['width'] and k.get('height')==e['height'] and k.get('camera_eye')==e['channel'] and k.get('camera_timestamp_us')==e['stamp'],'Quest camera provenance')
        require(k.get('position_unity')==e['position'] and k.get('rotation_unity')==e['orientation'],'Quest camera pose mismatch')
        origin=e['position']
    require(vec(focal,'xy') and vec(size,'xy') and vec(center,'xy') and all(focal[a]>0 and 0<size[a]<=32768 and 0<=center[a]<size[a] for a in 'xy'),'invalid optics')
    return origin
def verify(root,allow_exchange_stage=False):
    root=Path(root);require(not root.name.startswith('.') or (allow_exchange_stage and root.name.startswith('.rescene-exchange-')),'draft');plain(root);file=root/'capture.json';plain(file);require(0<file.stat().st_size<30_000_000,'manifest size')
    m=parse(file.read_text('utf-8-sig'));require(m['schema']=='rescene.stereo-panorama-sources.v2' and m['complete'] is True and m['state']=='source_set_saved_not_stitched' and m['stitched'] is False and m['uploaded'] is False,'source not completed')
    require(m['kind']=='panorama_sources' and m['transfer']=='awaiting_explicit_local_studio_transfer' and m['stitch_status']=='not_stitched','source state')
    require(m['device'] in ('Quest','PICO'),'device');clock,limit=('quest_camera_unix_us',9000) if m['device']=='Quest' else ('pico_camerapack_raw_same_clock',1)
    require(m['clock_convention']==clock and m['pose_convention'],'clocks');require(vec(m['pivot'],'xyz') and vec(m['zero_yaw'],'xyzw') and abs(sum(m['zero_yaw'][k]**2 for k in 'xyzw')-1)<.01,'anchor')
    H,V,O=(m[k] for k in ['horizontal_fov_degrees','vertical_fov_degrees','requested_overlap']);require(all(map(num,(H,V,O))) and 30<=H<=170 and 30<=V<=170 and .319<=O<=.651,'calibration FoV')
    targets=m['targets'];pairs=m['samples'];N=len(targets)
    require(type(m['expected_pairs']) is int and type(m['saved_pairs']) is int and 20<=N<=1200 and N==len(pairs)==m['expected_pairs']==m['saved_pairs'] and m['missing']==[],'plan size')
    require(all(type(x['id']) is int for x in targets) and [x['id'] for x in targets]==list(range(N)),'target IDs')
    bands={}
    for t in targets:
        require(type(t['ring']) is int and num(t['pitch']) and num(t['yaw']) and -90<=t['pitch']<=90 and 0<=t['yaw']<360,'directions')
        p,ys=bands.setdefault(t['ring'],(t['pitch'],set()));require(t['pitch']==p and t['yaw'] not in ys,'ring shape');ys.add(t['yaw'])
    require(set(bands)==set(range(len(bands))),'band IDs');lats=[bands[i][0] for i in range(len(bands))]
    require(lats[0]==0 and lats[-2:]==[90,-90] and len(set(lats))==len(lats) and sum(0<x<90 for x in lats)>=3 and sum(-90<x<0 for x in lats)>=3,'missing guided bands/poles')
    require(lats[1:len(lats)//2]==sorted(lats[1:len(lats)//2]) and all(p>0 for p in lats[1:len(lats)//2]) and all(p<0 for p in lats[len(lats)//2:-2]),'unexpected acquisition order')
    expected_intervals=max(4,math.ceil(90/(V*(1-O))-1e-6))
    require(len(lats) in {2*expected_intervals+1,2*expected_intervals+3},'calibration and coverage disagree')
    density=m.get('ring_density_profile','legacy')
    require(density in ('legacy','ring-150-v1'),'unknown panorama ring density')
    for i,(p,ys) in bands.items():
        require(len(ys)==1 if abs(p)==90 else len(ys)>=4,'ring density')
        if abs(p)<90:
            expected=max(4,math.ceil(360*math.cos(math.radians(p))/min(32.0,H*(1-O))-1e-6))
            if density=='ring-150-v1':
                # H, V, O and target pitch are serialized Unity floats. Recover double rounding
                # uncertainty only right at a count boundary; do not broadly accept a looser ring.
                raw=360*math.cos(math.radians(p))/min(32.0,H*(1-O))
                candidates={max(4,math.ceil(raw+s)) for s in (-1e-5,1e-5)}
                require(len(ys) in {(3*n+1)//2 for n in candidates},'1.5x ring density mismatch')
            else:
                require(expected<=len(ys)<=expected+1,'ring too sparse')
            ys=sorted(ys);step=360/len(ys)
            require(all(abs(((ys[(k+1)%len(ys)]-ys[k])%360)-step)<.1 for k in range(len(ys))),'azimuth gap')
    require(all(type(s['cell']) is int for s in pairs) and sorted(s['cell'] for s in pairs)==list(range(N)),'duplicate / missing capture')
    last=[0,0];image_count=0
    for s in pairs:
        id=s['cell'];dirname='pair_%03d'%id;d=root/dirname;plain(d);jf=d/'pair.json';plain(jf);require(jf.stat().st_size<128000,'pair metadata size');require(parse(jf.read_text('utf-8-sig'))==s,'pair metadata mismatch')
        require(vec(s['anchor_observed_position'],'xyz') and vec(s['anchor_observed_rotation'],'xyzw') and abs(sum(s['anchor_observed_rotation'][k]**2 for k in 'xyzw')-1)<.01 and num(s['unity_observed_seconds']),'observed anchor')
        for i,(side,leaf) in enumerate((('left','L.jpg'),('right','R.jpg'))):
            e=s[side];f=d/leaf;plain(f);require(e['channel']==side and e['file']==dirname+'/'+leaf and e['clock']==clock and type(e['stamp']) is int and e['stamp']>last[i],'eye identity/time/path')
            last[i]=e['stamp'];require(e['intrinsics_valid'] is True and isinstance(json.loads(e['calibration_json']),dict) and e['pose_source'],'missing optics')
            require(type(e['width']) is int and type(e['height']) is int and 0<e['width']<=16384 and 0<e['height']<=16384 and 0<f.stat().st_size==e['bytes']<=33554432,'image size')
            with f.open('rb') as h: require(hashlib.file_digest(h,'sha256').hexdigest()==e['sha256'],'eye hash')
            with Image.open(f) as im:require(im.width*im.height<=20000000 and im.format=='JPEG' and im.size==(e['width'],e['height']),'JPEG dimensions');im.load()
            image_count+=1
        l,r=s['left'],s['right'];a,b=calib(m['device'],l),calib(m['device'],r);baseline=math.sqrt(sum((a[k]-b[k])**2 for k in 'xyz'));require(.005<=baseline<=.35,'missing/implausible optical baseline');require(abs(last[0]-last[1])<=limit and l['sha256']!=r['sha256'] and (l['width'],l['height'])==(r['width'],r['height']),'invalid synchronized pair')
    return {'state':'verified_pending_manual_transfer','pairs':len(pairs),'jpeg_images':image_count,'stitched':False,'uploaded':False}
if __name__=='__main__':print(json.dumps(verify(sys.argv[1]),ensure_ascii=False))
