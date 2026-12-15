"""Exact-time, browser-safe original/candidate review pairs for a production node.

Both original and candidate are real equirectangular inputs. A review pair is
silent, 960x540 and mono (for TB, the top/left eye is used). It is not a master.
The node API uses source frames numbered from 1; the production index/proofs use
zero-based frames internally.
"""
from __future__ import annotations

from fractions import Fraction
from pathlib import Path
import hashlib
import json
import os
import re
import tempfile
import threading

import media_pipeline as media

VIEWS = {"front":0,"left":-90,"right":90,"rear":180}
PROXY_WIDTH, PROXY_HEIGHT = 960, 540
WINDOW_SECONDS = 4
FORMAT = "rescene.production-node-review.v1"
FILE_RE = re.compile(r"node-review-[0-9a-f]{20}-(?:source|review)\.(?:mp4|jpg)\Z")
LOCK = threading.Lock()
HDR_TRANSFER = {"smpte2084","arib-std-b67"}


def is_review_filename(name):
    return type(name) is str and FILE_RE.fullmatch(name) is not None


def _meta(path):
    raw,_ = media._run("ffprobe",[
        "-v","error","-select_streams","v:0",
        "-show_entries",("stream=width,height,codec_name,pix_fmt,profile,time_base,start_pts,"
                         "sample_aspect_ratio,color_range,color_space,color_primaries,color_transfer:"
                         "stream_tags=stereo_mode"),
        "-of","json",path],timeout=30)
    rows=json.loads(raw).get("streams",[])
    if len(rows)!=1:
        raise ValueError("one primary video stream required")
    return rows[0]


def _input_proof(original,candidate,index,first,last):
    info=index.get("source") or {}
    frames=index.get("frames")
    if (index.get("schema")!="rescene.source-index.v1" or not isinstance(frames,list)
        or info.get("frame_count")!=len(frames) or info.get("name")!=original.name):
        raise ValueError("the verified original source index is unavailable")
    if original==candidate:
        raise ValueError("the original cannot also be used as the finished candidate")
    if not (type(first) is int and type(last) is int and 1<=first<=last<=len(frames)):
        raise ValueError("requested node frame bounds are outside the original")
    layout=info.get("layout")
    if layout not in ("erp-mono","erp-tb"):
        raise ValueError("node review requires an explicitly declared ERP source")
    proof_file=candidate.with_suffix(".provenance.json")
    media._without_links(proof_file)
    if not proof_file.is_file() or proof_file.stat().st_size>262144:
        raise ValueError("candidate has no bounded native provenance")
    proof=json.loads(proof_file.read_text(encoding="utf8"))
    target=proof.get("target",{})
    st=proof.get("source",{})
    verification=proof.get("verification",{})
    orig_sig=media._stat_signature(original)
    cand_sig=media._stat_signature(candidate)
    source_sha=media._sha(original)
    candidate_sha=media._sha(candidate)
    if (proof.get("schema")!="rescene.360-candidate.v1" or proof.get("name")!=candidate.name
        or proof.get("sha256")!=candidate_sha or source_sha!=info.get("sha256") or st.get("sha256")!=source_sha
        or st.get("name")!=original.name or verification.get("exact_display_pts") is not True
        or verification.get("operator_declared_erp") is not True or target.get("final_frame_end_matches") is not True):
        raise ValueError("candidate provenance, source checksum, or exact timing failed verification")
    if target.get("projection")!="equirectangular" or target.get("layout")!=layout:
        raise ValueError("candidate projection or eye layout differs from the indexed source")
    expected_order="top-left-eye/bottom-right-eye" if layout=="erp-tb" else None
    if target.get("eye_order")!=expected_order:
        raise ValueError("candidate eye order is not proven")
    a,b=st.get("start_frame"),st.get("end_frame")
    if (type(a) is not int or type(b) is not int or not 0<=a<=first-1<=last-1<=b<len(frames)
        or target.get("frame_count")!=b-a+1 or st.get("time_base")!=info.get("time_base")
        or st.get("start_pts")!=frames[a].get("pts") or st.get("end_pts")!=frames[b].get("end_pts")):
        raise ValueError("candidate does not represent exactly the requested original frames")
    _, records, tb=media._indexed_interval(original,index,a,b)
    orig_meta, cand_meta=_meta(original),_meta(candidate)
    media._valid_layout(layout,orig_meta,required=True)
    media._valid_layout(layout,cand_meta,required=True)
    if ((orig_meta.get("width"),orig_meta.get("height"),orig_meta.get("time_base"))!=
        (info.get("width"),info.get("height"),info.get("time_base"))):
        raise ValueError("actual original media differs from the source index")
    if ((cand_meta.get("width"),cand_meta.get("height"),cand_meta.get("codec_name"),cand_meta.get("pix_fmt"),cand_meta.get("profile"),
         cand_meta.get("time_base"),int(cand_meta.get("start_pts",0)))!=
        (target.get("width"),target.get("height"),"hevc","yuv420p10le","Main 10",target.get("time_base"),0)):
        raise ValueError("actual 360 candidate differs from its verified native metadata")
    if orig_meta.get("color_transfer") in HDR_TRANSFER or cand_meta.get("color_transfer") in HDR_TRANSFER:
        raise ValueError("HDR browser proxy needs a calibrated viewing transform, which is not installed")
    if media._stat_signature(original)!=orig_sig or media._stat_signature(candidate)!=cand_sig:
        raise RuntimeError("source or candidate changed while checking review evidence")
    return info,frames,tb,proof,orig_meta,cand_meta,orig_sig,cand_sig


