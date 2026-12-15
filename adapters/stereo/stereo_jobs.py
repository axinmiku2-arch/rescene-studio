"""Run the two verified Room Vision stereo engines without mutating their files."""
from __future__ import annotations
import argparse
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
LOCAL = Path(os.environ.get("RESCENE_STEREO_ROOT",str(Path.home()/".rescene"/"stereo")))
D2S = Path(os.environ.get("RESCENE_DESKTOP_STEREO_ROOT",str(Path.home()/".rescene"/"desktop-stereo")))
LOCAL_GLUE = HERE.parent.parent / "local-engines" / "stereo"
DA3_BYTES = 5422814644
DA3_SHA = "1e47a08338ca73a6d6a21d37fd060b26b993b672bc6ddf6295fe474df2592001"
VDA_BYTES = 458247082
VDA_SHA = "775e578e8f9431ec0496514aa466bd0a1f67c28d0f518267809f35a43c04329b"
VDA_REV = "7231d0c6e260f54f103eba5005d01f6efa4f43db"
os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")


def choice(value, variable, bundled, existing):
    return Path(value or os.environ.get(variable) or (bundled if bundled.exists() else existing)).resolve()


def load_engine(name, path):
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ValueError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def run(cmd, **kwargs):
    return subprocess.run([str(x) for x in cmd], check=True, **kwargs)


def emit(event, **values):
    print(json.dumps(dict(event=event, **values), ensure_ascii=True), flush=True)


def available(path, size=None):
    return path.is_file() and (size is None or path.stat().st_size == size)


def digest(path):
    with path.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


