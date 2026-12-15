"""Explicit ReScene PC Studio bridge over USB (ADB reverse, loopback only)."""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import hashlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit
import uuid
import zipfile

from mediaflow.broker import Lease, atomic, read
from mediaflow import headset_capture as capture

PORT = 8766
ADDRESS = "127.0.0.1"
ROOT = Path(__file__).resolve().parent
DEFAULT_ADB = Path(os.environ.get("RESCENE_ADB") or shutil.which("adb") or "adb")
JOB = re.compile(r"[a-f0-9]{32}\Z")
SHA = re.compile(r"[a-f0-9]{64}\Z")
SCHEMA = "rescene.studio.link.v1"
MAX_PENDING = 6
PANORAMA_LAYOUT = "separate_equirect_left_right"
PANORAMA_IMAGE_LIMIT = 96*1024**2
PANORAMA_EYE_LIMIT = 24*1024**2


def _panorama_file(path, limit):
    if path.is_symlink() or getattr(path,"is_junction",lambda:False)():
        raise ValueError("不接受链接形式的全景交付文件。")
    if not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise ValueError("全景交付缺文件或文件大小超限。")
    return path


def _panorama_proof(delivery, source):
    """Only a Studio export with passing QC for this exact capture can be returned."""
    delivery = Path(delivery).absolute()
    if delivery.is_symlink() or delivery.resolve() != delivery or delivery.name != "stereo-delivery":
        raise ValueError("请选择 Studio 任务里的 stereo-delivery 文件夹。")
    m = read(_panorama_file(delivery/"manifest.json", 65536))
    input_sha = capture.sha(_panorama_file(source, 30_000_000))
    expected = {"schema":"rescene.studio.stereo-erp.v1", "projection":"equirectangular",
                "coverageDegrees":360, "stereoLayout":"top-bottom", "topEye":"left",
                "bottomEye":"right", "image":"top-bottom.png", "sourceManifestSha256":input_sha,
                "observedStereo":True, "manualHeadsetReviewRequired":True}
    if not isinstance(m, dict) or any(m.get(k)!=v for k,v in expected.items()):
        raise ValueError("不是该采集对应的 Studio 双目全景交付。")
    if m.get("observedStereo") is not True or m.get("manualHeadsetReviewRequired") is not True:
        raise ValueError("全景交付缺少双目验收标志。")
    size = m.get("perEyeSize")
    if size not in ([2048,1024],[4096,2048]) or any(type(n) is not int for n in size):
        raise ValueError("全景每眼需要 2:1 的 2K 或 4K 图像。")
    report = m.get("reviewFilesRelativeToJob", {}).get("report", {})
    if not isinstance(report, dict) or report.get("path")!="stereo-qc.json":
        raise ValueError("全景交付缺少验收报告。")
    qc_path = _panorama_file(delivery.parent/"stereo-qc.json", 2*1024**2)
    if capture.sha(qc_path)!=report.get("sha256"):
        raise ValueError("全景验收报告与交付包摘要不一致。")
    qc = read(qc_path)
    if qc.get("sourceManifestSha256")!=input_sha or qc.get("blockingIssues")!=[]:
        raise ValueError("此全景还有未通过的验收项目。")

    def gate(row, field, op, threshold):
        x = row.get(field)
        return type(x) in (int, float) and math.isfinite(x) and op(x,threshold)

    from operator import ge, le
    metrics = qc.get("metrics", {})
    coverage, stereo = metrics.get("overlap", {}), metrics.get("disparity", {})
    gates = [(coverage,"coveredFraction",ge,.999), (coverage,"polarCoverageMin",ge,.997),
             (coverage,"observationOverlapFraction",ge,.96),
             (stereo,"verticalP95Px",le,2.2), (stereo,"usableViews",ge,16),
             (stereo,"goodTracks",ge,300)]
    if not all(gate(*item) for item in gates):
        raise ValueError("全景覆盖或双目验收数值尚未通过。")
    png = _panorama_file(delivery/"top-bottom.png", PANORAMA_IMAGE_LIMIT)
    with png.open("rb") as f:
        png_data = f.read(PANORAMA_IMAGE_LIMIT+1)
    if len(png_data)>PANORAMA_IMAGE_LIMIT or hashlib.sha256(png_data).hexdigest()!=m.get("sha256"):
        raise ValueError("全景图像与交付包摘要不一致。")
    return size, png_data


