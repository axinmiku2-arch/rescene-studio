"""Constrained Studio panorama-result preview resolution (never edits output files)."""
import json
from pathlib import Path
IMAGE_EXT={".png",".jpg",".jpeg",".webp"}
KEYS=("left","right","coverage","seams","comparison","report","reviewHtml")
def _plain(p):
 s=p.lstat()
 return not p.is_symlink() and not (getattr(s,"st_file_attributes",0)&0x400)
def _inside(root,p,ext):
 if not isinstance(p,str) or not p or len(p)>800 or "\\" in p or ":" in p or p.startswith("/"):return None
 if any(a in ("",".","..") for a in p.split("/")):return None
 f=root/p
 try:
  if f.suffix.lower() not in ext or not f.is_file() or not _plain(f):return None
  if not f.resolve(strict=True).is_relative_to(root):return None
  if not all(_plain(q) for q in f.parents if q==root or q.is_relative_to(root)):return None
 except (OSError,RuntimeError,ValueError):return None
 return f
def read_stereo_review(directory):
 if directory is None:return None
 dr=Path(directory)
 try:
  if not dr.is_dir() or not _plain(dr):return None
  dr=dr.resolve(strict=True)
  rf=dr/"panorama-result.json"
  if not rf.is_file() or not _plain(rf) or not 1<=rf.stat().st_size<=2000000:return None
  result=json.loads(rf.read_text(encoding="utf-8-sig"))
  if result.get("schema")!="rescene.studio.panorama-result.v1" or result.get("workflow")!="panorama-photo":return None
  if result.get("status") not in ("export-ready","preview-only"):return None
  row=result.get("stereoReview")
  if not isinstance(row,dict):return None
  found={k:_inside(dr,row.get(k),{".json",".txt"} if k=="report" else {".html"} if k=="reviewHtml" else IMAGE_EXT) for k in KEYS}
  if not found["left"] or not found["right"] or found["left"].resolve()==found["right"].resolve():return None
  return {**found,"status":result["status"]}
 except (OSError,RuntimeError,ValueError,TypeError,AttributeError):return None
