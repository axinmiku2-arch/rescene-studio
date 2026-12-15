"""Camera-pose equirectangular projection spike; not a camera or feature stitcher.

Input: roomvision.pano-keyframes.v1 in a directory, JPEG/PNG basenames,
rectified pinhole intrinsics in pixels, cameraToWorld rotation rows (right, up,
forward in columns; y points up). Every frame must share a near-static optical
center. No unobserved pixels are marked valid.
"""
import argparse, json, math
from pathlib import Path
from PIL import Image
import numpy as np
def read_batch(manifest):
    root=manifest.parent.resolve()
    if manifest.stat().st_size>128000:raise ValueError("oversized keyframe manifest")
    info=json.loads(manifest.read_text(encoding="utf-8-sig"))
    if info.get("schema")!="roomvision.pano-keyframes.v1" or info.get("projection")!="rectified-pinhole":
        raise ValueError("unsupported keyframe schema or projection")
    frames=info.get("frames",[])
    if not 2<=len(frames)<=64:raise ValueError("requires 2-64 keyframes")
    loaded=[]
    for fi in frames:
        leaf=fi["image"]
        if Path(leaf).name!=leaf or "/" in leaf or "\\" in leaf:raise ValueError("invalid image basename")
        fp=(root/leaf).resolve()
        if fp.parent!=root or fp.stat().st_size>20*1024*1024:raise ValueError("unsafe or oversized frame")
        with Image.open(fp) as im:
            if im.format not in ("JPEG","PNG") or im.width*im.height>2048**2:raise ValueError("unexpected frame format or size")
            data=np.array(im.convert("RGB"),dtype=np.uint8)
        rotation=np.asarray(fi["cameraToWorld"],dtype=np.float32)
        camera=np.asarray([fi[k] for k in ("fx","fy","cx","cy")],dtype=np.float32)
        if rotation.shape!=(3,3) or not np.all(np.isfinite(rotation)) or not np.allclose(rotation.T@rotation,np.eye(3),atol=.002) or abs(np.linalg.det(rotation)-1)>.002:
            raise ValueError("rotation must be a proper orthonormal matrix")
        h,w=data.shape[:2]
        if not np.all(np.isfinite(camera)) or not(camera[0]>0 and camera[1]>0 and 0<=camera[2]<w and 0<=camera[3]<h):
            raise ValueError("invalid pinhole intrinsics")
        center=np.asarray(fi["positionMeters"],dtype=np.float32)
        if center.shape!=(3,) or not np.all(np.isfinite(center)):raise ValueError("invalid camera optical center")
        loaded.append((data,rotation,camera,center))
    return loaded
def compose(frames,width=1024,coverage=360):
    if width not in (256,512,1024,2048,4096) or coverage not in (180,360):raise ValueError("unsupported coverage or canvas size")
    height=width//2 if coverage==360 else width
    output=np.zeros((height,width,3),dtype=np.uint8); mask=np.zeros((height,width),dtype=np.uint8)
    theta=np.deg2rad(((np.arange(width,dtype=np.float32)+.5)/width-.5)*coverage)
    ts,tc=np.sin(theta)[None,:],np.cos(theta)[None,:]
    for y0 in range(0,height,64):
        y1=min(height,y0+64)
        phi=np.pi*(.5-(np.arange(y0,y1,dtype=np.float32)+.5)/height)[:,None]
        c,s=np.cos(phi),np.sin(phi)
        world=np.stack((c*ts,np.broadcast_to(s,(y1-y0,width)),c*tc),axis=-1)
        weights=np.zeros((y1-y0,width),np.float32); rgb=np.zeros((y1-y0,width,3),np.float32)
        for colors,rot,(fx,fy,cx,cy),_ in frames:
            h,w=colors.shape[:2];local=world@rot
            forward=local[:,:,2]
            z=np.maximum(forward,.00001)
            uu=local[:,:,0]/z*fx+cx;vv=-local[:,:,1]/z*fy+cy
            margin=np.minimum(np.minimum(uu,w-1-uu),np.minimum(vv,h-1-vv))
            ok=(forward>0)&(margin>=0)
            y,x=np.nonzero(ok)
            if not x.size:continue
            u,v=uu[y,x],vv[y,x]
            ix=np.floor(u).astype(int);iy=np.floor(v).astype(int)
            dx=(u-ix).astype(np.float32)[:,None];dy=(v-iy).astype(np.float32)[:,None]
            ix1=np.minimum(w-1,ix+1);iy1=np.minimum(h-1,iy+1)
            val=(colors[iy,ix]*(1-dx)+colors[iy,ix1]*dx)*(1-dy)+(colors[iy1,ix]*(1-dx)+colors[iy1,ix1]*dx)*dy
            wt=(np.clip(margin[y,x]/max(2,min(h,w)*.1),.001,1)*forward[y,x]**2).astype(np.float32)
            weights[y,x]+=wt;rgb[y,x]+=wt[:,None]*val
        ok=weights>0
        mask[y0:y1][ok]=255
        output[y0:y1][ok]=np.clip(rgb[ok]/weights[ok,None]+.5,0,255).astype(np.uint8)
    return output,mask
def coverage_report(frames,mask):
    middle=len(mask)//12
    if middle==0:raise ValueError("canvas too small")
    positive=mask>0
    drift=float(max(np.linalg.norm(a[3]-b[3]) for a in frames for b in frames))
    # Gate an export conservatively. Coverage alone does not guarantee stitch quality.
    overall=float(np.mean(positive));top=float(np.mean(positive[:middle]));bottom=float(np.mean(positive[-middle:]))
    return dict(overall=overall,north=top,south=bottom,opticalCenterDriftMeters=drift,passesGeometryGate=(overall>=.995 and min(top,bottom)>=.99 and drift<=.04))
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("manifest",type=Path);p.add_argument("output",type=Path)
    p.add_argument("--width",type=int,default=1024);p.add_argument("--coverage",type=int,choices=(180,360),default=360)
    a=p.parse_args()
    frames=read_batch(a.manifest);out,mask=compose(frames,a.width,a.coverage);report=coverage_report(frames,mask)
    a.output.mkdir(parents=True,exist_ok=False)
    Image.fromarray(mask).save(a.output/"coverage.png")
    Image.fromarray(out).save(a.output/"diagnostic-pano.png")
    (a.output/"report.json").write_text(json.dumps(report,indent=2),encoding="utf8")
    print(json.dumps(report));return 0 if report["passesGeometryGate"] else 2
if __name__=="__main__":raise SystemExit(main())
