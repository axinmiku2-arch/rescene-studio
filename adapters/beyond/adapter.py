"""Assemble a hash-vetted local Cosmos XR R2 seam proof; does not synthesize footage."""
import argparse
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

SCHEMA = "rescene.studio.beyond-assembly.v1"
SHOTS = [
    ("S018-Storm-and-Flash-r2-exact.mp4", "e5bfb5cfeaa26d064704229ef7acecaf0a7c418f39876fee9f0b116279f3310a", 1481, 1501, 14016),
    ("S019-River-Aerial-r2-exact.mp4", "e876b0a9804bd53eafb08b818eec90487f8d63fdd7ab8d9daa5a557213e8d320", 1502, 1562, 40704),
]
FALLBACK = Path(__file__).resolve().parents[2]/"tools"/"ffmpeg"/"bin"/"ffmpeg.exe"
EXTRADATA = "SHA256:7cd4be0b0c28b1a99a6a2aca54d59045d95f0131bb964a29d99f13580ebe3eae"
TB = 16000
OUTFILE = "Cosmos-S018-S019-seam-video-only.mp4"


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def ff_programs(a):
    p = a.ffmpeg or os.environ.get("RESCENE_FFMPEG") or (str(FALLBACK) if FALLBACK.is_file() else shutil.which("ffmpeg"))
    if not p:
        raise ValueError("ffmpeg/ffprobe not configured; set --ffmpeg or RESCENE_FFMPEG")
    ff = Path(p).resolve(strict=True)
    probe = ff.with_name("ffprobe.exe" if ff.suffix.lower() == ".exe" else "ffprobe").resolve(strict=True)
    if not ff.is_file() or not probe.is_file():
        raise ValueError("Configured media tools must be files")
    return str(ff), str(probe)


def commands(argv, cwd=None):
    p = subprocess.run(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=75, check=False)
    if p.returncode:
        raise RuntimeError(f"{Path(argv[0]).name} exited {p.returncode}: " +
                           p.stderr.decode("utf-8", errors="replace")[-3000:])
    return p.stdout


def packets(probe, path):
    data = json.loads(commands([probe, "-v", "error", "-select_streams", "v:0", "-show_streams", "-show_packets",
                                "-show_entries", "stream=codec_name,profile,width,height,time_base,pix_fmt,codec_tag_string,duration_ts,extradata_hash:packet=pts,dts,duration,flags,data_hash",
                                "-show_data_hash", "sha256", "-of", "json", str(path)]))
    stream, = data["streams"]
    want = (stream["codec_name"], stream["profile"], stream["width"], stream["height"],
            stream["time_base"], stream["pix_fmt"], stream["extradata_hash"])
    if want != ("hevc", "Main 10", 3072, 3072, "1/16000", "yuv420p10le", EXTRADATA):
        raise ValueError("Unexpected codec, layout format or HEVC decoder configuration")
    if stream["codec_tag_string"] != "hvc1":
        raise ValueError("Unexpected codec tag")
    rows = [(int(x["pts"]), int(x["dts"]), int(x["duration"]), x["data_hash"]) for x in data["packets"]]
    if not rows or "K" not in data["packets"][0]["flags"]:
        raise ValueError("Shot must start on an independently decodable keyframe")
    pos = 0
    for x in rows:
        if x[0] != pos or x[1] != pos or x[2] <= 0:
            raise ValueError(f"{path.name}: non-gapless video packet at tick {pos}, got {x[:3]}")
        pos += x[2]
    if pos != stream["duration_ts"]:
        raise ValueError("MP4 track duration disagrees with packet timeline")
    return rows, pos


def sources(src):
    if src.is_file() and src.name not in [r[0] for r in SHOTS]:
        raise ValueError("Choose the local S018/S019 R2 source folder or one of its vetted clip files")
    root = src if src.is_dir() else src.parent
    return [root / row[0] for row in SHOTS]


