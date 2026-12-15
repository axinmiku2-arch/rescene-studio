"""Local seam A/B: same matched poses and color gains, differing only in visibility fusion."""
import argparse,json,math,time
from pathlib import Path
import cv2,numpy as np
from PIL import Image
from roomvision_phone_stitch import load,refine,compensate,compose

def patch(img,r,k,width,pad):
    h=width//2; source_yaw=float(np.arctan2(r[0,2],r[2,2]))
    # Find coverage on the expanded cylinder. Use 64 rows at a time to bound RAM.
    x=np.arange(-pad,width+pad,dtype=np.float32)
    t=((x+.5)/width-.5)*(2*np.pi); ts,tc=np.sin(t),np.cos(t)
    iw,ih=img.shape[1],img.shape[0]; fx,fy,cx,cy=k
    xs=[]; ys=[]
    for y0 in range(0,h,64):
        y1=min(h,y0+64)
        ph=np.pi*(.5-(np.arange(y0,y1,dtype=np.float32)+.5)/h)
        cp,sp=np.cos(ph)[:,None],np.sin(ph)[:,None]
        world=np.stack((cp*ts,np.broadcast_to(sp,(y1-y0,len(x))),cp*tc),axis=-1)
        loc=world@r.astype(np.float32)
        z=loc[...,2]; z0=np.maximum(z,1e-6)
        uu=loc[...,0]/z0*fx+cx; vv=-loc[...,1]/z0*fy+cy
        yes=(z>0)&(uu>=0)&(vv>=0)&(uu<=iw-1)&(vv<=ih-1)
        # Split wrapped cameras into contiguous horizontal chunks; pixels at poles can legitimately span the width.
        ix,iy=np.where(yes.T)
        if len(ix):xs.append(ix);ys.append(iy+y0)
    if not xs:return []
    xs=np.concatenate(xs);ys=np.concatenate(ys)
    cols=np.unique(xs); segments=np.split(cols,np.nonzero(np.diff(cols)>1)[0]+1); out=[]
    for seq in segments:
        if not len(seq):continue
        lo=int(seq[0]); hi=int(seq[-1])+1
        yy=ys[(xs>=lo)&(xs<hi)]
        y0=int(yy.min());y1=int(yy.max())+1
        ph=np.pi*(.5-(np.arange(y0,y1,dtype=np.float32)+.5)/h)
        cp,sp=np.cos(ph)[:,None],np.sin(ph)[:,None]
        local=(np.stack((cp*ts[lo:hi],np.broadcast_to(sp,(y1-y0,hi-lo)),cp*tc[lo:hi]),axis=-1)@r.astype(np.float32))
        z=local[...,2]; z0=np.maximum(z,1e-6)
        u=(local[...,0]/z0*fx+cx).astype(np.float32);v=(-local[...,1]/z0*fy+cy).astype(np.float32)
        valid=(z>0)&(u>=0)&(v>=0)&(u<=iw-1)&(v<=ih-1)
        rgb=cv2.remap(img,u,v,cv2.INTER_LINEAR,borderMode=cv2.BORDER_CONSTANT);rgb[~valid]=0
        margin=np.maximum(0,np.minimum(np.minimum(u,iw-1-u),np.minimum(v,ih-1-v)))
        score=np.maximum(0,z)**8 * np.clip(margin/max(1,min(iw,ih)*.09),0,1)
        out.append(((lo,y0),rgb,valid.astype(np.uint8)*255,score))
    return out

def addbest(best,scores,corner,rgb,mask,score):
    x,y=corner;h,w=mask.shape; s=scores[y:y+h,x:x+w];go=(mask>0)&(score>=s)
    best[y:y+h,x:x+w][go]=rgb[go];s[go]=score[go]