def _panorama_zip(png, size, target, id_, title):
    from io import BytesIO
    try:from PIL import Image, ImageChops
    except ModuleNotFoundError as exc:
        if exc.name!="PIL":raise
        # Use the verified image runtime with the same codec and bounded input.
        # No extraction to the source tree or copying PIL across Python versions.
        py=Path(os.environ.get("RESCENE_PANORAMA_PYTHON",sys.executable))
        if not py.is_absolute() or not py.is_file() or len(png)>PANORAMA_IMAGE_LIMIT:raise ValueError("No local JPEG encoder")
        cmd=[str(py),"-I","-X","utf8","-B",str(ROOT/"encode_quest_return.py"),str(target),
             id_,title,str(size[0]),str(size[1])]
        run=subprocess.run(cmd,input=png,capture_output=True,timeout=120,
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        if run.returncode or not Path(target).is_file():raise ValueError("双眼 JPEG 编码或验收失败")
        with zipfile.ZipFile(target) as z:
            if sorted(z.namelist())!=["left.jpg","result.json","right.jpg"] or z.testzip() is not None:
                raise ValueError("双眼回传包校验失败")
            r=json.loads(z.read("result.json"))
            if r["id"]!=id_ or r["layout"]!=PANORAMA_LAYOUT or [r["width"],r["height"]]!=list(size):raise ValueError("回执不符")
            for item in r["files"]:
                payload=z.read(item["path"])
                if len(payload)!=item["size"] or hashlib.sha256(payload).hexdigest()!=item["sha256"]:raise ValueError("回传图片摘要不符")
        return
    w, h = size
    receipt = dict(schema=capture.RESULT_SCHEMA,id=id_,kind="panorama",title=title,
                   layout=PANORAMA_LAYOUT,calibrated=True,width=w,height=h,files=[])
    with Image.open(BytesIO(png), formats=["PNG"]) as combined:
        if combined.size!=(w,w) or getattr(combined,"n_frames",1)!=1:
            raise ValueError("全景图尺寸与双目交付清单不一致。")
        with combined.crop((0,0,w,h)).convert("RGB") as left, combined.crop((0,h,w,2*h)).convert("RGB") as right:
            if ImageChops.difference(left,right).getbbox() is None:
                raise ValueError("同一张图不能作为左右眼回传。")
            with zipfile.ZipFile(target,"x",compression=zipfile.ZIP_STORED) as z:
                for side, eye in (("left",left),("right",right)):
                    with BytesIO() as buffer:
                        eye.save(buffer,"JPEG",quality=97,subsampling=0)
                        data=buffer.getvalue()
                    if len(data)>PANORAMA_EYE_LIMIT:
                        raise ValueError("单眼全景超过头显回传文件大小限制。")
                    name=side+".jpg"
                    z.writestr(name,data)
                    receipt["files"].append(dict(path=name,size=len(data),sha256=hashlib.sha256(data).hexdigest()))
                z.writestr("result.json",json.dumps(receipt,ensure_ascii=False).encode("utf-8"))


class ClientError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Jobs:
    def __init__(self, root, media_lock, profile="fast", engine=capture.process):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.media_lock = Path(media_lock).resolve()
        self.media_lock.parent.mkdir(parents=True, exist_ok=True)
        self.root_lease = Lease(self.root/".link.lock")
        self.guard = threading.RLock()
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=1,thread_name_prefix="Studio-USB")
        self.profile = profile
        self.engine = engine
        self.pending = set()
        self.receiving = set()
        self.out = lambda _state: None
        for item in self.root.iterdir():
            if JOB.fullmatch(item.name) and item.is_dir():
                try:
                    d = self._read(item.name)
                except (ValueError, FileNotFoundError):
                    continue
                if d["state"] in {"queued", "processing"}:
                    d.update(state="failed", message="上次处理未结束，请重新发送该采集；PC 原始数据已保留。")
                    atomic(item/"job.json",d)

    def _read(self, id_):
        if not JOB.fullmatch(id_):
            raise FileNotFoundError(id_)
        d=read(self.root/id_/"job.json")
        if d.get("id")!=id_ or d.get("state") not in {"queued","processing","ready","failed","awaiting_stitch"}:
            raise ValueError("Invalid Studio USB job record")
        return d

    def view(self, id_):
        with self.guard:
            try: d=self._read(id_)
            except (FileNotFoundError,ValueError) as e: raise ClientError(404,"找不到该 Studio 任务。") from e
            return {k:d[k] for k in ("id","state","message")}

    def result(self, id_):
        state=self.view(id_)
        if state["state"] != "ready":
            raise ClientError(409,"处理结果尚未就绪。")
        p=self.root/id_/"result.zip"
        if not p.is_file() or p.is_symlink():
            raise ClientError(404,"该 PC 回传包已不存在。")
        return p

    def publish_panorama(self, id_, delivery):
        with self.guard:
            state = self._read(id_)
            if state.get("kind")!="panorama" or state["state"]!="awaiting_stitch":
                raise ValueError("任务没有在等全景交付。")
            folder = self.root/id_
            size, png = _panorama_proof(delivery,folder/"source"/"capture.json")
            result = folder/"result.zip"
            if result.exists() or result.is_symlink():
                raise ValueError("已有回传包；保留原记录，没有覆盖。")
            with tempfile.TemporaryDirectory(prefix=".panorama-return-",dir=folder) as scratch:
                tmp = Path(scratch)/"result.zip"
                _panorama_zip(png,size,tmp,id_,state["title"])
                tmp.rename(result)
                try:
                    state.update(state="ready",message="双目全景已通过电脑验收，可回传至支持版本。",progress=1)
                    atomic(folder/"job.json",state)
                except BaseException:
                    result.unlink(missing_ok=True)
                    raise
            self._emit(state)
        return result

    def accept(self, body, length, kind, title, requestid=None, payload_sha=None, metric=False):
        if type(metric) is not bool or (metric and kind!="scan"):raise ClientError(400,"Invalid Gaussian format")
        if type(length) is not int or not 0 < length <= capture.MAX_ARCHIVE:
            raise ClientError(413,"采集包最大 1 GiB。")
        if kind not in {"photo","video","scan","panorama"}:
            raise ClientError(400,"未知采集类型。")
        if not 1<=len(title)<=80 or any(ord(c)<32 or ord(c)==127 for c in title):
            raise ClientError(400,"采集标题无效。")
        if requestid is not None and not JOB.fullmatch(requestid):
            raise ClientError(400,"X-Request-ID 格式错误。")
        if payload_sha is not None and not SHA.fullmatch(payload_sha):
            raise ClientError(400,"X-Content-SHA256 格式错误。")
        id_ = requestid or uuid.uuid4().hex
        folder = self.root / id_
        with self.guard:
            if id_ in self.receiving:
                raise ClientError(409,"相同采集正在上传。")
            already = folder.is_dir() and (folder/"job.json").is_file()
            if not already and len(self.pending)+len(self.receiving)>=MAX_PENDING:
                raise ClientError(429,"Studio 处理队列已满，稍后重试。")
            if shutil.disk_usage(self.root).free < 2*length+256*2**20:
                raise ClientError(507,"PC 工作盘空间不足。")
            self.receiving.add(id_)
        part=self.root/(".upload-"+uuid.uuid4().hex)
        committed=False
        try:
            h = hashlib.sha256()
            remaining = length
            with part.open("xb") as f:
                while remaining:
                    block = body.read(min(remaining,1024**2))
                    if not block:
                        raise ClientError(400,"没有收到完整采集包。")
                    remaining -= len(block)
                    h.update(block)
                    f.write(block)
            digest = h.hexdigest()
            if payload_sha is not None and not secrets.compare_digest(payload_sha,digest):
                raise ClientError(400,"传来的采集包摘要不匹配。")
            if already:
                with self.guard:
                    before=self._read(id_)
                    if before.get("input_sha256")!=digest or before.get("kind")!=kind or before.get("metric_requested",False)!=metric:
                        raise ClientError(409,"请求号已用于另一份采集。")
                    return self.view(id_)
            try:
                with zipfile.ZipFile(part) as z:
                    if not 1<=len(z.infolist())<=(6004 if kind=="panorama" else capture.MAX_MEMBERS):
                        raise ClientError(400,"采集包文件数无效。")
            except zipfile.BadZipFile as exc:
                raise ClientError(400,"无法读取上传的 ZIP。") from exc
            if kind=="panorama":
                # Validate and stage BEFORE making a job visible; no decoder or stitcher is implied.
                with tempfile.TemporaryDirectory(prefix=".rs-panorama-",dir=self.root) as tmp_parent:
                    temp=Path(tmp_parent)/"accepted";temp.mkdir();payload=temp/"source"
                    try:
                        capture.extract_capture(part,payload,member_limit=6004)
                        layout=capture.exchange.classify(payload)
                        if layout.kind!="stereo_panorama_sources_v2":raise ValueError("not a stereo panorama source package")
                        files={p.relative_to(payload).as_posix() for p in payload.rglob("*") if p.is_file()}
                        if files!=set(layout.files):raise ValueError("unknown content alongside panorama sources")
                    except (ValueError,KeyError,TypeError,OSError,UnicodeError,zipfile.BadZipFile) as exc:
                        raise ClientError(400,"全景源包不完整，双目标定、时戳或文件校验未通过") from exc
                    state={"id":id_,"kind":"panorama","title":title,"state":"awaiting_stitch","message":"全景双目源包已验收，等待 Studio 拼接；没有成片。",
                           "progress":0,"input_sha256":digest,"input_bytes":length,"created_utc":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime())}
                    atomic(temp/"stitch-input.json",{"schema":"rescene.studio.panorama-stitch-input.v1","state":"awaiting_stitch","id":id_,
                           "source":"source/capture.json","pairs":layout.details["pairs"],"source_schema":layout.schema,"stitched":False})
                    part.rename(temp/"input.zip");atomic(temp/"job.json",state)
                    with self.guard:
                        temp.rename(folder);committed=True
                    self._emit(state)
                    return self.view(id_)
            with self.guard:
                folder.mkdir()
                part.rename(folder/"input.zip")
                d={"id":id_, "kind":kind, "title":title, "state":"queued", "message":"已收件，等待 Studio 处理。",
                   "input_sha256":digest,"input_bytes":length,"progress":0,
                   "created_utc":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime())}
                if kind=="scan":d["metric_requested"]=metric
                atomic(folder/"job.json",d)
                committed=True
                self.pending.add(id_)
                try:
                    self.pool.submit(self._execute,id_)
                except BaseException:
                    self.pending.discard(id_)
                    d.update(state="failed",message="Studio 正在关闭。PC 原始数据已保留。")
                    atomic(folder/"job.json",d)
                    raise
                self._emit(d)
                return self.view(id_)
        finally:
            part.unlink(missing_ok=True)
            if not committed and not already:
                # A failed metadata commit must not expose unindexed capture bytes.
                if folder.is_dir() and not (folder/"job.json").exists():
                    (folder/"input.zip").unlink(missing_ok=True)
                    folder.rmdir()
            with self.guard: self.receiving.discard(id_)

    def _emit(self,d):
        self.out(f"{d['id'][:8]}  {d['state']:<10}  {d['title']} · {d['message']}")

    def _execute(self,id_):
        folder=self.root/id_
        state=self._read(id_)
        lease=None
        last=0.
        def progress(n,text):
            nonlocal last
            now=time.monotonic()
            if not 0<=n<=1 or now-last<.3:
                return
            last=now
            with self.guard:
                state.update(progress=max(state["progress"],min(.99,n)),message=str(text)[:180])
                atomic(folder/"job.json",state)
        try:
            if state["kind"] == "scan":
                try: lease=Lease(self.media_lock)
                except BlockingIOError as exc: raise ValueError("Studio 正在进行其他媒体任务；请等其结束后重新发送。PC 原始数据已保留。") from exc
            with self.guard:
                state.update(state="processing",message="Studio 正在校验采集。")
                atomic(folder/"job.json",state)
                self._emit(state)
            self.engine(folder,state["kind"],state["title"],id_,progress,profile=self.profile)
            state.update(state="ready",message="处理完成，可以回传到头显。",progress=1)
        except Exception as exc:
            # A detailed exception remains on the selected PC for diagnosis, never in a result ZIP.
            (folder/"processing-error.txt").write_text(repr(exc)+"\n",encoding="utf-8")
            label=str(exc)[:160] if isinstance(exc,ValueError) and not re.search(r"[A-Za-z]:[\\/]|[/\\]{2}",str(exc)) else "处理失败；请在 Studio 查看任务详情。PC 原始数据已保留。"
            state.update(state="failed",message=label)
        finally:
            if lease: lease.close()
            with self.guard:
                try:
                    atomic(folder/"job.json",state)
                    self._emit(state)
                finally:
                    self.pending.discard(id_)

    def close(self):
        self.pool.shutdown(wait=True)
        self.root_lease.close()


