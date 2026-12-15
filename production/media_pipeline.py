"""Deterministic evidence ingest and non-destructive equirectangular master derivatives.

The scene detector observes decoded image changes. It is not a vision model.
The renderer preserves the declared projection/layout; it never invents surround imagery.
All frame numbers used by this API are zero-based, both endpoints inclusive.
"""
from __future__ import annotations

from fractions import Fraction
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import tempfile

FFBIN = Path(os.environ.get("RESCENE_FFMPEG_DIR",str(Path(__file__).resolve().parents[1]/"tools"/"ffmpeg"/"bin")))
LAYOUTS = {"unknown", "planar", "erp-mono", "erp-tb"}
RESOLUTIONS = (960, 1920, 3840, 5760, 7680)
MAX_FRAMES = 500_000
MAX_RENDER_SECONDS = 30
MEDIA_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def find_tool(name: str) -> str:
    if name not in {"ffprobe", "ffmpeg"}:
        raise ValueError("unsupported tool")
    production = Path(__file__).resolve().parent
    for root in (production/"tools"/"ffmpeg"/"bin", production.parent/"tools"/"ffmpeg"/"bin", FFBIN):
        installed=root/(name+".exe")
        if installed.is_file():return str(installed)
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"{name} is missing; install the Studio media dependency")
    return found


def _run(name, args, *, timeout):
    cmd = [find_tool(name), *map(str, args)]
    try:
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=timeout,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"{name} timed out; no finished output committed") from e
    if result.returncode:
        tail = result.stderr.decode("utf-8", "replace")[-1100:].strip()
        raise RuntimeError(f"{name} rejected the requested media operation: {tail}")
    return result.stdout, result.stderr


def _without_links(path: Path):
    for p in (path, *path.parents):
        st = p.lstat()
        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & REPARSE_POINT:
            raise ValueError("linked/reparse media or directories are not accepted")


def _source(source) -> Path:
    path = Path(os.path.abspath(source))
    _without_links(path)
    if not path.is_file() or path.suffix.lower() not in MEDIA_SUFFIXES:
        raise ValueError("choose a real supported media file")
    return path


def _output(output, suffix, *, replace=False) -> Path:
    path = Path(os.path.abspath(output))
    if path.suffix.lower() not in suffix or not path.parent.is_dir():
        raise ValueError("invalid output filename or missing workspace directory")
    _without_links(path.parent)
    if os.path.lexists(path):
        if not replace:
            raise FileExistsError(f"output already exists: {path.name}")
        _without_links(path)
        if not path.is_file():
            raise ValueError("index path cannot be replaced")
    return path


@lru_cache(maxsize=32)
def _digest(path:Path, signature):
    with path.open("rb") as handle:
        digest=hashlib.file_digest(handle,"sha256").hexdigest()
    if _stat_signature(path)!=signature:
        raise RuntimeError("file changed during hashing")
    return digest


def _sha(path):
    return _digest(path,_stat_signature(path))


