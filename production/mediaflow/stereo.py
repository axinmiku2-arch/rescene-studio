"""Studio bindings for existing offline DA3 photo / VDA temporal video pipelines."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess

STUDIO = Path(__file__).resolve().parents[2]
ROOT = Path(os.environ.get("RESCENE_STEREO_ROOT",str(Path.home()/".rescene"/"stereo")))
DESKTOP = Path(os.environ.get("RESCENE_DESKTOP_STEREO_ROOT",str(Path.home()/".rescene"/"desktop-stereo")))
EXE = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".m4v", ".avi", ".webm"}
INFERENCE = (392, 504, 700, 896, 1008)
REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)
VDA_REV = "7231d0c6e260f54f103eba5005d01f6efa4f43db"
PREVIEW_LIMIT = 30


def installed(override, bundled, fallback):
    configured = os.environ.get(override)
    return Path(configured) if configured else bundled if bundled.exists() else fallback


def bindings(kind):
    adapter = STUDIO / "adapters" / "stereo"
    glue = STUDIO / "local-engines" / "stereo"
    python = installed("RESCENE_STEREO_PYTHON", adapter/"runtime"/"python"/"python.exe", DESKTOP/"python3"/"python.exe")
    d2s = installed("RESCENE_STEREO_D2S_ROOT", adapter/"engines"/"desktop2stereo-models", DESKTOP)
    ffmpeg = installed("RESCENE_STEREO_FFMPEG", adapter/"runtime"/"ffmpeg"/"bin"/"ffmpeg.exe", DESKTOP/"rtmp"/"ffmpeg"/"bin"/"ffmpeg.exe")
    required = [python, adapter/"stereo_jobs.py", ffmpeg, ffmpeg.with_name("ffprobe.exe")]
    weight = None
    if kind == "stereo-photo":
        base = installed("RESCENE_DA3_ROOT", adapter/"engines"/"photo-stereo-da3", ROOT/"photo-stereo-da3")
        entry = base/"photo_to_stereo.py"
        staged = glue/"photo-stereo-da3"/entry.name
        if (not os.environ.get("RESCENE_DA3_ROOT") and base == ROOT/"photo-stereo-da3" and staged.is_file()):
            entry = staged
        weight = base/"weights"/"DA3-GIANT-1.1"/"model.safetensors"
        required += [entry, base/"deployment.json", base/"source"/"src"/"depth_anything_3"/"api.py", weight.with_name("config.json")]
        weight_size = 5422814644
    elif kind == "stereo-video":
        base = installed("RESCENE_STEREO_VIDEO_ROOT", adapter/"engines"/"offline-stereo-lab", ROOT/"offline-stereo-lab")
        staged = glue/"offline-stereo-lab"
        if (not os.environ.get("RESCENE_STEREO_VIDEO_ROOT") and base == ROOT/"offline-stereo-lab" and (staged/"process-native-temporal-stereo.py").is_file()):
            base = staged
        weight = installed("RESCENE_VDA_BASE_CHECKPOINT", adapter/"models"/"video_depth_anything_vitb.pth",
                           d2s/"models"/"models--depth-anything--Video-Depth-Anything-Base"/"snapshots"/VDA_REV/"video_depth_anything_vitb.pth")
        required += [base/"process-native-temporal-stereo.py", base/"stereo-mask-temporal-ab.py",
                     base/"offline_stereo_baseline.py", base/"vda_min"/"video_depth_anything"/"video_depth.py"]
        weight_size = 458247082
    else:
        raise ValueError("Unknown stereo workflow.")
    absent = [x.name for x in required if not x.is_file()]
    if not weight.is_file() or weight.stat().st_size != weight_size:
        absent.append(weight.name)
    return python, adapter/"stereo_jobs.py", ffmpeg, absent


def capabilities(kind):
    _, _, _, missing = bindings(kind)
    if kind == "stereo-photo":
        detail = "本机 DA3 Giant 1.1。输出原尺寸双目 PNG、左右眼、深度图和遮挡掩码；启动时检查 CUDA 和显存。"
        options = [
            {"key":"inference","id":"inference","name":"inference","label":"深度推理尺寸","type":"select", "choices":list(INFERENCE),"default":504},
            {"key":"disparity","id":"disparity","name":"disparity","label":"视差强度（%）","type":"number","min":.15,"max":3,"step":.05,"default":1.2},
            {"key":"convergence","id":"convergence","name":"convergence","label":"会聚位置","type":"number","min":0,"max":1,"step":.05,"default":.35},
        ]
    else:
        detail = "本机 VDA Base 时序立体。每任务 2–3000 帧，宽高为偶数，单眼至多 850 万像素。视差固定；验证画面时间轴，正式导出直拷原音轨。长片请先分段。启动时检查显存和 NVENC。"
        options = [{"key":"previewSeconds","id":"previewSeconds","name":"previewSeconds","label":"仅试算开头（秒，0 为完整输入）","type":"number","min":0,"max":30,"step":.1,"default":0}]
    if missing:
        detail = "本机依赖缺失或无效：" + ", ".join(missing)
    return {"ready":not missing, "detail":detail, "options":options}


def no_link(path):
    path = Path(os.path.abspath(path))
    for node in (path, *path.parents):
        info = node.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & REPARSE:
            raise ValueError("Linked/reparse inputs and job directories are not supported.")
    return path


def number(options, name, default, minimum, maximum):
    val = options.get(name, default)
    if type(val) not in (int, float) or not math.isfinite(val) or not minimum <= val <= maximum:
        raise ValueError(f"Invalid {name}.")
    return val


def execute(cmd, timeout, role):
    env = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
               HF_HUB_DISABLE_TELEMETRY="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    try:
        p = subprocess.run(list(map(str, cmd)), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, encoding="utf-8", errors="replace", env=env, creationflags=EXE)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{role} timed out; no successful result was published.") from exc
    if p.returncode:
        # Return a concise, attributable failure without a local path or raw content.
        lines = p.stderr.lower().splitlines() + p.stdout.lower().splitlines()
        if any("out of memory" in s for s in lines):
            guard = "GPU or system memory was insufficient; try a smaller sample with the GPU idle."
        elif any("2\u20133000" in s or "3000 frames per job" in s for s in lines):
            guard = "Split or trim the source to 2–3000 frames."
        elif any("unexpected coded size" in s or "8.5 mp" in s for s in lines):
            guard = "Video dimensions must be even and within 8.5 MP per eye."
        elif any("unsupported" in s and "audio" in s for s in lines):
            guard = "The audio could not be copied into MP4 without changes."
        elif any("cuda runtime missing" in s for s in lines):
            guard = "Local model, engine, or CUDA runtime not usable."
        elif any("nvenc" in s for s in lines):
            guard = "The local HEVC NVENC encoder could not start or finish."
        else:
            guard = "The engine rejected the source, failed validation, or ran out of resources."
        raise RuntimeError(f"{role} failed (exit {p.returncode}). {guard}")
    return p.stdout


def gpu_memory_check(kind, options):
    binary = shutil.which("nvidia-smi")
    if not binary:
        return
    threshold = (max(7500, 7500+4*(options.get("inference",504)-504))
                 if kind=="stereo-photo" else 2800)
    try:
        data = subprocess.check_output([binary, "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                                       text=True, timeout=5, stderr=subprocess.DEVNULL, creationflags=EXE)
        values=[int(x.strip()) for x in data.splitlines() if x.strip().isdigit()]
    except (OSError, subprocess.SubprocessError):
        return
    if len(values)==1 and values[0]<threshold:
        raise RuntimeError(f"Insufficient free VRAM ({values[0]} MiB available; reserve at least {threshold} MiB for this profile). Retry with GPU idle.")


def artifact(file, role, label):
    return {"file":file,"role":role,"label":label}


def regular(dir_, name):
    p = no_link(dir_/name)
    if not p.is_file() or not p.stat().st_size:
        raise RuntimeError("Studio stereo output verification failed.")
    return p


def eye_size(values):
    if (not isinstance(values,list) or len(values)!=2 or any(type(x) is not int or x<=0 for x in values)):
        raise RuntimeError("Invalid engine output geometry.")
    return values


def transfer(path, destination):
    if os.path.lexists(destination):
        raise RuntimeError("Refusing to overwrite a published file.")
    path.rename(destination)


def publish_photo(ffmpeg, result, output):
    report_path = regular(result,"report.json")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    width,height = eye_size(report.get("per_eye"))
    if report.get("sbs") != [width*2,height] or not 0 <= report.get("hole_fraction",-1) <= 1:
        raise RuntimeError("Invalid DA3 stereo metadata.")
    source = regular(result,"Full-SBS.png")
    depth = regular(result,"depth16.png")
    mask = regular(result,"occlusion-mask.png")
    ratio = min(1,1200/max(width,height))
    w,h = max(1,round(width*ratio)),max(1,round(height*ratio))
    execute([ffmpeg,"-v","error","-nostdin","-n","-filter_complex_threads","2","-threads","2","-i",source,
             "-filter_complex",f"[0:v]split[l0][r0];[l0]crop={width}:{height}:0:0,scale={w}:{h}:flags=lanczos[l];"
                               f"[r0]crop={width}:{height}:{width}:0,scale={w}:{h}:flags=lanczos[r]",
             "-map","[l]","-frames:v","1","-threads:v","1","-update","1",output/"left.png",
             "-map","[r]","-frames:v","1","-threads:v","1","-update","1",output/"right.png"],
            180,"Stereo photo comparison render")
    regular(output,"left.png")
    regular(output,"right.png")
    for p,name in ((source,"stereo-photo.png"),(depth,"depth.png"),(mask,"occlusion.png"),(report_path,"photo-report.json")):
        transfer(p,output/name)
    return {"artifacts":[artifact("stereo-photo.png","sbs","原尺寸 SBS 立体照片"),
                        artifact("left.png","left","左眼／输入原图"),
                        artifact("right.png","right","生成的右眼"),
                        artifact("depth.png","depth","估计深度图（16 位）"),
                        artifact("occlusion.png","occlusion","重投影遮挡掩码"),
                        artifact("photo-report.json","report","DA3 质量报告")],
            "summary":f"DA3 深度估计和立体重投影完成。每眼 {width}×{height}，可分开对照左右眼。",
            "metrics":{"model":"DA3 Giant 1.1","per_eye":[width,height],"holeFraction":report["hole_fraction"],
                       "disparityPercent":report.get("disparity_percent"),"elapsedSeconds":report.get("total_s")}}


def publish_video(ffmpeg, result, output, seconds):
    report_path = regular(result,"manifest.json")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    width,height = eye_size(report.get("native_per_eye"))
    frames = report.get("pairs")
    delta = report.get("maximum_pts_error_s",1)
    if (report.get("state")!="complete" or type(frames) is not int or not 2<=frames<=3000 or
            report.get("encoded_pairs")!=frames or not 0<=delta<=1/90000):
        raise RuntimeError("Native stereo verification failed; no complete master.")
    source = regular(result,"stereo.mp4")
    pairs = regular(result,"pairs.jsonl")
    ratio = min(1,960/width,720/height)
    w,h = max(2,round(width*ratio/2)*2), max(2,round(height*ratio/2)*2)
    graph = (f"[0:v]split[l0][r0];[l0]crop={width}:{height}:0:0,scale={w}:{h}:flags=lanczos,setsar=1,split[l][ls];"
             f"[r0]crop={width}:{height}:{width}:0,scale={w}:{h}:flags=lanczos,setsar=1,split[r][rs];[ls][rs]hstack[s]")
    cmd = [ffmpeg,"-v","error","-nostdin","-n","-filter_complex_threads","2","-threads","2","-i",source,"-filter_complex",graph]
    for tag,name in (("l","left.mp4"),("r","right.mp4"),("s","preview-sbs.mp4")):
        cmd += ["-map",f"[{tag}]","-t",PREVIEW_LIMIT,"-an","-c:v","libx264","-threads:v","2","-pix_fmt","yuv420p",
                "-preset","veryfast","-crf","20","-fps_mode","vfr","-movflags","+faststart",output/name]
    execute(cmd,240,"Stereo video comparison render")
    for name in ("left.mp4","right.mp4","preview-sbs.mp4"):
        regular(output,name)
    for p,name in ((source,"stereo-video.mp4"),(report_path,"video-report.json"),(pairs,"stereo-pairs.jsonl")):
        transfer(p,output/name)
    is_proxy = bool(seconds)
    audio = "proxy_audio_only" if is_proxy else report.get("audio")
    # Distinguish a trimmed/re-encoded engine input from the complete original.
    if is_proxy:
        report["studio_engine_input"]="proxy_not_original"
        report["studio_source_audio_preserved"]=False
        report["studio_proxy_requested_seconds"]=seconds
        (output/"video-report.json").write_text(json.dumps(report,indent=2,allow_nan=False),encoding="utf-8")
    return {"artifacts":[artifact("stereo-video.mp4","sbs","SBS HEVC 试算片段" if is_proxy else "原尺寸 SBS HEVC 视频"),
                        artifact("preview-sbs.mp4","preview_sbs","浏览器 SBS 对照（前 30 秒）"),
                        artifact("left.mp4","left","左眼对照（无声）"),
                        artifact("right.mp4","right","右眼对照（无声）"),
                        artifact("video-report.json","report","时间轴与音轨校验"),
                        artifact("stereo-pairs.jsonl","pairs","逐帧时间与双目合成数据")],
            "summary":f"VDA 已完成 {frames} 对立体帧，每眼 {width}×{height}。"
                      + ("这是试算片段，不是完整输入转换。" if is_proxy else "已校验正式输出的视频时间轴；浏览器对照是独立无声预览。"),
            "metrics":{"model":"VDA Base temporal","per_eye":[width,height],"frames":frames,"ptsErrorSeconds":delta,
                       "sourceAudioState":audio,"previewProxy":is_proxy,"elapsedSeconds":report.get("elapsed_seconds")}}


def run(kind,sources,output,options,progress):
    if kind not in ("stereo-photo","stereo-video"):
        raise ValueError("Unsupported stereo kind.")
    if len(sources)!=1 or not isinstance(options,dict):
        raise ValueError("Select exactly one source file.")
    source = no_link(sources[0])
    is_photo = kind=="stereo-photo"
    extensions = PHOTO_EXTS if is_photo else VIDEO_EXTS
    if not source.is_file() or not source.stat().st_size or source.suffix.lower() not in extensions:
        raise ValueError("Choose a supported image or video file for this workflow.")
    progress(.04,"检查源素材与本机依赖。")
    allowed = {"inference","disparity","convergence"} if is_photo else {"previewSeconds"}
    if set(options)-allowed:
        raise ValueError("Unknown stereo option or a photo-only option passed to video.")
    if is_photo:
        inference=options.get("inference",504)
        if type(inference) is not int or inference not in INFERENCE:
            raise ValueError("Unsupported depth inference size.")
        disparity=number(options,"disparity",1.2,.15,3)
        convergence=number(options,"convergence",.35,0,1)
    else:
        seconds=number(options,"previewSeconds",0,0,30)
    output = Path(os.path.abspath(output))
    if os.path.lexists(output):

        in_dir = no_link(output)
        if not in_dir.is_dir():
            raise ValueError("Output must be a job directory.")
    else:
        no_link(output.parent)
        in_dir = output
        in_dir.mkdir()
    python, adapter, ffmpeg, missing = bindings(kind)
    if missing:
        raise RuntimeError("本机依赖缺失或无效：" + ", ".join(missing))
    gpu_memory_check(kind, options)
    engine = in_dir/"engine"
    mode = "spatial-photo" if kind=="stereo-photo" else "stereo-video"
    cmd = [python, "-B", "-X", "utf8", adapter, mode, "--input", source, "--output", engine]
    if kind=="stereo-photo":
        cmd += ["--inference", inference, "--disparity", disparity, "--convergence", convergence]
    elif seconds:
        cmd += ["--preview-seconds", seconds]
    progress(.12, "本机正在估计深度、生成双目画面。")
    execute(cmd, 600 if kind=="stereo-photo" else 2700, "Stereo engine")
    progress(.75, "立体转换完成，正在生成左右眼对照。")
    if kind == "stereo-photo":
        result = publish_photo(ffmpeg, engine, in_dir)
    else:
        result = publish_video(ffmpeg, engine, in_dir, seconds)
    progress(.98, "双目输出与浏览器预览已复核。")
    return result
