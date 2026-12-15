"""Conservative metric pose ingestion for Room Vision's fixed-center panorama fit."""
from collections import Counter
import math
import numpy as np
MAX_NS=20_000_000
def trusted(frame):
    q=frame.get('visualInertial')
    if not isinstance(q,dict) or q.get('source')!='arcore_shared_camera' or q.get('state')!='TRACKING':return None
    session=q.get('segment')
    anchor=q.get('anchorId')
    if q.get('poseBasis')!='arcore_anchor' or not isinstance(anchor,str) or not 1<=len(anchor)<=96:return None
    t=q.get('timestampNs'); camera=frame.get('sensorTimestampNs')
    if not isinstance(session,str) or not session or len(session)>96 or type(t) is not int or type(camera) is not int or min(t,camera)<=0 or abs(t-camera)>MAX_NS:return None
    association=q.get('lensAssociation')
    if association=='same_shared_result_physical_id':
        if q.get('exactSharedRequest') is not True or not isinstance(q.get('stillPhysicalId'),str) or not q['stillPhysicalId']:return None
    elif association not in ('single_physical','same_physical_id'):return None
    position=q.get('positionMeters')
    if not isinstance(position,list) or len(position)!=3 or not all(type(v) in (int,float) and math.isfinite(v) and abs(v)<10000 for v in position):return None
    return (session,anchor),np.array(position,dtype=float)

def pair_weights(frames,matches):
    poses=[trusted(f) for f in frames]
    baseline=[]; mismatched=0; weights={}; counts=Counter(p[0] for p in poses if p is not None)
    for i,j,*_ in matches:
        a,b=poses[i],poses[j]
        if a is None or b is None:continue
        if a[0]!=b[0]:mismatched+=1;continue
        gap=float(np.linalg.norm(a[1]-b[1]))
        # Reference-only: large offsets can introduce depth-dependent parallax.
        # Never sever the visual overlap graph based on VIO alone.
        weights[i,j]=max(.12,1/(1+(gap/.075)**2))
        baseline.append(gap)
    return weights, dict(trustedFrames=sum(counts.values()),segments=len(counts),ratedPairs=len(baseline),
                         differentSegmentPairs=mismatched,downweightedPairs=sum(w<.85 for w in weights.values()),
                         medianBaselineMeters=float(np.median(baseline)) if baseline else None,
                         mode='parallax-aware robust weighting' if weights else 'rotation+visual fallback')
