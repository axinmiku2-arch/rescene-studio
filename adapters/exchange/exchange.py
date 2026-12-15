"""ReScene Studio local exchange. No network, devices, or implicit publishing."""
from __future__ import annotations
import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import math
import sys
import tempfile

SCHEMA = "rescene.studio-exchange.v1"
PICO = "rescene.native-pico-capture.v1"
PC = "roomvision.pc-stereo-preview.v1"
PANO = "roomvision.pano-keyframes.v1"
QUEST_NATIVE = "roomvision.raw-stereo-clip.v1"
RSCENE = "rescene.theatre-content.v1"
EXHIBITION = "rescene.exhibition-layout.v1"
MAX_META = 128 * 1024 * 1024
MAX_FILES = 20000
PORTABLE = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".exr",
            ".mp4", ".mov", ".mkv", ".avi", ".m4v", ".wav", ".aac", ".flac",
            ".ply", ".splat", ".spz", ".glb", ".gltf", ".obj", ".zip"}
REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)
WINDOWS_RESERVED = re.compile(r"^(?:CON|PRN|AUX|NUL|[CL]OM[1-9¹²³]|LPT[1-9¹²³])(?:[.]|$)", re.I)

@dataclass
class Layout:
    kind: str
    schema: str
    files: dict[str, Path]
    details: dict
    legacy_quest: bool = False

def no_links(path: Path) -> Path:
    for item in list(reversed(path.parents)) + [path]:
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & REPARSE:
            raise ValueError(f"Linked path is not allowed: {item}")
    return path

def safe_rel(name) -> str:
    if not isinstance(name, str) or not 1 <= len(name) <= 500:
        raise ValueError("Invalid file path in receipt")
    parts = name.split("/")
    if any(not p or p in (".", "..") or p[-1] in " ." or WINDOWS_RESERVED.match(p)
           or any(ord(c) < 32 or c in '\\:*?"<>|' for c in p) for p in parts):
        raise ValueError(f"Unsafe path: {name!r}")
    return str(PurePosixPath(name))

def regular(root: Path, name: str) -> Path:
    p = no_links(root.joinpath(*safe_rel(name).split("/")))
    info = p.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size <= 0:
        raise ValueError(f"Expected nonempty regular file: {name}")
    return p

def meta(path: Path):
    if path.stat().st_size > MAX_META:
        raise ValueError(f"Oversized metadata: {path.name}")
    with path.open(encoding="utf-8-sig") as f:
        data = json.load(f, parse_constant=reject_constant, object_pairs_hook=nodup)
    if not isinstance(data, dict):
        raise ValueError("Manifest must be a JSON object")
    return data

def reject_constant(value):
    raise ValueError(f"Non-finite JSON value: {value}")

def nodup(items):
    result = {}
    for key, val in items:
        if key in result:
            raise ValueError(f"Duplicate manifest key: {key}")
        result[key] = val
    return result

def require(test, reason):
    if not test:
        raise ValueError(reason)

def integer(n, lo, hi):
    return type(n) is int and lo <= n <= hi

def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for part in iter(lambda: f.read(1 << 20), b""):
            digest.update(part)
    return digest.hexdigest()

def jpeg(path: Path):
    with path.open("rb") as f:
        require(f.read(2) == b"\xff\xd8", f"Missing JPEG SOI: {path.name}")
        f.seek(-2, os.SEEK_END)
        require(f.read(2) == b"\xff\xd9", f"Missing JPEG EOI: {path.name}")

def mp4(path: Path):
    # A quick container-signature check, not a decode or compatibility test.
    with path.open("rb") as f:
        require(f.read(12)[4:8] == b"ftyp", f"Missing MP4 ftyp: {path.name}")

def pair_rows(path, count, size_limit=MAX_META):
    require(path.stat().st_size <= size_limit, "Pair index exceeds size limit")
    with path.open(encoding="utf-8-sig") as f:
        rows=[]
        for line in f:
            if line.strip():
                require(len(rows) < count, "More pair rows than declared")
                row=json.loads(line, parse_constant=reject_constant, object_pairs_hook=nodup)
                require(isinstance(row, dict), "Invalid pair row")
                rows.append(row)
    require(len(rows) == count, "Pair count does not match manifest")
    return rows

