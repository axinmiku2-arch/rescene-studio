"""ReScene Studio workstation dispatcher; standard library only."""
import argparse, json, os, shutil, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
HOME = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "LINYANOS" / "ReScene Studio"
GPU_LOCK = HOME / "gpu-job.lock"
VERSION = "0.1.0-workstation-r4-fusion-20261212"
LOCAL_PY = Path(os.environ.get("RESCENE_ALGORITHM_PYTHON",sys.executable))
FF_ROOT = Path(os.environ.get("RESCENE_FFMPEG_DIR",str(ROOT/"tools"/"ffmpeg"/"bin")))
WORKFLOWS = [
 ("spatial-photo","空间照片","单张图像转左右目与 SBS 空间照片。","file",[]),
 ("stereo-video","立体视频","视频深度估计、时序修复、双目重投影和音视频输出。","file",[
   {"key":"preview-seconds","label":"处理范围","default":"0","choices":["0","1","3","5","15","30"],"help":"0 表示处理所选片段的全部帧，单任务上限 3000 帧。"}]),
 ("panorama-photo","全景照片","手机单目或头显双目源包：拼接、覆盖和接缝检查、左右眼对照。","either",[
   {"key":"width","label":"输出宽度","default":"2048","choices":["2048","4096"]},
   {"key":"coverage","label":"已投影素材覆盖","default":"","choices":["","180","360"]},
   {"key":"phone-profile","label":"手机拼接路线","default":"standard","choices":["standard","graphcut-review"],"help":"GraphCut 只供审阅，不自动交付。"}]),
 ("reconstruction","空间重建","Quest 扫描、双目全景或含原生深度的短片 → 位姿和深度融合 → Brush 训练。含 6DoF 回看包。","either",[{"key":"profile","label":"Quest 重建质量","default":"balanced","choices":["fast","balanced","detail"],"help":"仅影响 Quest 原始采集包。快速 1200 步、均衡 3200 步、精细 8000 步。"}]),
 ("reconstruction-preview","模型检查 / 预览","Quest 几何速览（不训练），或检查已有 PLY / 已解算数据。","either",[]),
 ("beyond-frame","Beyond Frame · 投影预览","将普通视频投影至球面；视野外保持黑色，不做内容生成。","file",[
   {"key":"fov","label":"原始水平视角","default":"90","choices":["60","75","90","105","120"]}]),
 ("beyond-frame-assembly","宇宙末日 · 锁定镜头接片","逐包验证 S018/S019 两段既有 360° 双目输出。只生成无音轨接缝审阅，不重渲染。","either",[]),
 ("theatre-package","无界剧场内容包","核验影片投影及单双目布局，生成可校验的本地 .rscene；不推头显。","file",[
   {"key":"projection","label":"投影","default":"perspective","choices":["perspective","equirectangular_180","equirectangular_360"]},
   {"key":"layout","label":"画面布局","default":"mono","choices":["mono","left_right","top_bottom"]}]),
 ("exchange-import","采集包导入","验证并导入本地采集回执。","either",[]),
 ("exchange-export","交付包导出","写出校验清单；不代表已配对或已同步。","either",[
   {"key":"target","label":"目标","default":"portable","choices":["portable","pico","quest"]}]),
]
GPU = {"spatial-photo","stereo-video","reconstruction","reconstruction-preview"}
def executable(name):
    ex = name + ".exe" if os.name == "nt" else name
    for candidate in (ROOT / "tools" / "ffmpeg" / "bin" / ex, FF_ROOT / ex, shutil.which(ex)):
        if candidate and Path(candidate).is_file(): return str(candidate)
    return None
def legacy_python():
    for p in (os.environ.get("RESCENE_ALGORITHM_PYTHON"),
              ROOT / "engines" / "python" / "python.exe", LOCAL_PY, sys.executable):
        if p and Path(p).is_file(): return str(p)