class Bridge(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self,jobs,code,port=PORT):
        if re.fullmatch(r"[0-9]{12}",code) is None:
            raise ValueError("Expected 12 numeric pairing digits")
        self.jobs=jobs
        self.pairing=code
        super().__init__((ADDRESS,port),Handler)

    def get_request(self):
        sock,address=super().get_request()
        sock.settimeout(45)
        return sock,address


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "ReSceneStudioUSB/1.0"

    def log_message(self,*_):
        pass

    def _json(self,status,value):
        data=json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(",",":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.end_headers()
        self.wfile.write(data)

    def _authorize(self):
        if self.headers.get("Host","") not in {f"{ADDRESS}:{self.server.server_port}", "localhost:"+str(self.server.server_port)}:
            raise ClientError(400,"Studio USB 只接收本机连接。")
        auth=self.headers.get_all("Authorization",[])
        if len(auth)!=1 or not secrets.compare_digest(auth[0].encode("utf-8"),b"Bearer "+self.server.pairing.encode("ascii")):
            raise ClientError(401,"配对码不正确。")
        if self.headers.get("Origin"):
            raise ClientError(403,"从头显入口连接 Studio。")

    def _handle(self,method):
        try:
            self._authorize()
            u=urlsplit(self.path)
            if u.scheme or u.netloc or u.fragment:
                raise ClientError(400,"请求地址无效。")
            if method=="GET" and u.path=="/v1/status" and not u.query:
                self._json(200,{"schema":SCHEMA,"ready":True})
                return
            if method=="POST" and u.path=="/v1/jobs":
                if self.headers.get("Transfer-Encoding") is not None or self.headers.get_content_type()!="application/zip":
                    raise ClientError(415,"上传需要定长 application/zip。")
                sizes=self.headers.get_all("Content-Length",[])
                if len(sizes)!=1 or not re.fullmatch(r"[0-9]{1,12}",sizes[0]):
                    raise ClientError(411,"上传缺少定长字节数。")
                try:
                    q=parse_qs(u.query,keep_blank_values=True,strict_parsing=True,max_num_fields=2,errors="strict")
                except ValueError as ex:
                    raise ClientError(400,"采集参数无效。") from ex
                if not set(q)<={"kind","name"} or len(q.get("kind",[]))!=1 or len(q.get("name",[]))!=1:
                    raise ClientError(400,"请求必须包含采集类型与名称。")
                for header in ("X-Request-ID","X-Content-SHA256","X-RS-Gaussian-Format"):
                    if len(self.headers.get_all(header,[]))>1:
                        raise ClientError(400,"重复的校验头。")
                negotiated=self.headers.get("X-RS-Gaussian-Format")
                if negotiated not in (None,"RSGS1","RSGS2"):raise ClientError(400,"Unsupported Gaussian format")
                d=self.server.jobs.accept(self.rfile,int(sizes[0]),q["kind"][0],q["name"][0],self.headers.get("X-Request-ID"),self.headers.get("X-Content-SHA256"),metric=negotiated=="RSGS2")
                self._json(202,d)
                return
            match=re.fullmatch(r"/v1/jobs/([a-f0-9]{32})(/result)?",u.path)
            if method=="GET" and match and not u.query:
                id_=match[1]
                if not match[2]:
                    self._json(200,self.server.jobs.view(id_))
                    return
                p=self.server.jobs.result(id_)
                with p.open("rb") as f:
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type","application/zip")
                    self.send_header("Cache-Control","no-store")
                    self.send_header("Content-Length",str(os.fstat(f.fileno()).st_size))
                    self.end_headers()
                    shutil.copyfileobj(f,self.wfile,1024**2)
                return
            raise ClientError(404,"未知 Studio USB 请求。")
        except ClientError as e:
            with contextlib.suppress(OSError): self._json(e.status,{"message":str(e)})
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            pass
        except (ValueError, UnicodeError):
            with contextlib.suppress(OSError): self._json(400,{"message":"请求格式无效。"})
        except OSError:
            with contextlib.suppress(OSError): self._json(500,{"message":"Studio 无法访问本机工作盘或传输已中断。"})

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")


def adb_find(value):
    chosen=Path(value) if value else DEFAULT_ADB if DEFAULT_ADB.is_file() else Path(shutil.which("adb") or "")
    if not chosen.is_file():
        raise ValueError("找不到 ADB，请用 --adb 指向 Android SDK 的 adb.exe。")
    return chosen


def adb_call(adb,*args):
    p=subprocess.run([str(adb),*args],capture_output=True,encoding="utf-8",errors="replace",timeout=15)
    if p.returncode:
        raise ValueError("ADB 命令未成功。请检查 USB、ADB 授权和设备连接。")
    return p.stdout


def authorize_target(adb,requested):
    raw=adb_call(adb,"devices","-l")
    lines={p[0]:line for line in raw.splitlines() if len(p:=line.split())>=2 and p[1]=="device"}
    if not lines:
        raise ValueError("未检测到已授权的 Android 头显或模拟器。")
    if requested:
        if requested not in lines: raise ValueError("指定设备未连接或尚未授权。")
        return requested
    ids=list(lines)
    if len(ids)==1: return ids[0]
    print("发现多台设备，请选择要连接 Studio 的头显：")
    for i,k in enumerate(ids,1): print(f"{i}. {lines[k]}")
    index=input("设备编号：").strip()
    if not index.isdecimal() or not 1<=int(index)<=len(ids):
        raise ValueError("设备选择无效。")
    return ids[int(index)-1]


def local_process(jobs,folder,kind):
    """Checked local import for a selected folder copied using the older USB workflow."""
    members=capture.committed_members(folder,kind)
    size=sum(p.stat().st_size for _,p in members)
    if not 0<size<=capture.MAX_ARCHIVE or shutil.disk_usage(jobs.root).free<3*size+256*2**20:
        raise ValueError("采集包或 PC 工作盘容量不适合本地导入。")
    with tempfile.TemporaryDirectory(prefix=".local-import-",dir=jobs.root) as d:
        path=Path(d)/"capture.zip"
        with zipfile.ZipFile(path,"x",compression=zipfile.ZIP_STORED) as z:
            for name,p in members:z.write(p,name)
        with path.open("rb") as f:
            id_=jobs.accept(f,path.stat().st_size,kind,folder.name[:80])["id"]
    while True:
        d=jobs.view(id_)
        if d["state"]=="awaiting_stitch":
            print("原始双目已入待拼接队列；未生成全景。",flush=True);return
        if d["state"]=="ready":
            print(f"回传包：{jobs.result(id_)}",flush=True)
            return
        if d["state"]=="failed":raise ValueError(d["message"])
        time.sleep(.4)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",type=Path,default=ROOT/"headset-jobs")
    p.add_argument("--media-lock",type=Path,default=ROOT/"projects-media"/"work.lock")
    p.add_argument("--serial")
    p.add_argument("--adb")
    p.add_argument("--profile",choices=["fast","balanced","detail"],default="fast")
    offline=p.add_mutually_exclusive_group()
    offline.add_argument("--process-folder",type=Path,help="Process one committed capture copied to PC, without opening a USB link")
    offline.add_argument("--publish-panorama",metavar="JOB_ID",help="Attach a completed Studio stereo delivery to its USB job")
    p.add_argument("--stitch-delivery",type=Path,help="The Studio stereo-delivery folder for --publish-panorama")
    p.add_argument("--kind",choices=["photo","video","scan","panorama"],help="Type of the selected committed capture folder")
    args=p.parse_args(argv)
    if args.publish_panorama:
        if not args.stitch_delivery or args.kind or not JOB.fullmatch(args.publish_panorama):
            p.error("--publish-panorama needs a job ID and --stitch-delivery")
        jobs=Jobs(args.root,args.media_lock,args.profile)
        try:
            print(f"回传包：{jobs.publish_panorama(args.publish_panorama,args.stitch_delivery)}",flush=True)
        finally:
            jobs.close()
        return
    if args.stitch_delivery:p.error("--stitch-delivery may only be used with --publish-panorama")
    if args.process_folder:
        if not args.kind:p.error("--process-folder needs --kind")
        jobs=Jobs(args.root,args.media_lock,args.profile)
        jobs.out=lambda line:print(line,flush=True)
        try:local_process(jobs,args.process_folder,args.kind)
        finally:jobs.close()
        return
    if args.kind:p.error("--kind may only be used with --process-folder")
    adb=adb_find(args.adb)
    serial=authorize_target(adb,args.serial)
    code=f"{secrets.randbelow(10**12):012d}"
    jobs=Jobs(args.root,args.media_lock,args.profile)
    server=None
    installed=False
    remote=f"tcp:{PORT}"
    try:
        server=Bridge(jobs,code)
        before=adb_call(adb,"-s",serial,"reverse","--list")
        matches=[line.split()[-2:] for line in before.splitlines() if len(line.split())>=2 and line.split()[-2]==remote]
        if matches and any(item != [remote,remote] for item in matches):
            raise ValueError("这台设备的 8766 USB 端口已被其他服务占用。")
        if not matches:
            adb_call(adb,"-s",serial,"reverse","--no-rebind",remote,remote)
            installed=True
        after=adb_call(adb,"-s",serial,"reverse","--list")
        if not any(line.split()[-2:]==[remote,remote] for line in after.splitlines()):
            raise ValueError("ADB USB 映射没有成功生效。")
        jobs.out=lambda line:print(line,flush=True)
        print("\nReScene Studio · 头显 USB 往返",flush=True)
        print(f"头显配对码（12 位）：{code}",flush=True)
        print(f"任务和结果保存在：{jobs.root}",flush=True)
        print("在头显的「Studio 同步」输入配对码并选择采集。保持窗口打开；Ctrl+C 关闭。\n",flush=True)
        server.serve_forever(poll_interval=.4)
    except KeyboardInterrupt:
        print("\n停止接收。若有处理进行中，等它结束可保留结果…",flush=True)
    finally:
        if server: server.server_close()
        if installed:
            with contextlib.suppress(OSError,ValueError,subprocess.SubprocessError): adb_call(adb,"-s",serial,"reverse","--remove",remote)
        jobs.close()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Studio 头显连接未启动：{exc}",file=sys.stderr)
        raise SystemExit(1)