class Engines:
    def __init__(self, a):
        self.photo = choice(a.photo_root, "RESCENE_DA3_ROOT", HERE/"engines"/"photo-stereo-da3", LOCAL/"photo-stereo-da3")
        self.video = choice(a.video_root, "RESCENE_STEREO_VIDEO_ROOT", HERE/"engines"/"offline-stereo-lab", LOCAL/"offline-stereo-lab")
        staged_video = LOCAL_GLUE/"offline-stereo-lab"
        if (not a.video_root and not os.environ.get("RESCENE_STEREO_VIDEO_ROOT") and
                self.video == (LOCAL/"offline-stereo-lab").resolve() and
                (staged_video/"process-native-temporal-stereo.py").is_file()):
            self.video = staged_video
        self.photo_glue = self.photo/"photo_to_stereo.py"
        staged_photo = LOCAL_GLUE/"photo-stereo-da3"/"photo_to_stereo.py"
        if (not a.photo_root and not os.environ.get("RESCENE_DA3_ROOT") and
                self.photo == (LOCAL/"photo-stereo-da3").resolve() and staged_photo.is_file()):
            self.photo_glue = staged_photo
        self.d2s = choice(a.d2s_root, "RESCENE_STEREO_D2S_ROOT", HERE/"engines"/"desktop2stereo-models", D2S)
        self.checkpoint = choice(a.vda_checkpoint, "RESCENE_VDA_BASE_CHECKPOINT", HERE/"models"/"video_depth_anything_vitb.pth",
                                 self.d2s/"models"/"models--depth-anything--Video-Depth-Anything-Base"/"snapshots"/VDA_REV/"video_depth_anything_vitb.pth")
        self.ff = choice(a.ffmpeg, "RESCENE_STEREO_FFMPEG", HERE/"runtime"/"ffmpeg"/"bin"/"ffmpeg.exe", D2S/"rtmp"/"ffmpeg"/"bin"/"ffmpeg.exe")
        self.probe = self.ff.with_name("ffprobe.exe")
        self.da3 = self.photo/"weights"/"DA3-GIANT-1.1"/"model.safetensors"

    def status(self, hashes=False):
        dp = self.photo/"deployment.json"
        c = self.da3.with_name("config.json")
        paths = [self.photo_glue, dp, c, self.photo/"source"/"src"/"depth_anything_3"/"api.py"]
        photo_ready = all(available(x) for x in paths) and available(self.da3, DA3_BYTES)
        video_ready = all(available(x) for x in [self.video/"process-native-temporal-stereo.py", self.video/"stereo-mask-temporal-ab.py",
                         self.video/"offline_stereo_baseline.py", self.video/"vda_min"/"video_depth_anything"/"video_depth.py",
                         self.ff, self.probe]) and available(self.checkpoint, VDA_BYTES)
        runtime = {"python": sys.executable, "version": sys.version.split()[0]}
        try:
            import torch, cv2, numpy, PIL
            runtime.update(torch=torch.__version__, cuda_build=torch.version.cuda,
                           cuda_available=torch.cuda.is_available(), opencv=cv2.__version__,
                           numpy=numpy.__version__, pillow=PIL.__version__)
            if runtime["cuda_available"]:
                runtime.update(gpu=torch.cuda.get_device_name(), vram_bytes=torch.cuda.get_device_properties(0).total_memory)
        except Exception as exc:
            runtime["dependency_error"] = str(exc)
        if available(self.ff):
            try:
                output = run([self.ff, "-hide_banner", "-encoders"], capture_output=True, text=True, encoding="utf8", errors="replace").stdout
                runtime["ffmpeg_lists_hevc_nvenc"] = any(" hevc_nvenc " in x for x in output.splitlines())
            except (OSError, subprocess.CalledProcessError) as exc:
                runtime["ffmpeg_error"] = str(exc)
        details = {"photo_root": str(self.photo),"photo_glue": str(self.photo_glue),"video_root": str(self.video),"ffmpeg": str(self.ff),
                   "da3_checkpoint": str(self.da3),"da3_expected_bytes": DA3_BYTES,
                   "vda_checkpoint": str(self.checkpoint),"vda_expected_bytes": VDA_BYTES,
                   "spatial_photo_files": photo_ready,"stereo_video_files": video_ready}
        if hashes:
            if photo_ready:
                details["da3_sha256"] = digest(self.da3)
                details["da3_official_sha256_match"] = details["da3_sha256"] == DA3_SHA
            if video_ready:
                details["vda_sha256"] = digest(self.checkpoint)
                details["vda_local_sha256_match"] = details["vda_sha256"] == VDA_SHA
        return {"runtime":runtime,"components":details}

    def photo_job(self, a, src, out):
        sys.path.insert(0, str(self.photo/"source"/"src"))
        engine = load_engine("_rescene_da3", self.photo_glue)
        engine.ROOT = self.photo
        sys.argv = [str(engine.__file__),str(src),str(out),"--inference",str(a.inference),
                    "--disparity",str(a.disparity),"--convergence",str(a.convergence)]
        if a.quest_preview:
            # Reuse proven source preview helper only with its original FFmpeg layout.
            if self.ff != (D2S/"rtmp"/"ffmpeg"/"bin"/"ffmpeg.exe").resolve():
                raise ValueError("Original Quest preview helper requires the stock Desktop2Stereo FFmpeg location; PNG master works with portable config.")
            sys.argv.append("--quest-preview")
        engine.main()
        report = json.loads((out/"report.json").read_text(encoding="utf8"))
        from PIL import Image
        with Image.open(out/"Full-SBS.png") as image:
            expected = (int(report["per_eye"][0])*2, int(report["per_eye"][1]))
            if image.size != expected:
                raise ValueError("Output PNG is not the expected full side by side geometry.")
            image.verify()
        emit("complete", workflow="spatial-photo", output=str(out), primary=str(out/"Full-SBS.png"), report=str(out/"report.json"))

    def video_job(self,a,src,out):
        from fractions import Fraction
        from unittest.mock import patch
        engine = load_engine("_rescene_native_video", self.video/"process-native-temporal-stereo.py")
        engine.FF = self.ff
        engine.PROBE = self.probe
        # The original engine's weight getter expects exactly one snapshot. Redirect
        # that one narrow glob in the engine module via its existing Desktop path boundary.
        checkpoint = self.checkpoint
        class CheckpointLocator:
            def __truediv__(self, name):
                if name != "models/models--depth-anything--Video-Depth-Anything-Base/snapshots":
                    raise ValueError("The upstream VDA weight discovery contract changed.")
                return self
            def glob(self, glob):
                if glob != "*/video_depth_anything_vitb.pth":
                    raise ValueError("The upstream VDA filename contract changed.")
                return [checkpoint]
        def preflight(path):
            info = engine.probe(path, "stream=codec_type,codec_name,width,height,nb_frames,avg_frame_rate:format=duration")
            v = next(x for x in info["streams"] if x["codec_type"] == "video")
            w, h = int(v["width"]), int(v["height"])
            if w*h > 8500000 or w%2 or h%2:
                raise ValueError("Expected even width/height, up to 8.5 MP per source frame.")
            fps = Fraction(v["avg_frame_rate"])
            duration = float(info.get("format",{}).get("duration","nan"))
            n = int(v["nb_frames"]) if str(v.get("nb_frames","")).isdigit() else math.ceil(max(0,duration)*fps) if math.isfinite(duration) else None
            if n is not None and not 2 <= n <= 3000:
                raise ValueError("Native-video engine supports 2–3000 frames per job. Choose a preview or a trimmed source.")
            return w,h,fps,duration
        def invoke(path):
            w,h,fps,duration = preflight(path)
            emit("input_validated",width=w,height=h,nominal_fps=float(fps),duration_s=duration if math.isfinite(duration) else None)
            sys.argv = [str(engine.__file__),str(path),str(out)]
            with patch.object(engine.ab,"DESKTOP",CheckpointLocator()):
                engine.main()
        if a.preview_seconds:
            with tempfile.TemporaryDirectory(prefix=".stereo-preview-",dir=out.parent) as td:
                preview = Path(td)/"preview-source.mp4"
                # Explicit preview only: this preparation step re-encodes video;
                # preserve selected audio timing by generating an AAC proxy.
                run([self.ff,"-v","error","-nostdin","-n","-i",src,"-t",a.preview_seconds,
                     "-map","0:v:0","-map","0:a:0?","-vf","scale=w='min(1280,iw)':h=-2",
                     "-c:v","libx264","-preset","veryfast","-pix_fmt","yuv420p","-fps_mode","vfr","-c:a","aac",preview])
                invoke(preview)
        else:
            invoke(src)
        report = json.loads((out/"manifest.json").read_text(encoding="utf8"))
        result = out/"stereo.mp4"
        if report.get("state") != "complete" or not available(result) or not available(out/"pairs.jsonl"):
            raise ValueError("Missing validated video outputs.")
        emit("complete",workflow="stereo-video",output=str(out),primary=str(result),report=str(out/"manifest.json"),
             preview=bool(a.preview_seconds),source_audio_preserved=bool(not a.preview_seconds and report.get("audio")=="aac_byte_preserved"))