def _input_seek(path, tick, tb):
    args=["-threads","2","-copyts"]
    seconds=tick*tb-2
    if seconds>0:
        args+=["-seek_timestamp","1","-ss",f"{float(seconds):.9f}","-noaccurate_seek"]
    return [*args,"-i",path]


def _one(path,out,*,meta,layout,yaw,begin,end,in_tb,out_tb,wanted,wanted_end):
    # Each viewport decodes the two real frames at the corresponding original instant.
    # Set explicit output time base after trimming; an input seek is an optimization only.
    pre=f"trim=start_pts={begin}:end_pts={end},setpts=PTS-STARTPTS,settb=expr={out_tb}"
    if layout=="erp-tb":
        pre+=",crop=iw:ih/2:0:0"
    pre+=(f",v360=input=equirect:output=flat:yaw={yaw}:pitch=0:roll=0:h_fov=108:v_fov=75.463"
          f":w={PROXY_WIDTH}:h={PROXY_HEIGHT}:interp=lanczos,setsar=1,format=yuv420p")
    color=[]
    for key,opt in (("color_range","-color_range"),("color_space","-colorspace"),
                    ("color_primaries","-color_primaries"),("color_transfer","-color_trc")):
        val=meta.get(key)
        if isinstance(val,str) and val not in {"unknown","unspecified","reserved"} and re.fullmatch(r"[a-zA-Z0-9_-]+",val):
            color.extend((opt,val))
    last=(wanted_end-wanted[-1])/out_tb
    if last.denominator!=1:
        raise ValueError("output review cannot express the last frame duration")
    packet_timing=rf"setts=duration=if(eq(N\,{len(wanted)-1})\,{last.numerator}\,DURATION)"
    media._run("ffmpeg",["-hide_banner","-nostdin","-v","error","-n",*_input_seek(path,begin,in_tb),
        "-map","0:v:0","-an","-sn","-dn","-filter_threads","2","-vf",pre,
        "-frames:v",str(len(wanted)),"-c:v","libx264","-threads","2","-preset","veryfast","-crf","19","-bf","0",
        "-pix_fmt","yuv420p","-fps_mode","passthrough","-enc_time_base",str(out_tb),
        "-video_track_timescale",str(out_tb.denominator),"-bsf:v",packet_timing,
        *color,"-map_metadata","-1","-movflags","+faststart",out],timeout=100)
    stream, frames, exact_end=media._probe(out)
    proxy_tb=Fraction(stream["time_base"])
    if ((stream.get("codec_name"),stream.get("width"),stream.get("height"),stream.get("pix_fmt"))!=
        ("h264",PROXY_WIDTH,PROXY_HEIGHT,"yuv420p") or [x["pts"]*proxy_tb for x in frames]!=wanted or
        not exact_end or frames[-1]["end_pts"]*proxy_tb!=wanted_end):
        raise ValueError("review viewport failed decoded frame or exact timing check")


def _poster(video,out):
    media._run("ffmpeg",["-hide_banner","-nostdin","-v","error","-n","-threads","2","-i",video,
                "-map","0:v:0","-frames:v","1","-an","-c:v","mjpeg","-threads","1","-q:v","3","-update","1",out],timeout=30)
    with out.open("rb") as f:
        if f.read(2)!=b"\xff\xd8":
            raise ValueError("poster did not decode")


def _safe_cache_path(cache,name):
    path=cache/name
    if os.path.lexists(path):
        media._without_links(path)
        if not path.is_file():
            raise ValueError("review cache entry is not a plain file")
    return path


def _cache_get(cache,proof_path,identity,expected_names):
    if not proof_path.is_file() or proof_path.stat().st_size>262144:
        return False
    try:
        record=json.loads(proof_path.read_text(encoding="utf8"))
        if record.get("schema")!=FORMAT or record.get("identity")!=identity:
            return False
        hashes=record["outputs"]
        if not isinstance(hashes,dict) or set(hashes)!=set(expected_names):
            return False
        return all(is_review_filename(name) and media._sha(_safe_cache_path(cache,name))==hashes[name]
                   for name in expected_names)
    except (KeyError,ValueError,OSError,TypeError):
        return False


