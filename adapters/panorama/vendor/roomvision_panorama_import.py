"""Offline importer for Room Vision's isolated panorama gallery (no video access)."""
import argparse, hashlib, io, json, math, os, shutil, sys, uuid, warnings
from pathlib import Path
from xml.etree import ElementTree as ET
from PIL import Image, ImageOps, PngImagePlugin
SCHEMA="roomvision.panorama-photo.v1"
GP="http://ns.google.com/photos/1.0/panorama/"
RDF="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
X="adobe:ns:meta/"
APP1=b"http://ns.adobe.com/xap/1.0/\0"
FIELDS={"ProjectionType","FullPanoWidthPixels","FullPanoHeightPixels","CroppedAreaImageWidthPixels","CroppedAreaImageHeightPixels","CroppedAreaLeftPixels","CroppedAreaTopPixels","PoseHeadingDegrees","InitialViewHeadingDegrees"}
LIMIT_PIXELS=48_000_000
Image.MAX_IMAGE_PIXELS=LIMIT_PIXELS
PngImagePlugin.MAX_TEXT_CHUNK=256_000
PngImagePlugin.MAX_TEXT_MEMORY=512_000
def wrap(n): return ((n+180)%360)-180
def safe_title(text):
    v="".join(ch for ch in text if ch.isprintable()).strip()[:80]
    return v or "Panorama"
def xmp_fields(image):
    t=image.info.get("xmp") or image.info.get("XML:com.adobe.xmp")
    if not t:return {}
    if isinstance(t,str):t=t.encode("utf-8")
    if len(t)>256_000 or b"<!doctype" in t.lower() or b"<!entity" in t.lower():
        raise ValueError("Unsupported or oversized XMP")
    root=ET.fromstring(t);out={};tag=lambda k:f"{{{GP}}}{k}"
    for k in FIELDS:
        vals={n.attrib[tag(k)].strip() for n in root.iter() if tag(k) in n.attrib}
        vals.update(n.text.strip() for n in root.iter(tag(k)) if n.text)
        if len(vals)>1:raise ValueError("Conflicting GPano "+k)
        if vals:out[k]=vals.pop()
    return out
def identify(xmp,w,h,declared):
    if not xmp:
        if not declared:raise ValueError("No GPano projection metadata; explicitly choose --coverage 360 or 180 for known equirectangular source")
        return declared, None, None, 0.0
    if xmp.get("ProjectionType")!="equirectangular":raise ValueError("Only equirectangular GPano is supported")
    tags=["FullPanoWidthPixels","FullPanoHeightPixels","CroppedAreaImageWidthPixels","CroppedAreaImageHeightPixels","CroppedAreaLeftPixels","CroppedAreaTopPixels"]
    try: fw,fh,cw,ch,left,top=(int(xmp[k]) for k in tags)
    except (KeyError,ValueError) as exc:raise ValueError("Incomplete GPano crop metadata") from exc
    if not (0<fw<=100_000 and 0<fh<=50_000 and 0<cw<=fw and 0<ch<=fh and left>=0 and top>=0 and left+cw<=fw and top+ch<=fh and fw==2*fh):
        raise ValueError("Invalid GPano crop geometry")
    # Accept a consistently rescaled upload; never stretch one crop into another.
    if abs(w*ch-h*cw)>max(cw,ch):raise ValueError("GPano dimensions disagree with decoded aspect")
    if cw==fw and ch==fh and left==top==0:cover=360
    elif 2*cw==fw and ch==fh and top==0:cover=180
    else:raise ValueError("Partial panoramas that do not cover exactly one sphere or hemisphere are not supported")
    if declared and declared!=cover:raise ValueError("Declared field of view conflicts with GPano")
    pose=float(xmp["PoseHeadingDegrees"]) if "PoseHeadingDegrees" in xmp else None
    heading=0 if pose is None or "InitialViewHeadingDegrees" not in xmp else wrap(float(xmp["InitialViewHeadingDegrees"])-pose-(left+cw*.5-fw*.5)*360/fw)
    if not math.isfinite(heading) or (pose is not None and not math.isfinite(pose)):
        raise ValueError("Nonfinite GPano heading")
    # New normalized 180 images get centered crop metadata; adjust pose to actual image center.
    if pose is not None: pose=(pose+(left+cw*.5-fw*.5)*360/fw)%360
    return cover,pose,heading,left
def make_xmp(w,h,coverage,pose,heading):
    fw=h*2;left=(fw-w)//2
    values={"ProjectionType":"equirectangular","UsePanoramaViewer":"True","FullPanoWidthPixels":fw,"FullPanoHeightPixels":h,
            "CroppedAreaImageWidthPixels":w,"CroppedAreaImageHeightPixels":h,"CroppedAreaLeftPixels":left,"CroppedAreaTopPixels":0}
    if pose is not None:
        # Photo Sphere uses geographic headings; InitialViewHeadingDegrees is documented as Integer.
        values["PoseHeadingDegrees"] = f"{pose:.5f}"
        values["InitialViewHeadingDegrees"] = int(round((pose+heading)%360))%360
    ET.register_namespace("x",X);ET.register_namespace("rdf",RDF);ET.register_namespace("GPano",GP)
    top=ET.Element(f"{{{X}}}xmpmeta")
    rdf=ET.SubElement(top,f"{{{RDF}}}RDF")
    ET.SubElement(rdf,f"{{{RDF}}}Description",{f"{{{GP}}}{k}":str(v) for k,v in values.items()})
    return ET.tostring(top,encoding="utf-8")