def main():
    p=argparse.ArgumentParser()
    p.add_argument("workflow",choices=["doctor","spatial-photo","stereo-video"])
    for k in ("input","output","photo-root","video-root","vda-checkpoint","ffmpeg","d2s-root"):
        p.add_argument("--"+k)
    p.add_argument("--inference",type=int,default=504,choices=(392,504,700,896,1008))
    p.add_argument("--disparity",type=float,default=1.2)
    p.add_argument("--convergence",type=float,default=0.35)
    p.add_argument("--preview-seconds",type=float,default=0)
    p.add_argument("--quest-preview",action="store_true")
    p.add_argument("--verify-hashes",action="store_true")
    a=p.parse_args()
    engine=Engines(a)
    report=engine.status(a.verify_hashes)
    if a.workflow=="doctor":
        emit("doctor",**report)
        return 0
    if not a.input or not a.output:
        p.error("--input and --output are required")
    if not 0<=a.preview_seconds<=30 or not .15<=a.disparity<=3 or not 0<=a.convergence<=1:
        p.error("Invalid stereo controls")
    if a.workflow=="stereo-video" and (a.quest_preview or (a.inference,a.disparity,a.convergence)!=(504,1.2,.35)):
        p.error("Native video has fixed calibrated depth and disparity. Photo controls are not supported for this engine.")
    if a.workflow=="spatial-photo" and a.preview_seconds:
        p.error("Only video accepts --preview-seconds.")
    f=report["components"]
    rt=report["runtime"]
    if not f[a.workflow.replace("-","_")+"_files"] or not rt.get("cuda_available"):
        raise RuntimeError("Local weights/source or CUDA runtime missing. Run doctor for details.")
    if f.get("da3_official_sha256_match") is False and a.workflow=="spatial-photo":
        raise RuntimeError("DA3 checkpoint differs from pinned official SHA-256.")
    if f.get("vda_local_sha256_match") is False and a.workflow=="stereo-video":
        raise RuntimeError("VDA checkpoint differs from the locally qualified SHA-256.")
    if (a.workflow=="stereo-video" or a.quest_preview) and not rt.get("ffmpeg_lists_hevc_nvenc"):
        raise RuntimeError("FFmpeg HEVC NVENC is required.")
    src=Path(a.input).resolve(strict=True)
    if not src.is_file():
        raise ValueError("Input must be a single image or video file.")
    out=Path(a.output).resolve()
    if out.exists():
        raise FileExistsError(f"Output folder already exists; refusing to overwrite: {out}")
    out.parent.mkdir(parents=True,exist_ok=True)
    emit("started",workflow=a.workflow,source=str(src),output=str(out))
    (engine.photo_job if a.workflow=="spatial-photo" else engine.video_job)(a,src,out)
    return 0


if __name__=="__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        emit("failed", error=type(exc).__name__, message=str(exc))
        sys.exit(1)