def composite(frames, width=2048, blend=True):
    pad=width//12; W=width+2*pad;H=width//2;small=512;factor=width//small; ps=pad//factor; pad=ps*factor;W=width+2*pad
    work=[]; byframe=[]
    for idx,(img,r,k,_) in enumerate(frames):
        for corner,rgb,m,_ in patch(img,r,k,small,ps):
            if np.count_nonzero(m)<5:continue
            work.append((idx,corner,cv2.UMat(rgb.astype(np.float32)),cv2.UMat(m)))
    seams=cv2.detail_GraphCutSeamFinder("COST_COLOR_GRAD").find([x[2] for x in work],[x[1] for x in work],[x[3] for x in work])
    # Blending low frequencies over a modest seam strip, not across the whole overlap.
    blender=None
    if blend:
        blender=cv2.detail_MultiBandBlender();blender.setNumBands(3);blender.prepare((0,0,W,H))
    best=np.zeros((H,W,3),np.uint8); bs=np.full((H,W),-1.,np.float32)
    hard=np.zeros_like(best); hs=np.full_like(bs,-1.)
    for idx,(img,r,k,_) in enumerate(frames):
        support=np.zeros((small//2,small+2*ps),np.uint8)
        for item,m in zip(work,seams):
            if item[0]!=idx:continue
            mask=m.get();x,y=item[1]; hh,ww=mask.shape
            reg=support[y:y+hh,x:x+ww]; np.maximum(reg,mask,out=reg)
        support=cv2.dilate(support,np.ones((3,3),np.uint8))
        support=cv2.resize(support,(W,H),interpolation=cv2.INTER_NEAREST)
        for corner,rgb,m,score in patch(img,r,k,width,pad):
            addbest(best,bs,corner,rgb,m,score)
            x,y=corner;h,w=m.shape
            cut=cv2.bitwise_and(support[y:y+h,x:x+w],m)
            if np.count_nonzero(cut):
                addbest(hard,hs,corner,rgb,cut,score)
                if blender is not None:blender.feed(rgb.astype(np.int16),cut,corner)
    valid=None; mixed=None
    if blender is not None:
        mixed,valid=blender.blend(None,None)
        mixed=np.clip(mixed,0,255).astype(np.uint8)
        mixed[valid==0]=best[valid==0]
    missing=hs<0
    hard[missing]=best[missing]
    fallback=float(np.mean((missing if valid is None else valid==0)[:,pad:pad+width]))
    return (None if mixed is None else mixed[:,pad:pad+width]),hard[:,pad:pad+width],best[:,pad:pad+width],(bs[:,pad:pad+width]>=0),fallback

def main():
    p=argparse.ArgumentParser();p.add_argument("zip",type=Path);p.add_argument("output",type=Path);p.add_argument("--width",type=int,choices=[1024,2048,4096],default=2048)
    a=p.parse_args();start=time.perf_counter(); meta,frames=load(a.zip,2240)
    rr,edges,match,st=refine(frames)
    print("alignment complete",round(time.perf_counter()-start,1),flush=True)
    gains=compensate(frames,match)
    corrected=[(np.clip(img.astype(np.float32)*g,0,255).astype(np.uint8) if np.any(abs(g-1)>.012) else img,r,k,None) for (img,_,k),r,g in zip(frames,rr,gains)]
    frames.clear()
    multi,hard,best,coverage,fallback=composite(corrected,a.width)
    base,mask=compose(corrected,a.width,360)
    a.output.mkdir(parents=True,exist_ok=False)
    for name,im in [('01-feather',base),('02-graphcut-hard',hard),('03-graphcut-multiband',multi),('04-single-source',best)]:
        Image.fromarray(im).save(a.output/(name+'.jpg'),quality=96,subsampling=0)
    report={**st,"geometryCoverage":float(coverage.mean()),"featherCoverage":float((mask>0).mean()),"seamFallbackFraction":fallback,
             "sourceCount":len(corrected),"pairCount":len(edges),"width":a.width,"seconds":time.perf_counter()-start,
             "grade":"experimental only; base visual registration and room-scale parallax unchanged"}
    (a.output/"seam-report.json").write_text(json.dumps(report,indent=2),encoding="utf8")
    print(json.dumps(report),flush=True)
if __name__=="__main__":main()