def save_jpeg(image,out,xmp=None):
    b=io.BytesIO(); image.save(b,format="JPEG",quality=95,subsampling=0,optimize=True)
    data=b.getvalue()
    if xmp:
        x=APP1+xmp
        data=data[:2]+b"\xff\xe1"+(len(x)+2).to_bytes(2,"big")+x+data[2:]
    out.write_bytes(data)
def package(path,root,coverage=None,heading=None,title=None,long_edge=4096,source="phone"):
    path,root=Path(path),Path(root)
    if path.stat().st_size>96*1024*1024:raise ValueError("Input exceeds 96 MiB")
    if long_edge not in (2048,4096,6144,8192):raise ValueError("Unsupported image budget")
    with warnings.catch_warnings():
        warnings.simplefilter("error",Image.DecompressionBombWarning)
        with Image.open(path) as image:
            if image.format not in ("JPEG","PNG") or getattr(image,"n_frames",1)!=1:raise ValueError("Only still JPEG and PNG are supported")
            xmp=xmp_fields(image)
            if xmp and image.getexif().get(274,1)!=1:raise ValueError("Rotate the GPano into stored orientation before importing")
            image=ImageOps.exif_transpose(image);w,h=image.size
            if w*h>LIMIT_PIXELS:raise ValueError("Input pixel budget exceeded")
            cover,pose,from_xmp,_=identify(xmp,w,h,coverage)
            ratio=2 if cover==360 else 1
            if abs(w-ratio*h)>1:raise ValueError("360 mono requires 2:1; 180 mono requires 1:1 per full-height hemisphere; no flat image stretch")
            edge=min(h,long_edge//ratio)
            if edge<64:raise ValueError("Photo below minimum panorama resolution")
            new=(edge*ratio,edge)
            rgb=image.convert("RGB")
            if rgb.size!=new:rgb=rgb.resize(new,Image.Resampling.LANCZOS)
    hd=float(heading) if heading is not None else (from_xmp or 0.0)
    if not math.isfinite(hd):raise ValueError("Heading must be finite")
    hd=0.0 if cover==180 and abs(wrap(hd))>=90 else wrap(hd)
    name=safe_title(title or path.stem)
    root.mkdir(parents=True,exist_ok=True)
    stage=root/(".stage-"+uuid.uuid4().hex);stage.mkdir()
    try:
        output=stage/"panorama.jpg"
        save_jpeg(rgb,output,make_xmp(*new,cover,pose,hd))
        # Use a narrow center crop as the hallway preview, centered on initial view where possible.
        cx=round(new[0]*(.5+hd/cover)); tw=new[0]//2 if cover==180 else new[0]//4; th=tw*9//16
        top=(new[1]-th)//2;left=cx-tw//2
        if cover==360 and (left<0 or left+tw>new[0]):
            wrapped=Image.new("RGB",(new[0]*2,new[1]));wrapped.paste(rgb,(0,0));wrapped.paste(rgb,(new[0],0));left%=new[0]
            thumb=wrapped.crop((left,top,left+tw,top+th))
        else:
            left=min(max(0,left),new[0]-tw);thumb=rgb.crop((left,top,left+tw,top+th))
        thumb.thumbnail((512,288),Image.Resampling.LANCZOS);save_jpeg(thumb,stage/"thumbnail.jpg")
        digest=hashlib.sha256(output.read_bytes()).hexdigest()
        stable=hashlib.sha256(json.dumps([digest,name,cover,hd,source],ensure_ascii=False).encode()).hexdigest()[:20]
        manifest={"schema":SCHEMA,"id":stable,"title":name,"image":"panorama.jpg","thumbnail":"thumbnail.jpg","width":new[0],"height":new[1],"projection":"equirectangular","coverage":cover,"stereoLayout":"mono","initialHeadingDegrees":hd,"source":source,"sha256":digest}
        (stage/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        result=root/stable
        if result.exists():
            if not result.is_dir() or (result/"manifest.json").read_bytes()!=(stage/"manifest.json").read_bytes() or hashlib.sha256((result/"panorama.jpg").read_bytes()).hexdigest()!=digest:
                raise ValueError("Existing package does not match this import; not replacing it")
        else:
            stage.rename(result)
        return result
    finally:
        if stage.exists():shutil.rmtree(stage)
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("input",type=Path);p.add_argument("output",type=Path)
    p.add_argument("--coverage",type=int,choices=(180,360));p.add_argument("--heading",type=float);p.add_argument("--title")
    p.add_argument("--long-edge",type=int,choices=(2048,4096,6144,8192),default=4096)
    p.add_argument("--source",choices=("phone","quest","test"),default="phone")
    a=p.parse_args()
    try:print(package(a.input,a.output,a.coverage,a.heading,a.title,a.long_edge,a.source))
    except (ValueError,OSError,ET.ParseError,Image.DecompressionBombError,Image.DecompressionBombWarning) as e: print("Import rejected:",e,file=sys.stderr);return 2
    return 0
if __name__=="__main__":sys.exit(main())
