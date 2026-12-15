"""ReScene Studio processing for a selected, committed native headset capture."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import zipfile

STUDIO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(STUDIO))
from adapters.exchange import exchange
from mediaflow import gaussian

MAX_ARCHIVE = 1024 ** 3
MAX_MEMBERS = 512
RESULT_SCHEMA = "rescene.studio.return.v1"
FILE_LEAF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
PHOTO_KINDS = {"pico_photo", "stereo_photo"}
VIDEO_KINDS = {"pico_video", "stereo_video"}
FFMPEG = Path(os.environ.get("RESCENE_FFMPEG") or shutil.which("ffmpeg") or "ffmpeg")
OPENCV_PYTHON = Path(os.environ.get("RESCENE_ALGORITHM_PYTHON",__import__("sys").executable))


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def plain_command(argv, timeout=160):
    try:
        p = subprocess.run(list(map(str, argv)), stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Studio 媒体处理超时。") from exc
    if p.returncode:
        raise ValueError("Studio 不能解码或处理这份媒体；原始采集已保留。")
    return p.stdout


def ffmpeg_paths():
    supplied = os.environ.get("RESCENE_HEADSET_FFMPEG") or os.environ.get("RESCENE_STEREO_FFMPEG")
    ffmpeg = Path(supplied) if supplied else FFMPEG if FFMPEG.exists() else Path(shutil.which("ffmpeg") or "ffmpeg")
    ffprobe = ffmpeg.with_name("ffprobe" + ffmpeg.suffix)
    if not ffmpeg.is_file() or not ffprobe.is_file():
        raise ValueError("Studio 缺少本地 FFmpeg/FFprobe。")
    return ffmpeg, ffprobe


def probe(ffprobe, path):
    result = json.loads(plain_command([ffprobe, "-v", "error", "-show_entries",
                                      "stream=codec_type,codec_name,width,height,duration,nb_frames:format=duration",
                                      "-of", "json", path]))
    videos = [x for x in result.get("streams", []) if x.get("codec_type") == "video"]
    if len(videos) != 1:
        raise ValueError("采集包必须包含一个视频或一张对应眼的照片。")
    video = videos[0]
    w, h = video.get("width"), video.get("height")
    if type(w) is not int or type(h) is not int or not 16 <= w <= 8192 or not 16 <= h <= 4320:
        raise ValueError("采集尺寸超出支持范围。")
    return video, result


def media_length(video, result):
    try:
        seconds = float(video.get("duration") or result.get("format", {}).get("duration"))
    except (TypeError, ValueError) as exc:
        raise ValueError("视频没有可验证的持续时间。") from exc
    if not math.isfinite(seconds) or not 0 < seconds <= 1800:
        raise ValueError("视频持续时间超出支持范围。")
    return seconds


def extract_capture(archive, dst, member_limit=MAX_MEMBERS):
    """Use only explicit relative file members; do not use ZipFile.extractall."""
    verify = set()
    leaves = set()
    parents = set()
    count = total = 0
    with zipfile.ZipFile(archive) as source:
        if not 1 <= len(source.infolist()) <= member_limit:
            raise ValueError("采集包文件数超出范围。")
        for item in source.infolist():
            if item.orig_filename != item.filename or item.flag_bits & 1 or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ValueError("不支持该采集包的 ZIP 条目。")
            pieces = item.filename.rstrip("/").split("/")
            if len(pieces) > 4 or not all(FILE_LEAF.fullmatch(p) and not p.endswith(".") for p in pieces):
                raise ValueError("采集包含不安全路径。")
            rel = exchange.safe_rel("/".join(pieces))
            key = tuple(p.casefold() for p in pieces)
            if key in verify or stat.S_ISLNK(item.external_attr >> 16):
                raise ValueError("采集包有重复或链接条目。")
            verify.add(key)
            parents.update(key[:i] for i in range(1, len(key)))
            if item.is_dir():
                continue
            leaves.add(key)
            count += 1
            total += item.file_size
            if not item.file_size or total > MAX_ARCHIVE or item.file_size > MAX_ARCHIVE:
                raise ValueError("采集包文件为空或解包体积超限。")
        if not count or leaves & parents:
            raise ValueError("采集包文件布局无效。")
        if shutil.disk_usage(dst.parent).free < 2 * total + 128 * 2**20:
            raise ValueError("PC 工作盘空间不足。")
        dst.mkdir()
        for item in source.infolist():
            if item.is_dir():
                continue
            path = dst.joinpath(*item.filename.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            with source.open(item) as src, path.open("xb") as f:
                shutil.copyfileobj(src, f, 1024**2)
            if path.stat().st_size != item.file_size:
                raise ValueError("采集包解包长度不匹配。")


def read_capture_pair(source, layout):
    if layout.kind == "pico_photo":
        return layout.files["left_000.jpg"], layout.files["right_000.jpg"]
    return layout.files["images/frame_000000_L.jpg"], layout.files["images/frame_000000_R.jpg"]


def try_rectification(left,right,idx,out):
    python=Path(os.environ.get("RESCENE_STEREO_RECTIFY_PYTHON")) if os.environ.get("RESCENE_STEREO_RECTIFY_PYTHON") else OPENCV_PYTHON
    if not python.is_file():
        return None
    with tempfile.TemporaryDirectory(prefix=".rectification-",dir=out) as tmp:
        tmp=Path(tmp)
        helper=Path(__file__).with_name("headset_rectify.py")
        try:
            evidence=json.loads(plain_command([python,"-B","-X","utf8",helper,left,right,idx,tmp],timeout=30))
        except (OSError,ValueError):
            return None
        note=out/"rectification.json"
        note.write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding="utf-8")
        if evidence.get("verified") is not True or not all((tmp/(eye+".jpg")).is_file() for eye in ("left","right")):
            return None
        for eye in ("left","right"):
            (tmp/(eye+".jpg")).rename(out/(eye+".jpg"))
        return evidence


def photo(source, layout, output):
    left, right = read_capture_pair(source, layout)
    ffmpeg, ffprobe = ffmpeg_paths()
    a, b = (probe(ffprobe, p)[0] for p in (left, right))
    size = (a["width"], a["height"])
    if size != (b["width"], b["height"]) or any(v["codec_name"] != "mjpeg" for v in (a, b)):
        raise ValueError("左右眼原始 JPEG 尺寸或格式不一致。")
    if layout.kind=="pico_photo" and size!=(layout.details["raw_eye_width"],layout.details["raw_eye_height"]):
        raise ValueError("双目照片实际尺寸与 PICO 收据不一致。")
    if layout.kind=="stereo_photo" and layout.schema==exchange.QUEST_NATIVE:
        row=exchange.pair_rows(layout.files["pairs.jsonl"],1)[0]
        native_eyes(row,0,*size)
        if min(size)>=256 and try_rectification(left,right,layout.files["pairs.jsonl"],output):
            for eye in ("left","right"):
                v,_=probe(ffprobe,output/(eye+".jpg"))
                if (v["width"],v["height"])!=size:
                    raise ValueError("几何校正后的左右眼尺寸不一致。")
            return {"layout":"separate_left_right", "calibrated":True, "width":size[0], "height":size[1]}, ("left.jpg", "right.jpg")
    # Identical conservative spatial restoration for both true camera images.
    # No mono-depth synthesis, reprojected eye or unstated camera alignment.
    for image, leaf in ((left, "left.jpg"), (right, "right.jpg")):
        path = output / leaf
        plain_command([ffmpeg, "-hide_banner", "-loglevel", "error", "-xerror", "-nostdin", "-n",
                       "-threads", "2", "-noautorotate", "-i", image, "-map", "0:v:0",
                       "-filter_threads", "2", "-vf", "hqdn3d=0.8:0.6:0:0,unsharp=5:5:0.15:5:5:0",
                       "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "2", "-update", "1", path])
        v, _ = probe(ffprobe, path)
        if (v["width"], v["height"]) != size:
            raise ValueError("照片处理意外改变了左右眼几何。")
    return {"layout":"separate_left_right", "calibrated":False, "width":size[0], "height":size[1]}, ("left.jpg", "right.jpg")


def video(layout, output):
    ffmpeg, ffprobe = ffmpeg_paths()
    source = layout.files["stereo.mp4"]
    v, summary = probe(ffprobe, source)
    length = media_length(v, summary)
    if v.get("codec_name") not in ("hevc", "h264") or v["width"] % 2:
        raise ValueError("双目视频必须是左右并排的 HEVC/H.264 MP4。")
    if layout.kind=="pico_video":
        d=exchange.meta(layout.files["capture.json"])
        if (d.get("video_width"),d.get("video_height"))!=(v["width"],v["height"]):
            raise ValueError("视频实际双目尺寸与 PICO 收据不一致。")
        reported=d["frames"]
    else:
        reported=layout.details["pairs"]
        if layout.schema==exchange.QUEST_NATIVE:
            if not exchange.integer(reported,2,9999):
                raise ValueError("实际双目录像至少需要两组图像。")
            rows=exchange.pair_rows(layout.files["pairs.jsonl"],reported)
            prev=(0,0)
            for i,row in enumerate(rows):
                times=native_eyes(row,i, None,None)
                if any(before>=after for before,after in zip(prev,times)):
                    raise ValueError("Quest 左右眼采集时间戳未按序记录。")
                prev=times
    try: n_frames=int(v.get("nb_frames",""))
    except ValueError: n_frames=None
    if n_frames is not None and reported!=n_frames:
        raise ValueError("双目 MP4 编码帧数与记录的双目采集对数不一致。")
    target = output / "stereo.mp4"
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-xerror", "-nostdin", "-n", "-i", source,
               "-map", "0:v:0", "-map", "0:a:0?", "-map_metadata", "-1", "-c", "copy", "-movflags", "+faststart"]
    if v["codec_name"] == "hevc":
        command.extend(["-tag:v", "hvc1"])
    plain_command([*command,target])
    returned, after = probe(ffprobe, target)
    if (returned.get("codec_name"), returned["width"], returned["height"], returned.get("nb_frames")) != (
            v.get("codec_name"), v["width"], v["height"], v.get("nb_frames")) or abs(media_length(returned, after)-length) > .02:
        raise ValueError("视频重封装改变了编码时间线或画面尺寸。")
    # Actual decode, separate from MP4 metadata parsing; preserve the camera streams exactly.
    plain_command([ffmpeg,"-hide_banner","-loglevel","error","-xerror","-nostdin","-threads","2",
                   "-i",target,"-map","0:v:0","-f","null","-"], timeout=900)
    return {"layout":"left_right_sbs", "calibrated":False, "width":v["width"]//2, "height":v["height"]}, ("stereo.mp4",)


def pico_scan(source):
    d = exchange.meta(exchange.regular(source,"capture.json"))
    if (d.get("schema") != exchange.PICO or d.get("kind") != "gaussian_sources"
            or d.get("status") != "source_set_saved_not_reconstructed" or d.get("projection") != "translated_source_views"
            or d.get("stereo_layout") != "separate_original_eyes" or d.get("image_encoding") != "jpeg"):
        raise ValueError("高斯任务需要已完成的平移采集，而不是全景旋转素材。")
    width,height=d.get("raw_eye_width"),d.get("raw_eye_height")
    if not all(exchange.integer(v,16,8192) for v in (width,height)):
        raise ValueError("采集尺寸无效。")
    frames = d.get("frames")
    samples = d.get("samples")
    if not isinstance(samples,list) or type(frames) is not int or frames<8 or len(samples) != frames:
        raise ValueError("高斯训练至少需要 8 个重叠的有效采集视角。")
    images = []
    clocks = (0,0)
    for i,s in enumerate(samples):
        if not isinstance(s,dict) or s.get("head_pose_valid") is not True:
            raise ValueError("高斯源帧缺少有效采集位置。")
        ts = tuple(s.get(f"{side}_sensor_tick") for side in ("left", "right"))
        if any(not exchange.integer(t,1,2**63-1) or t<=last for t,last in zip(ts,clocks)):
            raise ValueError("高斯源帧时间戳重复或无效。")
        clocks = ts
        for side in ("left", "right"):
            name=f"{side}_{i:03d}.jpg"
            if s.get(side)!=name:
                raise ValueError("高斯源帧命名与收据不一致。")
            path=exchange.regular(source,name)
            exchange.jpeg(path)
            if side == "left": images.append(path)
    return images


def vector(obj, keys, limit):
    if not isinstance(obj,dict) or not all(type(obj.get(k)) in (int,float) and math.isfinite(obj[k]) and abs(obj[k])<=limit for k in keys):
        raise ValueError("源帧标定或位姿值无效。")
    return tuple(obj[k] for k in keys)


def native_eyes(row, pair, w, h):
    ts=[]
    for side,eye in (("l","left"),("r","right")):
        e=row.get(side)
        if not isinstance(e,dict) or e.get("stereo_pair_id")!=pair or e.get("camera_eye")!=eye:
            raise ValueError("原生录制没有有序双目记录。")
        if w is not None and (e.get("width"),e.get("height"))!=(w,h):
            raise ValueError("照片实际尺寸与原生左右眼记录不一致。")
        t=e.get("camera_timestamp_us")
        if not exchange.integer(t,1,2**63-1):
            raise ValueError("原生录制缺少左右眼时间戳。")
        ts.append(t)
    if abs(ts[0]-ts[1])>9000 or row.get("skew_us")!=abs(ts[0]-ts[1]):
        raise ValueError("原生录制左右眼时间不同步。")
    return tuple(ts)


def quest_scan(source):
    """Keep the actual RoomLab stereo trajectory and both committed camera eyes."""
    d=exchange.meta(exchange.regular(source,"scan_meta.json"))
    if (d.get("schema_version")!=2 or d.get("source")!="quest_stereo" or d.get("scan_purpose")!="gaussian"
            or d.get("stop_reason")!="user_finish" or d.get("color_codec")!="jpeg"):
        raise ValueError("不是已完成的 Quest 高斯扫描。")
    count=d.get("stereo_pairs")
    w,h=d.get("rgb_width"),d.get("rgb_height")
    if type(count) is not int or count<8 or d.get("frame_count")!=2*count or not all(exchange.integer(v,16,1728) for v in (w,h)):
        raise ValueError("高斯训练需要至少 8 组有效双目视角。")
    movement=d.get("movement_m")
    if type(movement) not in (int,float) or not math.isfinite(movement) or not .175 <= movement <= 300:
        raise ValueError("高斯扫描的实际平移覆盖不足。")
    trajectory=exchange.regular(source,"trajectory.jsonl")
    rows=exchange.pair_rows(trajectory,2*count)
    images=[]
    stamps={"left":0,"right":0}
    last_left=0
    for i,row in enumerate(rows):
        pair=i//2
        eye,side=("left","L") if i%2==0 else ("right","R")
        name=row.get("image")
        if (name!=f"images/frame_{pair:06d}_{side}.jpg" or row.get("camera_eye")!=eye or row.get("stereo_pair_id")!=pair
                or row.get("width")!=w or row.get("height")!=h or row.get("scan_stage")!="walk"):
            raise ValueError("高斯扫描帧路径无效。")
        t=row.get("camera_timestamp_us")
        if not exchange.integer(t,1,2**63-1) or t<=stamps[eye]:
            raise ValueError("高斯扫描源帧经过重复或倒序时钟。")
        stamps[eye]=t
        if eye=="left": last_left=t
        elif abs(t-last_left)>9000:
            raise ValueError("高斯扫描左右眼不是同一时刻。")
        if min(vector(row.get("sensor_focal_length"),"xy",20000)) <= 0 or min(vector(row.get("sensor_resolution"),"xy",8000)) <= 0:
            raise ValueError("高斯扫描缺少光学数据。")
        vector(row.get("sensor_principal_point"),"xy",8000)
        vector(row.get("position_unity"),"xyz",300)
        q=vector(row.get("rotation_unity"),"xyzw",1.01)
        if not .97<=sum(a*a for a in q)<=1.03:
            raise ValueError("高斯扫描的旋转位姿不可信。")
        path=exchange.regular(source,name)
        exchange.jpeg(path)
        images.append(path)
    return images, trajectory


def committed_members(source, kind):
    source=exchange.no_links(Path(source).absolute())
    if not source.is_dir():
        raise ValueError("请选择已完成的采集文件夹。")
    if kind=="panorama":
        layout=exchange.classify(source)
        if layout.kind!="stereo_panorama_sources_v2":raise ValueError("需要完整的双目全景 v2 采集包")
        return sorted(layout.files.items())
    if kind in ("photo","video"):
        layout=exchange.classify(source)
        if layout.kind not in (PHOTO_KINDS if kind=="photo" else VIDEO_KINDS):
            raise ValueError("选择的处理类型与原始双目收据不一致。")
        return list(layout.files.items())
    if kind!="scan":
        raise ValueError("未知采集类型。")
    if (source/"capture.json").is_file():
        left=pico_scan(source)
        return [("capture.json",source/"capture.json"),*((p.name,p) for p in left),
                *((f"right_{i:03d}.jpg",exchange.regular(source,f"right_{i:03d}.jpg")) for i in range(len(left)))]
    pics,traj=quest_scan(source)
    extras=[(name,exchange.regular(source,name)) for name in
            ("scan_guide.json","depth_surface_points.json","scan_header.json","scan_pairs.jsonl") if (source/name).exists()]
    extras.extend(exchange.quest_depth_members(source,exchange.meta(exchange.regular(source,"scan_meta.json"))).items())
    return [("scan_meta.json",source/"scan_meta.json"),("trajectory.jsonl",traj),*extras,
            *((p.relative_to(source).as_posix(),p) for p in pics)]


def scan(source, output, progress, profile="fast",metric=False):
    if (source/"capture.json").is_file():
        images = pico_scan(source)
        trajectory=None  # Vendor pose is preserved in input; not a synchronized optical pose.
    else:
        images,trajectory = quest_scan(source)
    if len({sha(p) for p in images}) != len(images):
        raise ValueError("高斯扫描包含重复图像，请绕场景移动后再采集。")
    if trajectory:
        # Keep the committed native source whole, including sparse depth evidence.
        # A legacy headset gets RSGS1 even after the PC upgrade.
        result=gaussian.run("gaussian",[source],output,{"mode":"process","profile":profile},progress)
        proof=result["metrics"]
        if not proof.get("trainedThisRun"):raise ValueError("Quest 训练未完成")
        if metric:
            path=output/"metric.rgs"
            with path.open("rb") as f:head=f.read(64)
            if (len(head)!=64 or head[:8]!=b"RSGS2\0\0\0" or struct.unpack_from("<I",head,60)[0]!=1 or
                not 1<=struct.unpack_from("<I",head,8)[0]<=96000 or path.stat().st_size!=64+56*struct.unpack_from("<I",head,8)[0]):
                raise ValueError("无有效的 RSGS2 头显代理")
            return {"layout":"rgs2_metric","calibrated":True,"width":0,"height":0}, ("metric.rgs",)
        path=output/"preview.rgs"
        with path.open("rb") as f:head=f.read(12)
        if (head[:8]!=b"RSGS1\0\0\0" or path.stat().st_size!=12+56*struct.unpack_from("<I",head,8)[0]
            or not 1<=struct.unpack_from("<I",head,8)[0]<=36000):raise ValueError("RSGS1 校验未通过")
        return {"layout":"rgs","calibrated":False,"width":0,"height":0}, ("preview.rgs",)
    dataset=source.parent/"roomlab"
    (dataset/"images").mkdir(parents=True)
    for i, image in enumerate(images):
        name=image.name if trajectory else f"frame_{i:06d}.jpg"
        shutil.copyfile(image,dataset/"images"/name)
    if trajectory:
        shutil.copyfile(trajectory,dataset/"trajectory.jsonl")
    try:
        gaussian.run("gaussian",[dataset],output,{"mode":"process","profile":profile},progress)
    finally:
        shutil.rmtree(dataset)
    p=output/"preview.rgs"
    with p.open("rb") as f:
        h=f.read(12)
    if len(h)!=12 or h[:8]!=b"RSGS1\0\0\0":
        raise ValueError("Studio 没生成可回传的高斯预览。")
    count=struct.unpack("<I",h[8:12])[0]
    if not 1<=count<=36000 or p.stat().st_size!=12+count*56:
        raise ValueError("高斯预览尺寸无效。")
    return {"layout":"rgs", "calibrated":False, "width":0, "height":0}, ("preview.rgs",)


def process(job, kind, title, id_, progress, profile="fast"):
    output=job/"processed"
    output.mkdir()
    source=job/"source"
    extract_capture(job/"input.zip",source)
    progress(.1,"已校验头显采集包。")
    if kind == "scan":
        state=job/"job.json"
        metric=state.is_file() and json.loads(state.read_text("utf-8-sig")).get("metric_requested") is True
        meta, files = scan(source,output,progress,profile=profile,metric=metric)
    else:
        layout=exchange.classify(source)
        expected=PHOTO_KINDS if kind=="photo" else VIDEO_KINDS
        if layout.kind not in expected:
            raise ValueError("选择的处理类型与原始双目收据不一致。")
        meta,files=photo(source,layout,output) if kind=="photo" else video(layout,output)
    progress(.96,"正在校验并封装回传文件。")
    wire=lambda name:"preview.rgs" if name=="metric.rgs" else name
    items=[{"path":wire(name),"size":(output/name).stat().st_size,"sha256":sha(output/name)} for name in files]
    result={"schema":RESULT_SCHEMA,"id":id_,"kind":kind,"title":title,**meta,"files":items}
    data=json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",",":")).encode("utf-8")
    tmp=job/"result.partial"
    try:
        with zipfile.ZipFile(tmp,"x",compression=zipfile.ZIP_STORED) as z:
            z.writestr("result.json",data)
            for name in files: z.write(output/name,wire(name))
        tmp.rename(job/"result.zip")
    finally:
        tmp.unlink(missing_ok=True)
    return result