def build_pair(original:Path, candidate:Path, index:dict, cache:Path, *, first_frame:int,
               last_frame:int, view:str="front", start_frame:int|None=None) -> dict:
    """Index-aligned original/candidate H.264 pair, selecting at most 4 seconds."""
    original,candidate=media._source(original),media._source(candidate)
    cache=Path(os.path.abspath(cache))
    media._without_links(cache)
    scoped=(cache.name=="07_Cache" or (cache.name=="node-review" and cache.parent.name=="07_Cache"))
    if not scoped or not cache.is_dir() or original.is_relative_to(cache) or candidate.is_relative_to(cache):
        raise ValueError("review output must stay in the project's 07_Cache")
    if view not in VIEWS:
        raise ValueError("unsupported viewport direction")
    if start_frame is None:
        start_frame=first_frame
    if type(start_frame) is not int or type(first_frame) is not int or type(last_frame) is not int or not first_frame<=start_frame<=last_frame:
        raise ValueError("requested seek is outside the node")
    info,frames,tb,proof,orig_meta,cand_meta,osig,csig=_input_proof(original,candidate,index,first_frame,last_frame)
    base=frames[start_frame-1]["pts"]
    last=0
    for f in frames[start_frame-1:last_frame]:
        if (f["end_pts"]-base)*tb>WINDOW_SECONDS:
            break
        last=f["index"]+1
    if last<start_frame:
        raise ValueError("first requested frame exceeds the bounded review window")
    win=frames[start_frame-1:last]
    end=win[-1]["end_pts"]
    want=[(x["pts"]-base)*tb for x in win]
    want_end=(end-base)*tb
    source_origin=proof["source"]["start_pts"]
    ctb=Fraction(cand_meta["time_base"])
    cb=(base-source_origin)*tb/ctb
    ce=(end-source_origin)*tb/ctb
    if cb.denominator!=1 or ce.denominator!=1:
        raise ValueError("candidate time base cannot represent the aligned source interval")
    yaw=VIEWS[view]
    identity={"original_sha":info["sha256"],"candidate_sha":proof["sha256"],
              "startFrame":start_frame,"endFrame":last,"view":view,"windowFormat":FORMAT}
    key=hashlib.sha256(json.dumps(identity,sort_keys=True,separators=(",",":")).encode()).hexdigest()[:20]
    media_names={role:f"node-review-{key}-{role}.mp4" for role in ("source","review")}
    poster_names={role:f"node-review-{key}-{role}.jpg" for role in ("source","review")}
    response={"sourceFile":media_names["source"],"reviewFile":media_names["review"],
              "sourcePoster":poster_names["source"],"reviewPoster":poster_names["review"],
              "startFrame":start_frame,"endFrame":last,"firstFrame":first_frame,"lastFrame":last_frame,
              "timeBase":str(tb),"startPts":base,"endPts":end,"frameCount":len(win),
              "framePts":[f["pts"] for f in win],"candidateWidth":cand_meta["width"],"candidateHeight":cand_meta["height"],
              "sourceWidth":orig_meta["width"],"sourceHeight":orig_meta["height"],"view":view,"viewYaw":yaw,
              "layout":info["layout"],"projection":"equirectangular-to-rectilinear",
              "eye":"top-left-eye" if info["layout"]=="erp-tb" else "mono",
              "proxyWidth":PROXY_WIDTH,"proxyHeight":PROXY_HEIGHT,
              "note":"960x540 silent single-eye viewport review; not a stereo playback or a master."}
    out_names=[*media_names.values(),*poster_names.values()]
    with LOCK:
        proof_path=_safe_cache_path(cache,f"node-review-{key}-proof.json")
        if _cache_get(cache,proof_path,identity,out_names):
            if media._stat_signature(original)!=osig or media._stat_signature(candidate)!=csig:
                raise RuntimeError("source or candidate changed while retrieving node review")
            return response
        with tempfile.TemporaryDirectory(dir=cache,prefix=".node-review-") as temp:
            td=Path(temp)
            for role,path,meta,a,b,in_tb in (("source",original,orig_meta,base,end,tb),
                                           ("review",candidate,cand_meta,cb.numerator,ce.numerator,ctb)):
                _one(path,td/media_names[role],meta=meta,layout=info["layout"],yaw=yaw,begin=a,end=b,
                     in_tb=in_tb,out_tb=tb,wanted=want,wanted_end=want_end)
                _poster(td/media_names[role],td/poster_names[role])
            if media._stat_signature(original)!=osig or media._stat_signature(candidate)!=csig:
                raise RuntimeError("source or candidate changed while preparing node review")
            hashes={n:media._sha(td/n) for n in out_names}
            for n in out_names:
                os.replace(td/n,_safe_cache_path(cache,n))
            media._atomic_json({"schema":FORMAT,"identity":identity,"outputs":hashes,"response":response},proof_path)
    return response