def quest_depth_members(root, receipt):
    """Strict allowlist for the optional native Quest still-depth attachment.
    Native camera time, OpenXR observation time, Unity arrival and disk time
    remain separate. Paths are derived from bounded IDs, never from user text.
    """
    root = Path(root)
    schema = receipt.get("native_depth_schema")
    names = ("environment_depth", "environment_depth_right")
    diag = "native_depth_diagnostics.json"
    if not schema:
        require(not any(receipt.get("native_"+s, 0) for s in ("left","right")) and
                not any(os.path.lexists(root/p) for p in [diag,*names,*(n+".jsonl" for n in names)]),
                "Undeclared native depth files or counts")
        return {}
    pano = receipt.get("schema") == "rescene.stereo-panorama-sources.v2"
    n = receipt.get("saved_pairs" if pano else "stereo_pairs")
    require(schema == "rescene.quest-depth.v1" and type(n) is int and n>=1 and (not pano or n<=1200) and
            (receipt.get("device")=="Quest" if pano else receipt.get("source")=="quest_stereo"),
            "Unsupported still-depth capture")
    files = {}
    def add(rel, limit):
        f=regular(root,rel)
        require(f.stat().st_size<=limit, "Oversize depth item")
        files[rel]=f
        return f
    report=meta(add(diag,65536))
    rgb=receipt.get("samples") if pano else pair_rows(regular(root,"trajectory.jsonl"),2*n,3+2*n*24578)
    require(type(rgb) is list and len(rgb)==(n if pano else 2*n), "Wrong RGB row count")
    by_pair={};byte_count=0
    for j, prefix in enumerate(names):
        side=("left","right")[j]
        count=receipt.get("native_"+side)
        require(integer(count,0,n) and report.get("written_"+side)==count, "Invalid depth count")
        idx=prefix+".jsonl"
        if not count:
            require(not os.path.lexists(root/idx) and not os.path.lexists(root/prefix),"Undeclared depth index")
            continue
        last=-1;last_ns=0;last_arrival=-1.
        limit=8<<20 if pano else 3+count*24578
        for row in pair_rows(add(idx,limit),count,limit):
            i=row.get("stereo_pair_id")
            require(integer(i,last+1,n-1),"Out-of-order depth index")
            last=i
            rel=f"{prefix}/{i:06d}.f32"
            if pano:
                e=rgb[i][side]
                camera=json.loads(e["calibration_json"],object_pairs_hook=nodup,parse_constant=reject_constant)
                require(integer(rgb[i].get("cell"),0,n-1) and camera.get("camera_timestamp_us")==e["stamp"],
                        "Panorama clock mismatch")
                frame=f"pair_{rgb[i]['cell']:03d}/{'LR'[j]}.jpg"
                require(e["file"]==frame,"Wrong panorama eye")
            else:
                camera=rgb[2*i+j]
                frame=f"images/frame_{i:06d}_{'LR'[j]}.jpg"
                require(camera.get("image")==frame,"Wrong scan eye")
            require((camera.get("camera_eye"),camera.get("stereo_pair_id"))==(side,i) and
                    (row.get("eye"),row.get("frame"),row.get("path"),row.get("rgb_timestamp_us"))==
                    (side,frame,rel,camera.get("camera_timestamp_us")), "Depth/RGB association mismatch")
            require(row.get("source")=="XR_META_environment_depth" and row.get("schema")=="dot.environment_depth.v1"
                    and row.get("time_basis")=="monotonic_arrival" and row.get("encoding")=="float32_le_z_m"
                    and row.get("coordinate_space")=="unity_tracking_meters" and row.get("invalid")=="zero"
                    and row.get("pixels")=="top_row_positive_y_axial_z" and row.get("exposure_synchronized") is False,
                    "Unknown depth format/provenance")
            def finite(x):return type(x) in (int,float) and math.isfinite(x)
            a,b,dt,signed=(row.get(k) for k in ("rgb_observed_monotonic_s","depth_observed_monotonic_s",
                                                "association_delta_ms","depth_minus_rgb_observed_ms"))
            require(all(finite(x) for x in (a,b,dt,signed,camera.get("rgb_observed_monotonic_s"))) and
                    a>=0 and b>last_arrival and abs(camera["rgb_observed_monotonic_s"]-a)<.001 and
                    0<=dt<=30 and abs(1000*(b-a)-signed)<.1 and abs(abs(signed)-dt)<.1, "Invalid depth arrival")
            last_arrival=b
            stamp=row.get("timestamp_ns")
            require((stamp==0 and type(stamp) is int and row.get("timestamp_source")=="not_provided") or
                    (integer(stamp,last_ns+1,2**63-1) and row.get("timestamp_source")=="xr_occlusion_frame_ns"),
                    "Invalid runtime timestamp or missing explicit fallback")
            last_ns=max(stamp,last_ns)
            require(integer(row.get("map_saved_unix_ms"),1,2**63-1),"Invalid write time")
            w,h=row.get("width"),row.get("height")
            require(integer(w,16,1024) and integer(h,16,1024) and integer(row.get("valid_pixels"),(w*h+24)//25,w*h),
                    "Invalid depth dimensions or validity")
            require(by_pair.setdefault(i,(stamp,b,w,h))==(stamp,b,w,h),"Depth eyes are not from the same observation")
            values=add(rel,4*w*h);byte_count+=4*w*h
            require(values.stat().st_size==4*w*h and file_hash(values)==row.get("sha256"),"Damaged depth map")
        members={p.name for p in (root/prefix).iterdir()}
        require(members=={v.name for k,v in files.items() if k.startswith(prefix+"/")},"Unindexed depth data")
    require(report.get("written_bytes")==byte_count and report.get("written_rgb_pairs_with_depth")==len(by_pair),
            "Inconsistent depth diagnostic counts")
    return files

def classify(source: Path) -> Layout:
    source=no_links(Path(os.path.abspath(source)))
    if source.is_file():
        require(source.suffix.lower() in PORTABLE, "Unsupported media extension")
        require(source.stat().st_size > 0, "Empty media")
        suffix=source.suffix.lower()
        if suffix in (".jpg", ".jpeg"):
            jpeg(source)
        elif suffix==".mp4":
            mp4(source)
        return Layout("media_file", "standalone", {safe_rel(source.name):source},
                      {"extension":suffix,"projection":"undeclared","stereo_layout":"undeclared"})
    require(source.is_dir() and not source.name.startswith("."), "Select a finalized capture or media directory")
    files = {}
    keys = set()
    def add(name, allowed=None, check=None):
        name = safe_rel(name)
        if allowed:
            require(re.fullmatch(allowed, name) is not None, f"Unexpected media path: {name}")
        require(name.casefold() not in keys and len(files) < MAX_FILES, f"Duplicate or excessive files: {name}")
        p=regular(source, name)
        if check:
            check(p)
        keys.add(name.casefold())
        files[name]=p
        return p

    receipt = "exchange.json" if (source/"exchange.json").exists() else (
        "exchange-receipt.json" if (source/"exchange-receipt.json").exists()
        and not any((source/leaf).exists() for leaf in ("manifest.json","capture.json")) else None
    )
    if receipt:
        d=meta(add(receipt))
        require(d.get("schema")==SCHEMA and d.get("state")=="complete", "Invalid exchange receipt")
        rows=d.get("files")
        require(isinstance(rows,list) and 0<len(rows)<MAX_FILES,"Invalid exchange file index")
        for item in rows:
            require(isinstance(item,dict),"Invalid exchange file record")
            name=safe_rel(item.get("path"))
            require(name.startswith("media/") if receipt=="exchange.json" else "/" not in name,
                    "Unexpected exchange payload location")
            p=add(name)
            require(type(item.get("bytes")) is int and p.stat().st_size==item["bytes"] and
                    file_hash(p)==item.get("sha256"),f"Media hash or size mismatch: {name}")
        details=d.get("asset")
        require(isinstance(details,dict),"Missing exchange asset summary")
        return Layout("studio_handoff",SCHEMA,files,details)

    if (source/"capture.json").exists():
        d=meta(add("capture.json"))
        if d.get("schema")=="rescene.stereo-panorama-sources.v2":
            try:
                if __package__: from .panorama_v2 import verify
                else: from panorama_v2 import verify
            except ModuleNotFoundError as exc:
                if exc.name!="PIL":raise
                # The Studio bootstrap runtime is standard-library only.
                # Run the very same full JPEG/hash verifier in the local image runtime.
                python=Path(os.environ.get("RESCENE_PANORAMA_PYTHON",__import__("sys").executable))
                require(python.is_absolute() and python.is_file(),"Missing local panorama verifier runtime")
                try:
                    process=subprocess.run([str(python),"-I","-X","utf8","-B",str(Path(__file__).with_name("panorama_v2.py")),str(source)],
                        stdin=subprocess.DEVNULL,capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=240,
                        creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
                except (OSError,subprocess.TimeoutExpired) as problem:raise ValueError("Unable to verify source JPEG package") from problem
                require(process.returncode==0 and len(process.stdout)<2048,"Invalid stereo panorama sources")
                verified=json.loads(process.stdout)
                require(verified.get("state")=="verified_pending_manual_transfer" and verified.get("pairs")==len(d["samples"]) and
                        verified.get("jpeg_images")==2*len(d["samples"]),"Incomplete panorama verification")
            else:verified=verify(source)
            for row in d["samples"]:
                base="pair_%03d/" % row["cell"]
                add(base+"pair.json",r"pair_[0-9]{3,4}/pair\.json")
                for side in ("left","right"):
                    add(row[side]["file"],r"pair_[0-9]{3,4}/[LR]\.jpg",check=jpeg)
            for name in quest_depth_members(source,d):add(name)
            return Layout("stereo_panorama_sources_v2",d["schema"],files,dict(
                pairs=verified["pairs"],images=verified["jpeg_images"],device=d["device"],
                projection="overlapping_source_views",stereo_layout="separate_original_eyes",
                queue_status="awaiting_stitch",source_status="source_set_saved_not_stitched",
                stitched=False,uploaded=False))
        require(d.get("schema")==PICO, "Unsupported PICO capture receipt")
        kind=d.get("kind")
        count=d.get("frames")
        require(integer(d.get("raw_eye_width"),1,16384) and integer(d.get("raw_eye_height"),1,16384),
                "Invalid PICO source dimensions")
        if kind=="video":
            require(d.get("status")=="complete" and d.get("media")=="stereo.mp4" and
                    d.get("stereo_layout")=="left_right" and integer(count,2,100000) and
                    integer(d.get("video_width"),2,32768) and integer(d.get("video_height"),2,16384) and
                    d["video_width"]%2==0, "PICO video was not finalized or dimensions invalid")
            add("stereo.mp4",check=mp4)
        elif kind in ("photo","panorama_sources"):
            panorama=kind=="panorama_sources"
            expected=d.get("expected_sectors") if panorama else 1
            if panorama:
                # Capture locks yaw columns x 3 pitch bands once when the scan starts.
                densities={24:"fast",36:"standard",60:"fine"}
                require(type(expected) is int and expected in densities,"Invalid PICO panorama grid")
                if "panorama_density" in d:
                    require(d["panorama_density"]==densities[expected],"PICO panorama density/grid mismatch")
            require(d.get("status")==("source_set_saved_not_stitched" if panorama else "complete") and
                    integer(count,2 if panorama else 1,expected) and
                    d.get("stereo_layout")=="separate_original_eyes" and d.get("image_encoding")=="jpeg",
                    "Invalid PICO photo/source receipt")
            samples=d.get("samples")
            require(isinstance(samples,list) and len(samples)==count,"PICO sample count mismatch")
            sectors=set()
            for n,s in enumerate(samples):
                require(isinstance(s,dict) and integer(s.get("left_sensor_tick"),1,2**63-1) and
                        integer(s.get("right_sensor_tick"),1,2**63-1),"Missing PICO sensor clock record")
                for side in ("left","right"):
                    name=s.get(side)
                    require(name==f"{side}_{n:03d}.jpg","Unexpected PICO sample name/order")
                    add(name,check=jpeg)
                if panorama:
                    sector=s.get("yaw_pitch_sector")
                    require(s.get("head_pose_valid") is True and integer(sector,0,expected-1) and sector not in sectors,
                            "PICO panorama pose/sector is missing or repeated")
                    sectors.add(sector)
            if panorama:
                require(type(d.get("filled_sectors")) is int and d["filled_sectors"]==len(sectors)==count,
                        "PICO panorama coverage does not match declared sectors")
        else:
            raise ValueError("Unsupported PICO capture kind")
        details=dict(frames=count,projection=d.get("projection") or "undeclared",
                           stereo_layout=d["stereo_layout"],source_status=d["status"],
                           raw_eye_width=d["raw_eye_width"],raw_eye_height=d["raw_eye_height"])
        if kind=="panorama_sources":
            details.update(expected_sectors=expected, filled_sectors=len(sectors), panorama_density=densities[expected])
        return Layout("pico_"+kind,PICO,files,details)

    d=meta(add("manifest.json"))
    sc=d.get("schema")
    if sc==RSCENE:
        return inspect_content(source,d,add,files)
    enc=d.get("image_encoding")
    if sc==PANO:
        frames=d.get("frames")
        require(isinstance(frames,list) and 2<=len(frames)<=5000,"Invalid panorama frame count")
        for frame in frames:
            require(isinstance(frame,dict),"Invalid panorama frame row")
            add(frame.get("image"),r"(?:[A-Za-z0-9_. -]+/)*[A-Za-z0-9_. -]+\.(?i:jpe?g|png)",
                jpeg if str(frame.get("image")).lower().endswith((".jpg",".jpeg")) else None)
        return Layout("panorama_sources",sc,files,dict(frames=len(frames),projection="source_views"))
    if sc==PC:
        require(d.get("state")=="complete","Legacy offline result was not finalized")
        if enc=="hevc_360_mono_mp4":
            require(d.get("projection")=="equirectangular" and d.get("stereo_layout")=="mono" and
                    type(d.get("duration_s")) in (float,int) and 0<d["duration_s"]<float("inf"),"Invalid mono ERP declaration")
            add("panorama.mp4",check=mp4)
            return Layout("rs_mono_360",sc,files,dict(projection="equirectangular",stereo_layout="mono"),True)
        if enc=="hevc_360_tb_mp4":
            require(d.get("projection")=="equirectangular" and d.get("stereo_layout")=="top_bottom",
                    "Invalid legacy 360 film geometry")
            add("stereo360.mp4",check=mp4)
            return Layout("legacy_quest_360",sc,files,
                          dict(projection="equirectangular",stereo_layout="top_bottom"),True)
        if enc=="original_mono_mp4":
            add("original.mp4",check=mp4)
            return Layout("legacy_quest_mono",sc,files,dict(projection="perspective"),True)
    raw_quest = sc==QUEST_NATIVE
    require(sc==PC or ((not sc or raw_quest) and enc in ("jpeg_stereo_photo","hevc_sbs_mp4")),
            "Unknown capture/output manifest")
    if raw_quest:
        require(d.get("state")=="complete" and d.get("fixture_still") is not True,
                "Quest capture was not finalized")
    count=d.get("pairs")
    require(integer(count,1,720 if sc==PC else 9999),"Invalid pair count")
    rows=pair_rows(add("pairs.jsonl"),count)
    if enc=="hevc_sbs_mp4":
        add("stereo.mp4",check=mp4)
        kind="stereo_video"
    else:
        require(enc in (None,"","jpeg_stereo_photo","rgba8_uncompressed_bottom_up"),"Unsupported legacy pair encoding")
        if enc=="jpeg_stereo_photo":
            require(count==1 and d.get("stereo_layout")=="separate_eyes","Malformed Quest stereo photo")
        for i,row in enumerate(rows):
            for eye in "LR":
                side=row.get(eye.lower())
                require(isinstance(side,dict),f"Missing eye {eye} in pair {i}")
                name=side.get("image")
                ext="rgba" if enc=="rgba8_uncompressed_bottom_up" else "jpg"
                require(name==f"images/frame_{i:06d}_{eye}.{ext}","Unexpected legacy frame path")
                p=add(name,check=jpeg if ext=="jpg" else None)
                if ext=="rgba":
                    w,h=side.get("width"),side.get("height")
                    require(integer(w,1,16384) and integer(h,1,16384) and p.stat().st_size==4*w*h,
                            "Invalid raw eye frame length")
        kind="stereo_photo" if enc=="jpeg_stereo_photo" else "stereo_frames"
    return Layout(kind,sc or "quest-native-receipt",files,
                  dict(pairs=count,projection=d.get("projection") or "undeclared",
                       stereo_layout=d.get("stereo_layout") or ("left_right" if kind=="stereo_video" else "separate_eyes")),sc==PC)

def describe(layout):
    primary = ("theatre/film.mp4" if layout.kind=="theatre_content_pack" else next((n for n in layout.files if Path(n).suffix.lower() in PORTABLE),None))
    if layout.kind=="stereo_panorama_sources_v2": primary=None
    return {"schema":layout.schema,"kind":layout.kind,"files":sorted(layout.files),"primary_media":primary,
            "file_count":len(layout.files),"bytes":sum(p.stat().st_size for p in layout.files.values()),
            "asset":layout.details,"legacy_quest_layout":layout.legacy_quest,"transferred":False}

def checked_copy(src, dst):
    before=src.stat()
    sha=hashlib.sha256()
    dst.parent.mkdir(parents=True,exist_ok=True)
    with src.open("rb") as fi, dst.open("xb") as fo:
        for block in iter(lambda: fi.read(1<<20),b""):
            fo.write(block)
            sha.update(block)
        fo.flush()
        os.fsync(fo.fileno())
    after=src.stat()
    size=dst.stat().st_size
    require((after.st_size,after.st_mtime_ns)==(before.st_size,before.st_mtime_ns)
            and size==before.st_size and file_hash(dst)==sha.hexdigest(),
            f"Source changed or copy verification failed: {src.name}")
    return {"bytes":size,"sha256":sha.hexdigest()}

def deliver(source, output, action, target="portable"):
    src=no_links(Path(os.path.abspath(source)))
    out=Path(os.path.abspath(output))
    safe_rel(out.name)
    require(out!=src and src not in out.parents,"Output must be outside input")
    require(not os.path.lexists(out),"Output already exists; not overwritten")
    no_links(out.parent)
    require(out.parent.is_dir(),"Output parent must already exist")
    layout=classify(src)
    require(layout.kind!="theatre_content_pack" or action=="import","This source is already a validated .rscene pack; use this package as is")
    if layout.kind=="studio_handoff" and src.is_dir() and (src/"exchange-receipt.json").exists():
        paths_without_receipt={k:v for k,v in layout.files.items() if k!="exchange-receipt.json"}
        layout=Layout(layout.details.get("kind","media_file"),
                      layout.details.get("source_schema","standalone"),paths_without_receipt,layout.details)
    require(layout.kind!="studio_handoff",
            "Use the payload in media/ to avoid wrapping an existing handoff again")
    require(shutil.disk_usage(out.parent).free>=sum(p.stat().st_size for p in layout.files.values())+2*1024*1024,
            "Insufficient disk space")
    staging=Path(tempfile.mkdtemp(prefix=".rescene-exchange-",dir=out.parent))
    paths=[]
    try:
        pico_media=action=="export" and target=="pico" and layout.schema==PC and layout.kind in ("rs_mono_360","legacy_quest_360","legacy_quest_mono")
        prefix="" if action=="import" or pico_media or (target=="quest" and layout.legacy_quest) else "media/"
        for name,p in sorted(layout.files.items()):
            rel=prefix+name
            paths.append({"path":rel,**checked_copy(p,staging/rel)})
        if layout.kind=="stereo_panorama_sources_v2":
            # Re-check staged bytes against their camera receipts (including concurrent source mutation).
            if __package__: from .panorama_v2 import verify
            else: from panorama_v2 import verify
            verify(staging/("media" if prefix else ""), allow_exchange_stage=True)
        quest_legacy=action=="export" and target=="quest" and layout.legacy_quest
        asset={**layout.details,"kind":layout.kind,"source_schema":layout.schema}
        result={"schema":SCHEMA,"state":"complete","operation":action,"target":target,
                "asset":asset,"files":paths,"transferred":False,
                "primary_media":next((x["path"] for x in paths
                                      if Path(x["path"]).suffix.lower() in PORTABLE),None),
                "target_status":("pico_private_media_layout_only" if pico_media else "legacy_quest_file_layout_only" if quest_legacy else
                                 "local_only_no_verified_receiver" if target!="portable" else "local_handoff")}
        if layout.kind=="stereo_panorama_sources_v2":result["primary_media"]=None
        receipt="exchange.json" if prefix else "exchange-receipt.json"
        with (staging/receipt).open("x",encoding="utf-8",newline="\n") as f:
            json.dump(result,f,ensure_ascii=False,allow_nan=False,indent=2)
            f.write("\n")
        require(not os.path.lexists(out),"Output appeared during copy")
        staging.rename(out)
        return {**result,"output":str(out)}
    finally:
        if staging.exists():
            shutil.rmtree(staging)

def verify_index(rows, add):
    require(isinstance(rows,list) and 1<=len(rows)<MAX_FILES,"Invalid content file index")
    for item in rows:
        require(isinstance(item,dict),"Invalid content file record")
        name=safe_rel(item.get("path"))
        require(name=="cover.png" or name.startswith(("theatre/","exhibition/","metadata/")),
                "Unexpected content path")
        p=add(name)
        require(type(item.get("bytes")) is int and p.stat().st_size==item["bytes"] and
                file_hash(p)==item.get("sha256"),f"Content hash or size mismatch: {name}")

LAYOUTS = {"mono","left_right","top_bottom"}
PROJECTIONS = {"perspective","equirectangular_180","equirectangular_360"}
EXHIBIT_TYPES = {
    "model":("models", {".fbx",".glb",".ply",".obj",".stl",".usd",".usdz"}),
    "gaussian":("gaussian-scenes", {".ply",".splat",".spz"}),
    "panorama":("panoramas", {".jpg",".jpeg",".png",".webp",".mp4"}),
    "media":("exhibits", {".jpg",".jpeg",".png",".webp",".mp4",".wav"}),
}
def png(path):
    with path.open("rb") as f:
        require(f.read(8)==b"\x89PNG\r\n\x1a\n",f"Missing PNG signature: {path.name}")

def media_dimensions(w,h,projection,layout):
    require(integer(w,2,32768) and integer(h,2,32768) and w%2==0 and h%2==0 and
            layout in LAYOUTS and projection in PROJECTIONS,"Invalid film dimensions or projection/layout")
    require(layout!="left_right" or w%4==0,"Film width is not divisible into two even eye frames")
    require(layout!="top_bottom" or h%4==0,"Film height is not divisible into two even eye frames")
    eye_w=w//2 if layout=="left_right" else w
    eye_h=h//2 if layout=="top_bottom" else h
    if projection=="equirectangular_360":
        require(eye_w==2*eye_h,"Declared 360 equirectangular projection requires 2:1 per eye")
    if projection=="equirectangular_180":
        require(eye_w==eye_h,"This profile supports only 1:1-per-eye equirectangular 180")
    return eye_w,eye_h

def media_probe(ffprobe, film, projection, layout):
    pp=no_links(Path(os.path.abspath(ffprobe)))
    require(pp.is_file(),"ffprobe must be an explicit local executable")
    result=subprocess.run([str(pp),"-v","error","-protocol_whitelist","file",
                           "-show_streams","-show_format","-of","json",str(film)],
                          capture_output=True,text=True,encoding="utf-8",errors="replace",
                          timeout=40,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    require(result.returncode==0,f"ffprobe could not inspect MP4: {result.stderr[:400]}")
    j=json.loads(result.stdout,parse_constant=reject_constant,object_pairs_hook=nodup)
    streams=j.get("streams",[])
    v=[x for x in streams if x.get("codec_type")=="video" and not x.get("disposition",{}).get("attached_pic")]
    require(len(v)==1 and v[0].get("codec_name") in ("h264","hevc"),"Expected one H.264/HEVC video track")
    container=str(j.get("format",{}).get("format_name",""))
    require("mp4" in container.split(","),"Expected MPEG-4 container")
    dur=float(j["format"]["duration"])
    require(math.isfinite(dur) and dur>0,"Missing or invalid clip duration")
    w,h=v[0].get("width"),v[0].get("height")
    ew,eh=media_dimensions(w,h,projection,layout)
    return dict(width=w,height=h,eye_width=ew,eye_height=eh,duration_s=dur,
                codec=v[0]["codec_name"],pixel_format=v[0].get("pix_fmt","unknown"),
                audio_tracks=sum(1 for x in streams if x.get("codec_type")=="audio"),
                projection=projection,stereo_layout=layout,projection_geometry_unverified=True)

def validate_exhibition(d, duration):
    require(d.get("schema")==EXHIBITION,"Unknown exhibition layout schema")
    entry=d.get("entry")
    require(isinstance(entry,str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}",entry) is not None,
            "Missing exhibition entry identifier")
    items=d.get("exhibits")
    require(isinstance(items,list) and 1<=len(items)<=256,"Exhibition requires between 1 and 256 exhibits")
    ids=set()
    paths=set()
    for item in items:
        require(isinstance(item,dict),"Malformed exhibit")
        ident=item.get("id")
        label=item.get("title")
        require(isinstance(ident,str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}",ident) is not None and ident not in ids,
                "Invalid or repeated exhibit identifier")
        require(isinstance(label,str) and 1<=len(label.strip())<=120,"Missing exhibit title")
        ids.add(ident)
        kind=item.get("kind")
        require(isinstance(kind,str) and kind in EXHIBIT_TYPES,"Unknown exhibit kind")
        prefix,suffixes=EXHIBIT_TYPES[kind]
        path=safe_rel(item.get("file"))
        require(path.startswith(prefix+"/") and Path(path).suffix.lower() in suffixes and path.casefold() not in paths,
                "Wrong exhibit asset folder/type or duplicated asset")
        paths.add(path.casefold())
        if "film_time_s" in item:
            t=item["film_time_s"]
            require(type(t) in (float,int) and 0<=t<=duration,"Exhibit time is outside film")
        if "position" in item:
            pos=item["position"]
            require(isinstance(pos,list) and len(pos)==3 and all(type(x) in (int,float) and -1e4<=x<=1e4 for x in pos),
                    "Invalid exhibit position")
    return [item["file"] for item in items]

def inspect_content(source,d,add,files):
    require(d.get("state")=="complete" and d.get("schema")==RSCENE,"Incomplete theatre content pack")
    film=d.get("film")
    require(isinstance(film,dict) and film.get("file")=="theatre/film.mp4","Missing theatre film")
    title=d.get("title")
    require(isinstance(title,str) and 1<=len(title.strip())<=120,"Missing film title")
    verify_index(d.get("files"),add)
    require("theatre/film.mp4" in files and "metadata/media-info.json" in files,
            "Incomplete theatre payload index")
    mp4(files["theatre/film.mp4"])
    projection,layout=film.get("projection"),film.get("stereo_layout")
    w,h=film.get("width"),film.get("height")
    media_dimensions(w,h,projection,layout)
    dur=film.get("duration_s")
    require(type(dur) in (float,int) and 0<dur<=604800,"Invalid runtime")
    if d.get("cover") is not None:
        require(d["cover"]=="cover.png" and "cover.png" in files,"Missing theatre cover")
        png(files["cover.png"])
    exhibits=0
    if d.get("exhibition") is not None:
        e=d["exhibition"]
        require(isinstance(e,dict) and e.get("layout")=="exhibition/layout.json" and
                "exhibition/layout.json" in files,"Missing exhibition layout")
        spec=meta(files["exhibition/layout.json"])
        assets=validate_exhibition(spec,dur)
        require(spec.get("entry")==e.get("entry"),"Exhibition entry mismatch")
        require(all(("exhibition/"+n) in files for n in assets),"Missing exhibit media")
        exhibits=len(assets)
    return Layout("theatre_content_pack",RSCENE,files,
                  dict(projection=projection,stereo_layout=layout,duration_s=dur,exhibits=exhibits,
                       target_status="local_only_no_verified_receiver"))

def content_pack(film, output, ffprobe, title, projection, layout, cover=None,
                 exhibition_layout=None, subtitles=(), audio=(), credits=None):
    title=title.strip()
    require(1<=len(title)<=120,"Add a title between 1 and 120 characters")
    film=no_links(Path(os.path.abspath(film)))
    out=Path(os.path.abspath(output))
    require(out.suffix.lower()==".rscene","Output directory must have a .rscene suffix")
    safe_rel(out.name)
    require(not os.path.lexists(out),"Output already exists; not overwritten")
    no_links(out.parent)
    require(out.parent.is_dir(),"Output parent must already exist")
    require(film.is_file() and film.suffix.lower()==".mp4","Select an existing local MP4")
    mp4(film)
    info=media_probe(ffprobe,film,projection,layout)
    assets={"theatre/film.mp4":film}
    seen=set(assets)
    def add(name, path, extensions):
        path=no_links(Path(os.path.abspath(path)))
        name=safe_rel(name)
        require(path.is_file() and path.stat().st_size>0 and path.suffix.lower() in extensions,
                f"Missing or unsupported asset: {name}")
        require(name.casefold() not in seen,f"Repeated package file: {name}")
        seen.add(name.casefold()); assets[name]=path

    if cover:
        add("cover.png",cover,{".png"}); png(assets["cover.png"])
    for path in subtitles:
        add("theatre/subtitles/"+path.name,path,{".srt",".vtt",".ass"})
    for path in audio:
        add("theatre/audio/"+path.name,path,{".wav",".aac",".flac",".mp3",".m4a"})
    if credits:
        add("metadata/credits.json",credits,{".json"})
        meta(assets["metadata/credits.json"])
    exhibition=None
    if exhibition_layout:
        ex=no_links(Path(os.path.abspath(exhibition_layout)))
        add("exhibition/layout.json",ex,{".json"})
        doc=meta(ex)
        for name in validate_exhibition(doc,info["duration_s"]):
            add("exhibition/"+name,regular(ex.parent,name),set.union(*(t[1] for t in EXHIBIT_TYPES.values())))
        exhibition={"layout":"exhibition/layout.json","entry":doc["entry"]}
    require(shutil.disk_usage(out.parent).free>=sum(p.stat().st_size for p in assets.values())+2*1024*1024,
            "Insufficient disk space")
    staging=Path(tempfile.mkdtemp(prefix=".rescene-theatre-",dir=out.parent))
    try:
        rows=[]
        for name,path in sorted(assets.items()):
            rows.append({"path":name,**checked_copy(path,staging/name)})
        media=staging/"metadata/media-info.json"
        media.parent.mkdir(exist_ok=True)
        with media.open("x",encoding="utf-8",newline="\n") as f:
            json.dump(info,f,ensure_ascii=False,allow_nan=False,indent=2)
        rows.append({"path":"metadata/media-info.json","bytes":media.stat().st_size,"sha256":file_hash(media)})
        payload={"schema":RSCENE,"state":"complete","title":title,
                 "film":{"file":"theatre/film.mp4",**info},"cover":"cover.png" if cover else None,
                 "exhibition":exhibition,"files":rows,
                 "compatibility":{"receiver":"not_verified","device_delivery":"not_performed"}}
        with (staging/"manifest.json").open("x",encoding="utf-8",newline="\n") as f:
            json.dump(payload,f,ensure_ascii=False,allow_nan=False,indent=2)
        require(not os.path.lexists(out),"Output appeared during copy")
        staging.rename(out)
        return {**payload,"output":str(out),"primary_media":"theatre/film.mp4",
                "target_status":"local_only_no_verified_receiver","transferred":False}
    finally:
        if staging.exists():
            shutil.rmtree(staging)

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    cmds=parser.add_subparsers(dest="action",required=True)
    for name in ("inspect","import","export"):
        sub=cmds.add_parser(name)
        sub.add_argument("--input",required=True,type=Path)
        if name!="inspect":
            sub.add_argument("--output",required=True,type=Path)
        if name=="export":
            sub.add_argument("--target",choices=("portable","pico","quest"),default="portable")
    pack=cmds.add_parser("package",help="Create a local .rscene theatre/exhibition directory")
    for name in ("film","output","ffprobe"):
        pack.add_argument("--"+name,required=True,type=Path)
    pack.add_argument("--title",required=True)
    pack.add_argument("--projection",choices=sorted(PROJECTIONS),required=True)
    pack.add_argument("--layout",choices=sorted(LAYOUTS),required=True)
    for name in ("cover","exhibition-layout","credits"):
        pack.add_argument("--"+name,type=Path)
    for name in ("subtitle","audio"):
        pack.add_argument("--"+name,type=Path,action="append",default=[])
    a=parser.parse_args(argv)
    try:
        if a.action=="package":
            info=content_pack(a.film,a.output,a.ffprobe,a.title,a.projection,a.layout,a.cover,
                              a.exhibition_layout,a.subtitle,a.audio,a.credits)
        elif a.action=="inspect":
            info=describe(classify(a.input))
        else:
            info=deliver(a.input,a.output,a.action,getattr(a,"target","portable"))
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError) as exc:
        print(json.dumps({"ok":False,"error":str(exc)},ensure_ascii=True))
        return 1
    print(json.dumps({"ok":True,**info},ensure_ascii=True))
    return 0

if __name__=="__main__":
    raise SystemExit(main())