def run(a):
    ff, ffprobe = ff_programs(a)
    src = a.input.resolve(strict=True)
    paths = sources(src)
    out = a.output.resolve()
    capture = src if src.is_dir() else src.parent
    if out == capture or capture in out.parents:
        raise ValueError("Choose an output directory outside the original movie folder")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("Output must be a new or empty directory")
    out.mkdir(parents=True, exist_ok=True)
    result = {"schema": SCHEMA, "workflow": "beyond-frame-assembly", "status": "failed"}
    try:
        combined, offset = [], 0
        for path, (name, sha, first, last, duration) in zip(paths, SHOTS):
            if path.resolve(strict=True).parent != capture or not path.is_file():
                raise ValueError("Shot must be a local original-folder file")
            if digest(path) != sha:
                raise ValueError(f"{name} SHA-256 does not match the vetted film revision")
            rows, ticks = packets(ffprobe, path)
            if len(rows) != last - first + 1 or ticks != duration:
                raise ValueError(f"{name} disagrees with the vetted shot frame count or duration")
            combined.extend((pts + offset, dts + offset, length, sha) for pts, dts, length, sha in rows)
            offset += ticks
        film = out / OUTFILE
        with TemporaryDirectory(prefix=".assembly-", dir=out) as td:
            stage = Path(td).resolve(strict=True)
            if stage.parent != out:
                raise RuntimeError("Temporary stage escaped output directory")
            files = ["first.mp4", "second.mp4"]
            for src_path, leaf in zip(paths, files):
                # Remove AAC encoder preroll before concat; do not let audio shift the video join.
                visual = stage / leaf
                commands([ff, "-hide_banner", "-v", "error", "-nostdin", "-n", "-i", str(src_path),
                          "-map", "0:v:0", "-an", "-c:v", "copy", "-tag:v", "hvc1",
                          "-video_track_timescale", str(TB), "-movie_timescale", str(TB), str(visual)])
                if packets(ffprobe, visual) != packets(ffprobe, src_path):
                    raise ValueError("Video-only remux changed a shot's packet identity or timeline")
            cat = stage / "local.ffconcat"
            cat.write_text("ffconcat version 1.0\n" + "".join(
                f"file {leaf}\nduration {Decimal(row[4]) / TB:f}\n" for leaf, row in zip(files, SHOTS)), encoding="ascii")
            candidate = stage / "candidate.mp4"
            commands([ff, "-hide_banner", "-v", "error", "-nostdin", "-n", "-f", "concat", "-safe", "1",
                      "-i", str(cat), "-map", "0:v:0", "-an", "-c:v", "copy", "-tag:v", "hvc1",
                      "-video_track_timescale", str(TB), "-movie_timescale", str(TB), "-map_metadata", "-1", "-movflags", "+faststart", str(candidate)])
            actual, ticks = packets(ffprobe, candidate)
            if actual != combined or ticks != offset:
                raise ValueError("Output changed PTS/DTS/duration or HEVC payload identity")
            streams = json.loads(commands([ffprobe, "-v", "error", "-show_entries", "stream=codec_type",
                                           "-of", "json", str(candidate)]))["streams"]
            if streams != [{"codec_type": "video"}]:
                raise ValueError("Unexpected extra streams in the technical video-only deliverable")
            commands([ff, "-hide_banner", "-v", "error", "-nostdin", "-xerror", "-threads", "2",
                      "-i", str(candidate), "-map", "0:v:0", "-f", "null", "-"])
            film_hash = digest(candidate)
            if film.exists():
                raise FileExistsError("Refusing to replace existing QA result")
            candidate.rename(film)

        result.update(status="completed", output=film.name, bytes=film.stat().st_size, sha256=film_hash,
                      sources=[{"name": name, "sha256": sha, "firstFrame": first, "lastFrame": last,
                                "durationTicks": ticks} for name, sha, first, last, ticks in SHOTS],
                      sourceFrameRange=[1481, 1562], joinAfterFrame=1501, frames=len(combined), width=3072, height=3072,
                      projection="equirectangular", stereoLayout="top-bottom", topEye="left", coverageDegrees=360,
                      durationTicks=offset, timeBase="1/16000", durationSeconds=float(Decimal(offset)/TB),
                      videoPacketPayloadBitExact=True, videoPacketTimelineExact=True, fullPcDecodePassed=True, audio="omitted",
                      scope="Local technical seam review only; pre-rendered outputs, no artistic or headset acceptance")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyError) as e:
        result["error"] = f"{type(e).__name__}: {e}"
    report = out / "beyond-assembly-result.json"
    with report.open("x", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result["status"] == "completed" else 1


def probe(a):
    ff, fp = ff_programs(a)
    versions = [commands([x, "-version"]).splitlines()[0].decode("utf-8", errors="replace") for x in (ff, fp)]
    print(json.dumps({"workflow": "beyond-frame-assembly", "available": True, "versions": versions,
                      "sourceClips": [p[0] for p in SHOTS], "rights": "Project-local, not included or distributed"}))
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(required=True)
    check = sub.add_parser("probe")
    check.set_defaults(action=probe)
    check.add_argument("--ffmpeg")
    r = sub.add_parser("run")
    r.set_defaults(action=run)
    r.add_argument("--ffmpeg")
    r.add_argument("--input", type=Path, required=True, help="Local directory or exact shot file")
    r.add_argument("--output", type=Path, required=True, help="New or empty Studio output folder")
    a = p.parse_args()
    try:
        return a.action(a)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
        print(json.dumps({"workflow": "beyond-frame-assembly", "status": "failed",
                          "available": False, "error": str(e)}, ensure_ascii=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
