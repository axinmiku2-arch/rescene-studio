"""RS Studio offline, explicit folder import. No capture, pairing, network or training. Original is never changed."""
import argparse,json,os,hashlib,math,shutil,uuid
from pathlib import Path
from PIL import Image
from recover_long import require,plain,treepath,number,pose,item
def nodup(pairs):
 d={}
 for k,v in pairs:
  require(k not in d,'duplicate JSON key');d[k]=v
 return d
def decode(raw):
 return json.loads(raw,object_pairs_hook=nodup,parse_constant=lambda s:(_ for _ in ()).throw(ValueError('nonfinite number')))
def obj(p,limit):
 require(0<plain(p).st_size<=limit,'metadata exceeds bounded size');v=decode(p.read_text(encoding='utf-8-sig'));require(type(v) is dict,'invalid capture metadata');return v
def lines(p,limit,cap):
 require(0<plain(p).st_size<=limit,'manifest length')
 with p.open('r',encoding='utf-8-sig') as fi:
  for i,l in enumerate(fi):
   require(i<cap and len(l)<20000 and l.endswith('\n'),'unexpected/truncated metadata row')
   yield decode(l)
def xyz(p):return tuple(p[k] for k in 'xyz')
def xy(d):return isinstance(d,dict) and all(number(d.get(k)) and abs(d[k])<=32768 for k in 'xy')
def digest(p):
 with p.open('rb') as s: return hashlib.file_digest(s,'sha256').hexdigest()
def native_members(src,manifest):
 # Same transport allowlist as USB and Studio. No arbitrary members are copied.
 import sys
 root=str(Path(__file__).resolve().parents[2])
 if root not in sys.path:sys.path.insert(0,root)
 from adapters.exchange.exchange import quest_depth_members
 return quest_depth_members(src,manifest)
def inspect(src):
 src=treepath(src);pico=(src/'capture.json').exists();require(pico!=((src/'scan_meta.json').exists()),'expected exactly one committed native capture; recovery draft is not a finished scan')
 meta_before={};pf='PICO' if pico else 'Quest';mn='capture.json' if pico else 'scan_meta.json';cap=plain(src/mn).st_size if pico else 2<<20;require(0<plain(src/mn).st_size<=cap,'oversize metadata');meta_before[mn]=digest(src/mn);m=obj(src/mn,cap)
 profile=m.get('gaussian_profile','quick_room');require(profile in ['quick_room','long_room_090'],'unknown scan profile')
 deep=profile=='long_room_090';n=m.get('frames' if pico else 'stereo_pairs');require(type(n) is int and 8<=n,'out of profile pair range')
 w=m.get('raw_eye_width' if pico else 'rgb_width');h=m.get('raw_eye_height' if pico else 'rgb_height')
 require(all(type(v) is int and 16<=v<=4096 for v in (w,h)),'unsupported dimensions')
 if pico:
  require(m.get('schema')=='rescene.native-pico-capture.v1' and m.get('kind')=='gaussian_sources' and m.get('status')=='source_set_saved_not_reconstructed' and m.get('projection')=='translated_source_views' and m.get('stereo_layout')=='separate_original_eyes' and m.get('image_encoding')=='jpeg','not committed PICO Gaussian source')
  samples=m.get('samples');require(isinstance(samples,list) and len(samples)==n,'incomplete sample index')
 else:
  require((m.get('schema_version'),m.get('source'),m.get('scan_purpose'),m.get('stop_reason'),m.get('color_codec'),m.get('frame_count'))==(2,'quest_stereo','gaussian','user_finish','jpeg',2*n),'not committed Quest scan')
  tr=iter(lines(src/'trajectory.jsonl',3+2*n*60000,2*n))
 for key in ['trajectory.jsonl','scan_pairs.jsonl','scan_header.json','scan_guide.json','depth_surface_points.json']:
  p=src/key
  if p.exists():
   limit=(3+(2*n if key=='trajectory.jsonl' else n)*60000) if key in ('trajectory.jsonl','scan_pairs.jsonl') else 32<<20
   require(0<plain(p).st_size<=limit,'oversize metadata');meta_before[key]=digest(p)
 rec=iter(lines(src/'scan_pairs.jsonl',3+n*60000,n)) if deep else None
 if deep:
  hdr=obj(src/'scan_header.json',65536);require((hdr.get('platform'),hdr.get('profile'))==(pf,profile),'mismatched recording header')
  if pico: require((hdr.get('width'),hdr.get('height'),hdr.get('left'),hdr.get('right'))==(w,h,m.get('left_calibration'),m.get('right_calibration')),'capture header and stored calibration conflict')
 accepted=[];hashes=[];p0=None;span=total=0;lt0=rt0=0
 for i in range(n):
  record=next(rec,None) if deep else None
  if deep:require(type(record) is dict and record.get('n')==i,'missing capture checkpoint')
  names=[];times=[];points=[];sizes=[]
  for j,(eye,side) in enumerate([('left','L'),('right','R')]):
   if pico:
    s=samples[i];rel=f'{eye}_{i:03d}.jpg';require(s.get('head_pose_valid') is True and s.get(eye)==rel,'invalid measured PICO sample')
    pose(s.get('head_position'),s.get('head_rotation'));pt=xyz(s['head_position']);t=s.get(eye+'_sensor_tick')
    if deep: require(s==record.get('sample'),'journal/commit differ')
   else:
    s=next(tr,None);rel=f'images/frame_{i:06d}_{side}.jpg'
    require(isinstance(s,dict) and (s.get('image'),s.get('camera_eye'),s.get('stereo_pair_id'),s.get('width'),s.get('height'),s.get('scan_stage'))==(rel,eye,i,w,h,'walk'),'invalid measured Quest eye row')
    pose(s.get('position_unity'),s.get('rotation_unity'));pt=xyz(s['position_unity']);t=s.get('camera_timestamp_us')
    for field in ['sensor_focal_length','sensor_principal_point','sensor_resolution']:require(xy(s.get(field)),'missing/invalid optical metadata')
    require(min(s['sensor_focal_length'].values())>0 and min(s['sensor_resolution'].values())>0,'invalid optical scale')
    if deep:require(s==record.get('l' if j==0 else 'r'),'journal/committed trajectory differ')
   require(type(t) is int and (lt0 if j==0 else rt0)<t<1<<63,'stale camera clock')
   st=plain(src/rel);size=st.st_size;path,sz=item(src,rel,size);require(sz==(w,h),'decoded dimensions mismatch')
   if deep:require(size==record.get('bl' if j==0 else 'br'),'journal JPEG length mismatch')
   sizes.append(size);times.append(t);points.append(pt);names.append(rel);hashes.append(digest(path))
  lt0,rt0=times
  if not pico: require(abs(lt0-rt0)<=9000 and .015<=math.dist(*points)<=.25,'invalid binocular skew or baseline')
  point=tuple((a+b)*.5 for a,b in zip(*points));p0=point if p0 is None else p0;span=max(span,math.dist(point,p0))
  total+=sum(sizes);accepted.append(names)
 if deep:require(next(rec,None) is None,'extra journal record')
 if not pico:require(next(tr,None) is None and m.get('color_bytes')==total,'unexpected trajectory length or byte count')
 require(span>=.175,'capture has no translated baseline')
 require(len(set(hashes[::2]))==n and len(set(hashes[1::2]))==n,'duplicate picture in same eye, not a fresh scan')
 evidence=[mn]+([] if pico else ['trajectory.jsonl'])+(['scan_header.json','scan_pairs.jsonl'] if deep else [])
 for optional,cap in [('scan_guide.json',65536),('depth_surface_points.json',4<<20)]:
  if (src/optional).exists():obj(src/optional,cap);evidence.append(optional)
 native={} if pico else native_members(src,m)
 for rel,path in native.items():
  evidence.append(rel);meta_before[rel]=digest(path)
 depth_dirs={Path(rel).parts[0] for rel in native if '/' in rel}
 expected={*evidence,*(a for pair in accepted for a in pair)}
 # Refuse unexpected inputs, omitted frames and dangling symlinks. Never ingest unrelated/private files.
 found=set()
 for d,ds,ns in os.walk(src,followlinks=False):
  require(all((Path(d)/k).relative_to(src).as_posix() in ({'images'}|depth_dirs) and not pico for k in ds),'extra folder')
  for k in ds:plain(Path(d)/k,True)
  for k in ns:
   f=Path(d)/k;plain(f);found.add(f.relative_to(src).as_posix())
   require(len(found)<=len(expected),'foreign or excessive member count')
 require(found==expected,'unlisted or missing files')
 receipt={'state':'verified_capture_sources_not_reconstructed','platform':pf,'profile':profile,'pairs':n,'rgb_bytes':total,'native_members':len(expected),'measured_translation_m':span,'headset_transport':'manual_folder_only','source_depth_images':bool(depth_dirs),'depth_bytes':sum(x.stat().st_size for x in native.values())}
 require(set(meta_before)==set(evidence) and all(digest(src/k)==v for k,v in meta_before.items()),'metadata changed during inspection');return receipt,accepted,evidence,hashes,meta_before
