"""Audit or salvage real committed pairs from a private RS Gaussian long-scan folder.
Offline, no network, no automatic import; original inputs never change. Destination must not exist.
The output is a recovery segment, not a reconstructed model or a completed room scan.
"""
import argparse,hashlib,json,math,os,shutil,stat,uuid
from pathlib import Path
from PIL import Image
DISK=1<<30
def require(cond,reason):
 if not cond:raise ValueError(reason)
def plain(p,folder=False):
 st=p.lstat()
 require(not stat.S_ISLNK(st.st_mode) and not getattr(st,'st_file_attributes',0)&1024,'symlink/reparse unsupported')
 require(stat.S_ISDIR(st.st_mode) if folder else stat.S_ISREG(st.st_mode),'not a normal file or folder')
 return st
def treepath(p):
 p=p.absolute()
 for d in [*reversed(p.parents),p]:plain(d,True)
 return p
def number(x):return type(x) in (int,float) and math.isfinite(x)
def pose(v,q):
 require(isinstance(v,dict) and isinstance(q,dict) and all(number(v.get(k)) and abs(v[k])<10000 for k in 'xyz') and all(number(q.get(k)) for k in 'xyzw'),'bad pose')
 require(.97<=sum(q[k]**2 for k in 'xyzw')<=1.03,'bad quaternion')
def item(src,rel,spec):
 p=src.joinpath(*rel.split('/'));plain(p.parent,True);st=plain(p)
 require(type(spec) is int and 16<=spec<=16<<20 and st.st_size==spec,'incomplete eye image')
 # Decode with bounded dimensions; no trust in extensions or an unchecked file header.
 with Image.open(p) as im:
  require(im.format=='JPEG' and 2<=im.width<=4096 and 2<=im.height<=4096,'unexpected image format/size');im.load();sz=im.size
 return p,sz
def audit(src):
 src=treepath(src);log=src/'scan_pairs.jsonl';plain(log)
 pairs=[];prior_l=prior_r=bytes_used=0;previous_pf=None;tail=False
 with log.open('rb') as stream:
  for raw in iter(lambda:stream.readline(65537),b''):
   require(len(raw)<=65536,'oversize record')
   if not raw.endswith(b'\n'):
    # Only a torn final append is ignored. Never jump over an invalid complete record.
    require(not stream.read(1),'interior torn journal');tail=True;break
   row=json.loads(raw);i=len(pairs);require(type(row.get('n')) is int and row['n']==i,'missing/reordered pair')
   if isinstance(row.get('sample'),dict):
    pf='PICO';s=row['sample'];ln=f'left_{i:03d}.jpg';rn=f'right_{i:03d}.jpg'
    require(s.get('left')==ln and s.get('right')==rn and s.get('head_pose_valid') is True,'unexpected PICO eye name or invalid pose')
    lt=s.get('left_sensor_tick');rt=s.get('right_sensor_tick');pose(s.get('head_position'),s.get('head_rotation'))
   else:
    pf='Quest';l=row.get('l');r=row.get('r');ln=f'images/frame_{i:06d}_L.jpg';rn=f'images/frame_{i:06d}_R.jpg'
    require(isinstance(l,dict) and isinstance(r,dict),'missing per-eye record')
    for x,name,eye in [(l,ln,'left'),(r,rn,'right')]:
     require(x.get('image')==name and x.get('stereo_pair_id')==i and x.get('camera_eye')==eye,'unexpected Quest eye name or pair')
     pose(x.get('position_unity'),x.get('rotation_unity'))
    lt=l.get('camera_timestamp_us');rt=r.get('camera_timestamp_us');require(type(lt) is int and type(rt) is int and abs(lt-rt)<=9000,'invalid Quest pair clock')
   require(previous_pf in (None,pf),'mixed platform or tracking session')
   require(type(lt) is int and type(rt) is int and lt>prior_l and rt>prior_r,'repeated or invalid eye timestamp')
   lp,ls=item(src,ln,row['bl']);rp,rs=item(src,rn,row['br']);require(ls==rs,'unequal eye dimensions')
   if pairs:require(ls==pairs[0][3],'resolution changed')
   bytes_used+=row['bl']+row['br']
   pairs.append((row,lp,rp,ls));prior_l,prior_r,previous_pf=lt,rt,pf
 require(bool(pairs),'no proved stereo pairs')
 return previous_pf,pairs,bytes_used,tail
def run(src,dest=None):
 src=treepath(src);pf,pairs,count,tail=audit(src)
 result={'schema':'rescene.gaussian-recovery.v1','platform':pf,'state':'recovered_source_segment_not_reconstructed','pairs':len(pairs),'rgb_bytes':count,'ignored_torn_final_append':tail,
         'projection':'translated_source_views','tracking_epoch':'original_segment_only','resume_policy':'new_tracking_epoch_requires_relocalization','reconstruction_complete':False,'camera_calibration':'per_eye_as_recorded_not_revalidated' if pf=='Quest' else 'see_capture_header_if_available'}
 if dest is None:return result
 dest=dest.absolute();parent=treepath(dest.parent);require(not os.path.lexists(dest) and dest!=src and src not in dest.parents and dest not in src.parents,'choose a new folder outside the source')
 require(shutil.disk_usage(parent).free>=DISK+count+32*1024**2,'insufficient free space')
 hashes={}
 temp=parent/('.rs-recovery-'+uuid.uuid4().hex);temp.mkdir()
 try:
  with (temp/'accepted-pairs.jsonl').open('x',encoding='utf-8',newline='\n') as o:
   for row,l,r,_ in pairs:
    for f in [l,r]:
     target=temp/f.relative_to(src);target.parent.mkdir(parents=True,exist_ok=True)
     with f.open('rb') as inp,target.open('xb') as out:shutil.copyfileobj(inp,out,1024**2)
     require(target.stat().st_size==f.stat().st_size,'copy incomplete')
     digest=hashlib.sha256(f.read_bytes()).hexdigest();require(hashlib.sha256(target.read_bytes()).hexdigest()==digest,'copy hash mismatch');hashes[f.relative_to(src).as_posix()]=digest
    o.write(json.dumps(row,ensure_ascii=False,separators=(',',':'))+'\n')
  header=src/'scan_header.json'
  if header.exists():
   require(0<plain(header).st_size<=65536,'unexpected scan header');obj=json.loads(header.read_text(encoding='utf-8-sig'))
   require(obj.get('profile')=='long_room_090' and obj.get('platform')==pf,'wrong capture header');(temp/'scan_header.json').write_text(json.dumps(obj,ensure_ascii=False),encoding='utf-8')
  (temp/'recovery_sha256.json').write_text(json.dumps(hashes,indent=2),encoding='utf-8')
  (temp/'recovery_manifest.json').write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding='utf-8')
  # Windows' rename is non-replacing (destination checked again for portable safety).
  require(not os.path.lexists(dest),'destination appeared');temp.rename(dest)
 except BaseException:
  # Do not delete any user data or pre-existing path. This is our unique empty output transaction.
  # The staging folder stays unpublished for investigation; never remove any pre-existing data.
  raise
 return result
if __name__=='__main__':
 a=argparse.ArgumentParser();a.add_argument('source',type=Path);a.add_argument('--new-folder',type=Path);v=a.parse_args()
 print(json.dumps(run(v.source,v.new_folder),indent=2,ensure_ascii=False))