def ps(script, rest):
    if not script.is_file(): raise ValueError("缺少适配器：" + str(script))
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return [str(powershell), "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), *rest]
def adapter(group, file):
    return ROOT / "adapters" / group / file
def model_inventory():
    rows=[]
    registry=adapter("stereo","stereo-registry.json")
    try:
        stereo=json.loads(registry.read_text(encoding="utf-8-sig"))
        for e in stereo["engines"]:
            root=Path(e.get("defaultPhotoRoot",e.get("defaultVideoRoot","")))
            rows.append(dict(id=e["selected"],name=e["selected"],
               status="本机目录已找到" if root.is_dir() else "需配置本机引擎",
               detail=e["runtime"] + " · " + str(e["modelBytes"]) + " bytes · " + e["license"]))
        for e in stereo.get("optional",[]):
            rows.append(dict(id=e["id"],name=e["id"],status="研究 / 不随包启用",
               detail=e.get("notice",e["status"])))
    except (OSError,ValueError,KeyError):
        pass
    rows.extend([
      dict(id="panorama",name="OpenCV / SciPy",status="本机环境入口已找到" if LOCAL_PY.is_file() else "需配置本机引擎",detail="姿态辅助拼接、覆盖审核与 GPano"),
      dict(id="brush",name="RoomLab / Brush / COLMAP",status="本机工具链入口；运行前探测",detail="本地 Gaussian Splatting；无需云端上传"),
      dict(id="ffmpeg",name="FFmpeg / FFprobe",status="已找到" if executable("ffmpeg") else "未找到",detail="转封装、预览取帧、FFmpeg v360 投影")
    ])
    return rows
def inventory():
    paths = {"spatial-photo":adapter("stereo","Invoke-Stereo.ps1"),
      "stereo-video":adapter("stereo","Invoke-Stereo.ps1"),
      "panorama-photo":adapter("panorama","adapter.py"),
      "reconstruction":adapter("gaussian","Invoke-Reconstruction.ps1"),
      "reconstruction-preview":adapter("gaussian","Invoke-Reconstruction.ps1"),
      "beyond-frame-assembly":adapter("beyond","adapter.py"),
      "theatre-package":adapter("exchange","exchange.py"),
      "exchange-import":adapter("exchange","exchange.py"),
      "exchange-export":adapter("exchange","exchange.py")}
    workflows=[]
    for ident,title,description,input_kind,fields in WORKFLOWS:
        available = executable("ffmpeg") if ident == "beyond-frame" else paths[ident].is_file()
        state = "missing" if not available else ("ready" if ident.startswith("exchange-") else "experimental")
        detail = ("有本地处理入口；运行前仍检查相关素材、算法与模型。" if available else "未找到需要的本机组件。")
        if ident == "beyond-frame" and available: detail = "仅球面投影预览，无边缘生成或双目重建。"
        workflows.append(dict(id=ident,title=title,description=description,availability=state,detail=detail,
                              input_kind=input_kind,output_kind="directory",fields=fields))
    return dict(version=VERSION, workflows=workflows,models=model_inventory(),ffmpeg_path=executable("ffmpeg"),ffprobe_path=executable("ffprobe"))
def notify(**value):
    print(json.dumps(value, ensure_ascii=False), flush=True)
def library(project, limit, offset):
    config=Path(os.environ.get("RESCENE_LIBRARY_INDEX", str(HOME / "library.json")))
    if not config.is_file(): return dict(projects=[],assets=[],total_assets=0)
    body=json.loads(config.read_text(encoding="utf-8-sig"))
    assets=[a for a in body["assets"] if not project or a["project_id"]==project]
    return dict(projects=body["projects"], assets=assets[offset:offset+limit], total_assets=len(assets),
                indexed_at=body.get("indexed_at"), storage_mode="read-only-reference")
def options(items, workflow):
    fields = next(row[4] for row in WORKFLOWS if row[0] == workflow)
    result = {field["key"]:field["default"] for field in fields}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or key not in result: raise ValueError("未知参数：" + item)
        field = next(f for f in fields if f["key"] == key)
        if value not in field["choices"]: raise ValueError("不支持的参数值：" + item)
        result[key] = value
    return result
def beyond(src, dest, opts):
    ff=executable("ffmpeg")
    if not ff: raise ValueError("未找到 FFmpeg。")
    print("运行球面投影：视野外留黑，不生成新像素内容。", flush=True)
    dest.mkdir(parents=True,exist_ok=True)
    output=dest/"sphere-preview.mp4"
    cmd=[ff,"-hide_banner","-nostdin","-n","-i",str(src),"-map","0:v:0","-map","0:a:0?",
         "-vf",f"format=gbrap,v360=input=flat:output=equirect:ih_fov={opts['fov']}:w=2048:h=1024:alpha_mask=1,premultiply=inplace=1,setsar=1,format=yuv420p",
         "-c:v","libx264","-preset","fast","-crf","19","-c:a","aac","-map_metadata","-1","-movflags","+faststart",
         str(output)]
    status=subprocess.call(cmd)
    if status or not output.is_file() or output.stat().st_size==0:
        raise RuntimeError("球面投影失败，检查 FFmpeg 日志；不完整文件不是交付结果。")
    (dest/"projection.json").write_text(json.dumps(dict(schema="rescene.sphere-preview.v1",
        projection="equirectangular",stereo="mono",width=2048,height=1024,source_fov=float(opts["fov"]),
        exterior="black",generated_content=False,headset_verified=False,asset=output.name),
        ensure_ascii=False,indent=2),encoding="utf-8")
    return 0
def child_command(ident, src, dest, opts):
    if ident in {"spatial-photo","stereo-video"}:
        flags=["-Workflow",ident,"-InputPath",str(src),"-OutputDirectory",str(dest)]
        if ident=="stereo-video" and opts["preview-seconds"]!="0": flags+=["-PreviewSeconds",opts["preview-seconds"]]
        return ps(adapter("stereo","Invoke-Stereo.ps1"),flags)
    if ident == "panorama-photo":
        cmd=[legacy_python(),"-B",str(adapter("panorama","adapter.py")),"run","--input",str(src),"--output",str(dest),"--width",opts["width"]]
        if opts["coverage"]: cmd+=["--coverage",opts["coverage"]]
        if opts["phone-profile"]!="standard": cmd+=["--phone-profile",opts["phone-profile"]]
        return cmd
    if ident.startswith("reconstruction"):
        sys.path.insert(0,str(ROOT/"adapters"/"fusion"))
        from detect import is_native_quest
        if is_native_quest(src):
            return [legacy_python(),"-X","utf8","-B",str(adapter("fusion","fusion_driver.py")),"--input",str(src),"--output",str(dest),
                    "--mode","preview" if ident.endswith("-preview") else "process","--profile",opts.get("profile","balanced")]
        return ps(adapter("gaussian","Invoke-Reconstruction.ps1"),
                  ["-Mode","preview" if ident.endswith("-preview") else "process","-InputPath",str(src),"-OutputDir",str(dest)])
    if ident=="beyond-frame-assembly":
        ff=executable("ffmpeg")
        if not ff: raise ValueError("未找到 FFmpeg。")
        return [sys.executable,"-B",str(adapter("beyond","adapter.py")),"run","--input",str(src),
                "--output",str(dest),"--ffmpeg",ff]
    if ident=="theatre-package":
        ffprobe=executable("ffprobe")
        if not ffprobe: raise ValueError("未找到 FFprobe。")
        dest.mkdir(parents=True,exist_ok=True)
        return [sys.executable,"-B",str(adapter("exchange","exchange.py")),"package",
                "--film",str(src),"--output",str(dest/"Theatre.rscene"),"--ffprobe",ffprobe,
                "--title",src.stem[:120],"--projection",opts["projection"],"--layout",opts["layout"]]
    cmd=[sys.executable,"-B",str(adapter("exchange","exchange.py")),ident.split("-")[-1],
         "--input",str(src),"--output",str(dest)]
    if ident == "exchange-export": cmd+=["--target",opts["target"]]
    return cmd
def run(args):
    src=Path(args.input).resolve(strict=True)
    dest=Path(args.output).resolve()
    if not src.is_file() and not src.is_dir(): raise ValueError("请选择真实文件或文件夹。")
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())): raise ValueError("输出必须是新的或空的文件夹。")
    if src==dest or (src.is_dir() and src in dest.parents): raise ValueError("输出不能写回素材目录。")
    opt=options(args.option,args.workflow)
    locked=False
    try:
        if args.workflow in GPU:
            HOME.mkdir(parents=True,exist_ok=True)
            try:
                fd=os.open(str(GPU_LOCK),os.O_CREAT|os.O_EXCL|os.O_WRONLY)
            except FileExistsError:
                raise RuntimeError("已有 GPU 作业，或上次进程异常退出。先确认没有运算进程，再清理工作站的 GPU 锁。")
            locked=True
            with os.fdopen(fd,"w") as fh: fh.write(str(os.getpid()))
        notify(stage="running",workflow=args.workflow)
        if args.workflow == "beyond-frame": code=beyond(src,dest,opt)
        else:
            cmd=child_command(args.workflow,src,dest,opt)
            code=subprocess.call(cmd,env={**os.environ,"PYTHONIOENCODING":"utf-8","PYTHONUNBUFFERED":"1","PYTHONDONTWRITEBYTECODE":"1"})
        stage="completed" if code==0 else ("preview_only" if args.workflow=="panorama-photo" and code==2 else "failed")
        notify(stage=stage,workflow=args.workflow,output=str(dest),exit_code=code)
        return code
    finally:
        if locked: GPU_LOCK.unlink(missing_ok=True)
def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="command",required=True)
    for name in ("catalog","doctor","library"):
        s=sub.add_parser(name); s.add_argument("--json",action="store_true")
        if name=="library":
            s.add_argument("--project");s.add_argument("--limit",type=int,default=500);s.add_argument("--offset",type=int,default=0)
    s=sub.add_parser("run")
    s.add_argument("--workflow",required=True,choices=[row[0] for row in WORKFLOWS])
    s.add_argument("--input",required=True);s.add_argument("--output",required=True);s.add_argument("--option",action="append",default=[])
    args=p.parse_args()
    try:
        if args.command=="catalog": notify(**inventory())
        elif args.command=="doctor":
            import tkinter
            notify(ok=True,root=str(ROOT),python=sys.version.split()[0],tk=tkinter.TkVersion,
                   gpu_queue="locked" if GPU_LOCK.exists() else "available",**inventory())
        elif args.command=="library":
            notify(**library(args.project,min(3000,max(1,args.limit)),max(0,args.offset)))
        else: return run(args)
        return 0
    except (OSError,ValueError,RuntimeError,ImportError) as e:
        notify(stage="failed",error=str(e));return 1
if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8",errors="replace")
    raise SystemExit(main())