def run(src,dst=None):
 src=treepath(src);r,imgs,ev,hashes,meta_before=inspect(src)
 if dst is None:return r
 dst=dst.absolute();parent=treepath(dst.parent);require(not os.path.lexists(dst) and src not in dst.parents and dst!=src and dst not in src.parents,'new folder outside input needed')
 require(shutil.disk_usage(parent).free>=r['rgb_bytes']+r['depth_bytes']+2*(1<<30),'insufficient free space')
 temp=parent/('.rs-import-'+uuid.uuid4().hex);temp.mkdir();(temp/'images').mkdir();(temp/'evidence').mkdir()
 # Only fully verified imports are renamed. A failed transaction remains unpublished, does not replace existing work.
 out={}
 def put(rel,where,expect=None):
  original=src/rel;h0=expect or digest(original);target=temp/where;target.parent.mkdir(exist_ok=True,parents=True)
  with original.open('rb') as i,target.open('xb') as o:shutil.copyfileobj(i,o,1<<20)
  require(digest(target)==h0,'input changed during import');out[rel]=[where,h0]
 for i,pair in enumerate(imgs):
  for j,rel in enumerate(pair):
   where=rel if r['platform']=='Quest' else (f'images/frame_{i:06d}.jpg' if j==0 else 'evidence/'+rel)
   put(rel,where,hashes[2*i+j])
 for rel in ev:put(rel,rel if rel in ('trajectory.jsonl','scan_meta.json','native_depth_diagnostics.json') or rel.startswith('environment_depth') else 'evidence/'+rel,meta_before[rel])
 # Recheck metadata before publication if source could have changed during copy.
 for rel in ev:require(digest(src/rel)==out[rel][1],'metadata changed while copying')
 (temp/'evidence'/'import_manifest.json').write_text(json.dumps({**r,'sha256_and_target':out,'pico_training_view':'left_only_right_preserved' if r['platform']=='PICO' else None},ensure_ascii=False,indent=2),encoding='utf-8')
 require(not os.path.lexists(dst),'destination appeared');temp.rename(dst);return r
if __name__=='__main__':
 a=argparse.ArgumentParser(description=__doc__);a.add_argument('source',type=Path);a.add_argument('--destination',type=Path);v=a.parse_args();print(json.dumps(run(v.source,v.destination),indent=2))