def _stat_signature(p):
    s = p.stat()
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _atomic_json(data: dict, dest: Path):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=dest.parent,
                                     delete=False, prefix=".studio-", suffix=".json") as w:
        tmp = Path(w.name)
        try:
            json.dump(data, w, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            w.write("\n")
            w.flush()
            os.fsync(w.fileno())
        except BaseException:
            w.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def _probe(path: Path) -> tuple[dict, list[dict], bool]:
    raw, _ = _run("ffprobe", [
        "-v", "error", "-threads", "2", "-select_streams", "v:0",
        "-show_entries", ("stream=codec_name,profile,width,height,pix_fmt,time_base,start_pts,duration_ts,"
                          "avg_frame_rate,sample_aspect_ratio,color_range,color_space,color_primaries,color_transfer:"
                          "stream_disposition=attached_pic:stream_tags=stereo_mode:"
                          "frame=best_effort_timestamp,duration,pkt_duration,key_frame"),
        "-show_frames", "-of", "json", path
    ], timeout=360)
    doc = json.loads(raw)
    streams = doc.get("streams") or []
    if len(streams) != 1 or streams[0].get("disposition", {}).get("attached_pic"):
        raise ValueError("one primary non-cover video stream is required")
    stream = streams[0]
    tb = Fraction(stream["time_base"])
    if not 0 < tb <= 1 or tb.denominator > 2_000_000_000:
        raise ValueError("unsupported display time base")
    decoded = doc.get("frames") or []
    if not 0 < len(decoded) <= MAX_FRAMES:
        raise ValueError("video is empty or too long for this indexing run")
    frame_pts = [int(f["best_effort_timestamp"]) for f in decoded]
    if any(b <= a for a, b in zip(frame_pts, frame_pts[1:])):
        raise ValueError("source has duplicate or non-monotonic display timestamps")
    last_dur = int(decoded[-1].get("duration", decoded[-1].get("pkt_duration", 0)) or 0)
    last_end_origin = "frame_duration"
    if last_dur <= 0:
        try:
            end_reported = int(stream["start_pts"]) + int(stream["duration_ts"])
        except (KeyError, TypeError, ValueError):
            end_reported = 0
        last_dur = end_reported - frame_pts[-1]
        last_end_origin = "stream_duration"
    if last_dur <= 0:
        last_dur = frame_pts[-1] - frame_pts[-2] if len(frame_pts)>1 else 1
        last_end_origin = "estimated"
    frames = [{"index": i, "pts": pts, "end_pts": end, "key_frame": bool(f.get("key_frame"))}
              for i, (pts, end, f) in enumerate(zip(frame_pts, [*frame_pts[1:], frame_pts[-1]+last_dur], decoded))]
    return stream, frames, last_end_origin != "estimated"


def _valid_layout(layout, stream, *, required):
    if layout not in LAYOUTS or (required and layout not in {"erp-mono", "erp-tb"}):
        raise ValueError("explicit ERP mono or ERP top/bottom choice is required for 360 output")
    if layout not in {"erp-mono", "erp-tb"}:
        return
    w, h = int(stream["width"]), int(stream["height"])
    sar = stream.get("sample_aspect_ratio")
    if sar not in (None, "N/A", "0:1", "1:1"):
        raise ValueError("ERP input must use square pixels")
    if w % 4 or h % 2 or (layout == "erp-mono" and w != h*2) or (layout == "erp-tb" and (w != h or h % 4)):
        raise ValueError("geometry does not match the declared ERP layout")
    # The caller attests projection from trusted media provenance. Aspect ratio alone is never treated as proof.
    tag = str(stream.get("tags", {}).get("stereo_mode", "")).lower().replace("-", "_")
    if tag in {"left_right", "side_by_side", "right_left", "bottom_top"}:
        raise ValueError("source stereo metadata contradicts the supported ERP layouts")
    if tag == "top_bottom" and layout != "erp-tb":
        raise ValueError("source is tagged top/bottom but selected layout is mono")


def _scene_cuts(source, frames, stream, scene_seconds):
    """Scene score uses actual luminance changes; returns only exact frame matches."""
    tb = Fraction(stream["time_base"])
    if scene_seconds == 0:
        return [], {"method":"disabled", "coverage_seconds":0, "complete":False}
    _, logs = _run("ffmpeg", [
        "-hide_banner", "-nostdin", "-loglevel", "info", "-threads", "2", "-copyts",
        "-t", scene_seconds, "-i", source, "-map", "0:v:0", "-an", "-sn", "-dn",
        "-filter_threads", "2",
        "-vf", (r"scale=320:180:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                r"signalstats,metadata=mode=print:key=lavfi.signalstats.YAVG,select=gte(scene\,0.32),showinfo"),
        "-frames:v", "4000", "-f", "null", "-"
    ], timeout=min(720, max(45, int(scene_seconds)*3)))
    log = logs.decode("utf-8", "replace")
    m = re.search(r"config in time_base:\s*(\d+/\d+)", log)
    filter_tb = Fraction(m.group(1)) if m else tb
    positions = {f["pts"]:f["index"] for f in frames}
    out = []
    for raw in re.findall(r"\bn:\s*\d+\s+pts:\s*(-?\d+)", log):
        tick = int(raw)*filter_tb/tb
        if tick.denominator != 1 or tick.numerator not in positions:
            raise ValueError("scene evidence does not align to the source display clock")
        i = positions[tick.numerator]
        if i and (not out or i > out[-1]):
            out.append(i)
    # Mechanical evidence only, with values expressed in the analyzed pixel format's code range.
    match_count = 0
    last_sample = None
    for raw, value in re.findall(
            r"frame:\s*\d+\s+pts:\s*(-?\d+)[^\n]*\n[^\n]*lavfi\.signalstats\.YAVG=([0-9.]+)",log):
        tick=int(raw)*filter_tb/tb
        if tick.denominator==1 and tick.numerator in positions:
            i=positions[tick.numerator]
            x=float(value)
            if not math.isfinite(x) or not 0<=x<=65535:
                continue
            frames[i]["luma_mean_code_value"]=x
            match_count+=1
            last_sample=i
    coverage=float((frames[last_sample]["end_pts"]-frames[0]["pts"])*tb) if last_sample is not None else 0.0
    status = {"method":"ffmpeg_luminance_scene_score","threshold":0.32,"coverage_seconds":coverage,
              "analyzed_frames":match_count,
              "complete":match_count==len(frames) and len(out)<4000,
              "semantic_review":False}
    return out, status


def index_source(source: Path, output: Path, *, layout: str = "unknown", scene_seconds: int = 120) -> dict:
    """Decode actual video PTS + bounded scene cuts; atomically replace only the named index."""
    source, out = _source(source), _output(output, {".json"}, replace=True)
    if type(scene_seconds) is not int or not 0 <= scene_seconds <= 300:
        raise ValueError("scene_seconds must be an integer 0–300")
    before = _stat_signature(source)
    stream, frames, exact_end = _probe(source)
    _valid_layout(layout, stream, required=False)
    tc = Fraction(stream["time_base"])
    try:
        cuts, scene = _scene_cuts(source, frames, stream, scene_seconds)
    except RuntimeError:
        cuts, scene = [], {"method":"unavailable", "coverage_seconds":0, "complete":False, "semantic_review":False}
    # Unknown stretches get navigable index sections, never a fabricated detected cut.
    first = frames[0]["pts"]
    first_index = 0
    cut_set=set(cuts)
    tentative = set(cuts)
    for frame in frames:
        n=frame["index"]
        if n in cut_set or (n>first_index and
            ((frame["end_pts"]-first)*tc>MAX_RENDER_SECONDS or n-first_index>=1200)):
            tentative.add(n)
            first=frame["pts"]
            first_index=n
    starts = [0, *sorted(tentative)]
    segments = []
    for i, (a, stop) in enumerate(zip(starts, [*starts[1:],len(frames)]), 1):
        b = stop-1
        segments.append({"id": f"shot-{i:04d}", "title": f"Segment {i:04d}",
                         "start_frame":a, "end_frame":b, "start_pts":frames[a]["pts"],"end_pts":frames[b]["end_pts"],
                         "boundary":"source-start" if a == 0 else "observed-scene-cut" if a in cuts else "index-window",
                         "review_basis":"decoded-evidence-only"})
    sha = _sha(source)
    if before != _stat_signature(source):
        raise RuntimeError("media changed while indexing; no index published")
    info = {"schema":"rescene.source-index.v1",
            "source":{"name":source.name,"width":int(stream["width"]),"height":int(stream["height"]),
                      "codec":stream["codec_name"],"time_base":str(tc),"start_pts":frames[0]["pts"],
                      "duration_s":float((frames[-1]["end_pts"]-frames[0]["pts"])*tc),"frame_count":len(frames),
                      "sha256":sha,"layout":layout,"duration_end_exact":exact_end},
            "frames":frames,"segments":segments,"scene_analysis":scene}
    _atomic_json(info, out)
    return info


def _indexed_interval(source,index,start_frame,end_frame):
    if index.get("schema")!="rescene.source-index.v1":
        raise ValueError("source index schema has changed")
    info=index["source"]
    frames=index["frames"]
    if not (type(start_frame) is int and type(end_frame) is int and 0 <= start_frame <= end_frame < len(frames)):
        raise ValueError("frame range is outside the source index")
    if info.get("name")!=source.name or info.get("sha256")!=_sha(source):
        raise ValueError("source file changed after indexing or does not match the index")
    records=frames[start_frame:end_frame+1]
    for n,r in enumerate(records,start_frame):
        if r["index"]!=n or type(r["pts"]) is not int or type(r["end_pts"]) is not int or r["end_pts"]<=r["pts"]:
            raise ValueError("invalid indexed frame")
    if any(a["end_pts"]!=b["pts"] for a,b in zip(records,records[1:])):
        raise ValueError("source index has a gap or malformed frame")
    return info, records, Fraction(info["time_base"])


def _seek_args(source, info, a, tb):
    seek = (a - info["start_pts"])*tb - 2
    args = ["-threads","2","-copyts"]
    if seek > 0:
        args += ["-ss",f"{float(seek):.9f}","-noaccurate_seek"]
    return [*args,"-i",source]


def _exclusive_publish(tmp, dest):
    # Hard link publishes atomically without replacing an existing artifact.
    # Windows' native rename already refuses to replace a destination.
    if os.name == "nt":
        os.rename(tmp, dest)
    else:
        os.link(tmp, dest)


def extract_frame(source: Path, output: Path, index: dict, frame: int) -> dict:
    """Extract one actual small JPEG; assert filter-observed source display tick."""
    source, out = _source(source), _output(output,{".jpg",".jpeg"})
    signature = _stat_signature(source)
    info, records, tb = _indexed_interval(source,index,frame,frame)
    tick, stop = records[0]["pts"],records[0]["end_pts"]
    with tempfile.TemporaryDirectory(dir=out.parent,prefix=".studio-frame-") as folder:
        tmp=Path(folder)/"frame.jpg"
        _, notes = _run("ffmpeg",["-hide_banner","-nostdin","-loglevel","info","-n",
            *_seek_args(source,info,tick,tb),"-map","0:v:0","-an","-sn","-dn","-filter_threads","2",
            "-vf",f"trim=start_pts={tick}:end_pts={stop},scale=640:640:force_original_aspect_ratio=decrease:force_divisible_by=2,showinfo",
            "-frames:v","1","-c:v","mjpeg","-threads","1","-q:v","3","-update","1",tmp],timeout=60)
        log=notes.decode("utf8","replace")
        if [int(x) for x in re.findall(r"\bn:\s*\d+\s+pts:\s*(-?\d+)",log)] != [tick] or not tmp.is_file():
            raise ValueError("evidence JPEG did not decode the exact requested display frame")
        if _stat_signature(source)!=signature:
            raise RuntimeError("source changed during evidence extraction")
        _exclusive_publish(tmp,out)
    return {"name":out.name,"index":frame,"pts":tick,"time_base":str(tb),"sha256":_sha(out),"kind":"decoded-frame-evidence"}


def derive_360(source: Path, output: Path, index: dict, *, start_frame: int, end_frame: int,
               layout: str, resolution: int, yaw: int = 0, brightness: float = 0.0,
               contrast: float = 1.0, saturation: float = 1.0) -> dict:
    """Create a new full-surround HEVC candidate; no in-place overwrite or flat upconversion.

    The supplied layout must have already been explicitly declared during ingest.
    Output is a silent, zero-based shot version, not a final film or binocular QC result.
    """
    source, out = _source(source), _output(output,{".mp4"})
    evidence = _output(out.with_suffix(".provenance.json"),{".json"})
    if type(resolution) is not int or resolution not in RESOLUTIONS:
        raise ValueError("resolution must be an approved horizontal-width preset")
    if type(yaw) is not int or not -180 <= yaw <= 180:
        raise ValueError("yaw is an integer from -180 to +180 degrees")
    grade={"brightness":brightness,"contrast":contrast,"saturation":saturation}
    limits={"brightness":(-.10,.10),"contrast":(.85,1.15),"saturation":(.75,1.25)}
    for name,value in grade.items():
        lo,hi=limits[name]
        if type(value) not in (float,int) or not math.isfinite(value) or not lo<=value<=hi:
            raise ValueError(f"{name} is outside the approved native grade bounds")
    wants_grade=brightness!=0 or contrast!=1 or saturation!=1
    if wants_grade:
        # Keep the new candidate 10-bit. Limit the effect to conservative display-referred adjustments.
        middle="(minval+maxval)/2"
        y=f"clip((val-({middle}))*{contrast:.8f}+({middle})+{brightness:.8f}*(maxval-minval),minval,maxval)"
        c=f"clip((val-({middle}))*{saturation:.8f}+({middle}),minval,maxval)"
        grade_filter=f",format=yuv420p10le,lutyuv=y='{y}':u='{c}':v='{c}'"
    else:
        grade_filter=""
    signature = _stat_signature(source)
    info, records, tb = _indexed_interval(source,index,start_frame,end_frame)
    if info.get("layout")!=layout:
        raise ValueError("renderer layout differs from the explicitly declared source index")
    _valid_layout(layout,info,required=True)
    if end_frame == info["frame_count"]-1 and not info["duration_end_exact"]:
        raise ValueError("final source frame duration is unverified")
    a,b = records[0]["pts"],records[-1]["end_pts"]
    dur = float((b-a)*tb)
    if not 0 < dur <= MAX_RENDER_SECONDS or len(records)>1200:
        raise ValueError("native derivative window is limited to 30 seconds and 1200 frames")
    _without_links(out.parent)
    disk = shutil.disk_usage(out.parent)
    if disk.free < 512*1024**2:
        raise RuntimeError("at least 512 MiB is required on the project output disk")
    height = resolution//2 if layout=="erp-mono" else resolution
    eye_height = resolution//2
    prefix = f"trim=start_pts={a}:end_pts={b},setpts=PTS-STARTPTS"
    # When no rotation is requested, deterministic Lanczos resize avoids gratuitous spherical resampling.
    if yaw == 0:
        filt = f"{prefix},scale={resolution}:{height}:flags=lanczos,setsar=1{grade_filter}"
        fac = ["-map","0:v:0","-filter_threads","2","-vf",filt]
    else:
        eye=f"v360=input=equirect:output=equirect:yaw={yaw}:w={resolution}:h={eye_height}:interp=lanczos"
        if layout=="erp-mono":
            fac = ["-map","0:v:0","-filter_threads","2","-vf",f"{prefix},{eye},setsar=1{grade_filter}"]
        else:
            graph=(f"[0:v:0]{prefix},split=2[t0][b0];[t0]crop=iw:ih/2:0:0,{eye}[t];"
                   f"[b0]crop=iw:ih/2:0:ih/2,{eye}[bot];[t][bot]vstack,setsar=1{grade_filter}[v]")
            fac = ["-filter_complex_threads","2","-filter_complex",graph,"-map","[v]"]
    # Retain source color properties when supplied, rather than inventing HDR metadata.
    source_stream,_ = _run("ffprobe",["-v","error","-select_streams","v:0","-show_entries",
                            "stream=width,height,sample_aspect_ratio,color_range,color_space,color_primaries,color_transfer:stream_tags=stereo_mode",
                            "-of","json",source],timeout=20)
    stream=json.loads(source_stream)["streams"][0]
    _valid_layout(layout,stream,required=True)
    if wants_grade and stream.get('color_transfer') in {'smpte2084','arib-std-b67'}:
        raise ValueError('PQ/HLG source: conservative SDR grade is not applicable')
    color=[]
    for k,opt in (("color_range","-color_range"),("color_space","-colorspace"),
                  ("color_primaries","-color_primaries"),("color_transfer","-color_trc")):
        val=stream.get(k)
        if isinstance(val,str) and val not in {"unknown","unspecified","reserved"} and re.fullmatch(r"[a-zA-Z0-9_-]+",val):
            color += [opt,val]
    with tempfile.TemporaryDirectory(dir=out.parent,prefix=".studio-master-") as folder:
        tmp=Path(folder)/"candidate.mp4"
        proof=Path(folder)/"provenance.json"
        # No B-frame reorder: with 23.976/VFR, stts follows actual source PTS deltas
        # and the explicit last packet duration resolves one-tick muxer rounding.
        last_ticks=records[-1]["end_pts"]-records[-1]["pts"]
        packet_timing=rf"setts=duration=if(eq(N\,{len(records)-1})\,{last_ticks}\,DURATION)"
        _run("ffmpeg",["-hide_banner","-nostdin","-v","error","-n",*_seek_args(source,info,a,tb),*fac,
             "-an","-sn","-dn","-c:v","libx265","-pix_fmt","yuv420p10le","-preset","fast",
             "-x265-params","pools=2:frame-threads=2:repeat-headers=1:bframes=0","-crf","18","-threads","2",
             "-fps_mode","passthrough","-enc_time_base",str(tb),"-video_track_timescale",str(tb.denominator),
             "-bsf:v",packet_timing,*color,"-metadata","comment=ReScene ERP candidate; layout "+layout,
             "-tag:v","hvc1","-movflags","+faststart",tmp],timeout=900)
        encoded, frame_rows, out_end_exact = _probe(tmp)
        otb=Fraction(encoded["time_base"])
        if (encoded["width"],encoded["height"],encoded["codec_name"],encoded["pix_fmt"])!=(resolution,height,"hevc","yuv420p10le"):
            raise ValueError("new 360 file failed geometry or encoding verification")
        _valid_layout(layout,encoded,required=True)
        expected = [(r["pts"]-a)*tb for r in records]
        actual = [r["pts"]*otb for r in frame_rows]
        if actual != expected:
            raise ValueError("output display timestamps or frame count differ from the source; candidate quarantined")
        if _stat_signature(source)!=signature:
            raise RuntimeError("source changed during render; no candidate published")
        data={"schema":"rescene.360-candidate.v1","name":out.name,"kind":"equirectangular-shot-candidate",
              "source":{"name":source.name,"sha256":info["sha256"],"time_base":str(tb),
                        "start_frame":start_frame,"end_frame":end_frame,"start_pts":a,"end_pts":b},
              "target":{"width":resolution,"height":height,"projection":"equirectangular","layout":layout,
                        "eye_order":"top-left-eye/bottom-right-eye" if layout=="erp-tb" else None,
                        "layout_recorded_in":"provenance-and-container-comment",
                        "codec":"hevc","pix_fmt":"yuv420p10le","time_base":str(otb),"frame_count":len(frame_rows),
                        "yaw_degrees":yaw,"grade":grade,"audio":"not-included-shot-derivative",
                        "duration_s":float(frame_rows[-1]["end_pts"]*otb),
                        "final_frame_end_matches":out_end_exact and frame_rows[-1]["end_pts"]*otb==(b-a)*tb},
              "verification":{"operator_declared_erp":True,"exact_display_pts":True,"visual_qc":False,"headset_qc":False},
              "sha256":_sha(tmp)}
        if not data["target"]["final_frame_end_matches"]:
            raise ValueError("output final frame end differs from source; no candidate published")
        _atomic_json(data,proof)
        _exclusive_publish(proof,evidence)
        try:
            _exclusive_publish(tmp,out)
        except BaseException:
            evidence.unlink(missing_ok=True)
            raise
        return data
