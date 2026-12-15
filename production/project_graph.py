"""Local Studio project manifests. No dispatch or shell execution."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import hashlib
from functools import lru_cache
from fractions import Fraction
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile
from threading import RLock
import uuid

DIRS=("01_Source","02_Analysis","03_Storyboard","04_Production","05_Masters","06_Exports","07_Cache","08_Logs")
VIDEO_EXT={".mp4",".mov",".mkv",".m4v",".webm"}
LAYOUTS={"unknown","planar","erp-mono","erp-tb"}
ERP_WIDTHS={960,1920,3840,5760,7680}
LIMIT=12_000_000
MAX_NODES=512
MAX_JOBS=1000
PROJECT_ID=re.compile(r"p-[0-9a-f]{24}\Z")
REPARSE=getattr(stat,"FILE_ATTRIBUTE_REPARSE_POINT",1024)
LOCK=RLock()
RANGE_KEYS=("firstFrame","lastFrame","startTick","endTickExclusive","timeBase")
SOURCE_KEYS=("name","relativePath","bytes","mtimeNs","sha256")
JOB_ID=re.compile(r"job-[0-9a-f]{32}\Z")


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _guard(path):
    """Check all existing ancestors, without resolving through a link."""
    for part in [*reversed(path.parents),path]:
        try:
            info=part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info,"st_file_attributes",0)&REPARSE:
            raise ValueError("project folder or file cannot use a symbolic link or junction")
    return path


def _id(value):
    if type(value) is not str or PROJECT_ID.fullmatch(value) is None:
        raise ValueError("invalid project ID")
    return value


def _text(value, maximum, field, allow_empty=False):
    if not isinstance(value,str) or len(value)>maximum or "\x00" in value:
        raise ValueError(f"invalid {field}")
    value=value.strip()
    if not value and not allow_empty:
        raise ValueError(f"missing {field}")
    return value


def _dimensions(width,height,layout="unknown"):
    if any(type(v) is not int or v<256 or v>8192 or v%2 for v in (width,height)):
        raise ValueError("width/height must be even integers 256-8192")
    if width*height>67_108_864:
        raise ValueError("render size exceeds cap")
    if layout in {"erp-mono","erp-tb"} and (width not in ERP_WIDTHS or height!=(width//2 if layout=="erp-mono" else width)):
        raise ValueError("resolution does not match the declared ERP layout and supported width")
    return {"width":width,"height":height}


def _content(row, update=False):
    result={}
    for key,cap in (("title",96),("instructions",2500),("prompt",4000)):
        if key in row:
            result[key]=_text(row[key],cap,key,allow_empty=key!="title")
    if "checklist" in row:
        values=row["checklist"]
        if not isinstance(values,list) or len(values)>30:
            raise ValueError("checklist expected a list with at most 30 items")
        result["checklist"]=[_text(x,360,"checklist item") for x in values]
    return result


def _parse_segments(segments):
    if not isinstance(segments,(tuple,list)) or not 1<=len(segments)<=MAX_NODES:
        raise ValueError("source index needs one to 512 explicit frame ranges")
    output=[]; previous_frame=0; previous_tick=None
    for r in segments:
        if not isinstance(r,dict):
            raise ValueError("invalid source index range")
        def get(*keys):
            return next((r[k] for k in keys if k in r),None)
        first=get("firstFrame","first_frame","startFrame","start_frame","frameStart")
        last=get("lastFrame","last_frame","endFrame","end_frame","frameEnd")
        start=get("startTick","start_tick","startPts","start_pts")
        end=get("endTickExclusive","end_tick_exclusive","endPtsExclusive","end_pts_exclusive","end_pts")
        clock=get("timeBase","time_base")
        if type(first) is not int or type(last) is not int or not previous_frame<first<=last<=2**31-1:
            raise ValueError("source ranges must be ascending positive inclusive and nonoverlapping")
        y={"firstFrame":first,"lastFrame":last}
        if any(x is not None for x in (start,end,clock)):
            if type(start) is not int or type(end) is not int or not 0<=start<end<=2**63-1:
                raise ValueError("invalid original time interval")
            if type(clock) is not str or not re.fullmatch(r"[1-9][0-9]{0,8}/[1-9][0-9]{0,8}",clock):
                raise ValueError("original time base must be a rational string")
            if previous_tick is not None and previous_tick[0]==clock and start<previous_tick[1]:
                raise ValueError("source presentation intervals overlap")
            y.update(startTick=start,endTickExclusive=end,timeBase=clock)
            previous_tick=clock,end
        previous_frame=last
        output.append((y,_content(r)))
    return output


def _node(ident,stage,title,deps,checklist,instructions,prompt="",metadata=None):
    return {"id":ident,"stage":stage,"title":title,"dependsOn":deps,"checklist":checklist,
            "instructions":instructions,"prompt":prompt,"status":"draft","width":None,"height":None,
            **(metadata if metadata else {})}


def _ranges_match(a,b):
    return isinstance(a,dict) and isinstance(b,dict) and all(a.get(k)==b.get(k) for k in RANGE_KEYS)


def _source_match(a,b):
    return isinstance(a,dict) and isinstance(b,dict) and all(a.get(k)==b.get(k) for k in SOURCE_KEYS)


def _stat_key(path):
    st=path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_size<=0:
        raise ValueError("expected a nonempty regular media file")
    return st.st_size,st.st_mtime_ns,st.st_ctime_ns,st.st_ino


def _read_sha(filename,signature):
    path=_guard(Path(filename))
    if _stat_key(path)!=signature:
        raise ValueError("media file changed before verification")
    with path.open("rb") as f:
        digest=hashlib.file_digest(f,"sha256").hexdigest()
    if _stat_key(path)!=signature:
        raise ValueError("media file changed during verification")
    return digest


_cached_sha=lru_cache(maxsize=40)(_read_sha)


def _sha(path,*,fresh=False):
    digest=_read_sha if fresh else _cached_sha
    return digest(os.fspath(path),_stat_key(path))


def _branch_summary(j):
    return {"jobId":j["id"],"revision":j["revision"],"artifact":j.get("artifact"),"proof":j.get("proof"),
            "source":dict(j.get("source") or {}),"shot":{k:j["shot"][k] for k in RANGE_KEYS if k in j.get("shot",{})},
            "resolution":dict(j.get("resolution") or {}),"finishedAt":j.get("updatedAt"),
            "detail":j.get("detail")}


def _effective(doc):
    for n in doc["nodes"]:
        dims=n["resolutionOverride"] or doc["resolution"]
        n.update(width=dims["width"],height=dims["height"],effectiveResolution=dict(dims))
        if n["stage"]!="shot-render":
            continue
        incumbent=n.get("adopted")
        branches=[]
        jobs=[j for j in doc["jobs"] if j.get("nodeId")==n["id"] and j.get("status")=="done" and j.get("artifact")]
        adopted_id=(incumbent or {}).get("jobId")
        adopted_pos=next((i for i,j in enumerate(jobs) if j["id"]==adopted_id),-1)
        n["adoptedReady"]=bool(n.get("artifact"))
        for i,j in enumerate(jobs):
            branch=_branch_summary(j)
            is_adopted=j["id"]==adopted_id and n["adoptedReady"]
            eligible=bool(doc.get("_sourceCurrent")) and _source_match(j.get("source"),doc.get("source")) and _ranges_match(j.get("shot"),n)
            branch["eligible"]=bool(eligible and j.get("proof"))
            branch["status"]="adopted" if is_adopted else "available" if branch["eligible"] else "ineligible"
            branch["pending"]=branch["status"]=="available" and i>adopted_pos
            branches.append(branch)
        n["branches"]=branches
        n["candidate"]=next((j for j in reversed(branches) if j["pending"]),None)
        n["awaitingAdoption"]=n["candidate"] is not None
    doc.pop("_sourceCurrent",None)
    return doc


class Store:
    def __init__(self,root):
        raw=os.path.abspath(os.fspath(root))
        self.root=_guard(Path(raw))

    def project_dir(self,project_id):
        return _guard(self.root/_id(project_id))

    def _manifest(self,project_id):
        return _guard(self.project_dir(project_id)/"project.json")

    def _load(self,project_id):
        path=self._manifest(project_id)
        if not path.is_file():
            raise ValueError("unknown project")
        if path.stat().st_size>LIMIT:
            raise ValueError("project manifest exceeds limit")
        doc=json.loads(path.read_text(encoding="utf-8"))
        if doc.get("id")!=project_id or doc.get("schema")!="rescene.production.v1":
            raise ValueError("project manifest does not match project")
        self._migrate_branches(doc)
        return doc

    def _save(self,doc):
        doc["updatedAt"]=_now()
        out=self._manifest(doc["id"])
        stored={k:v for k,v in doc.items() if not k.startswith("_")}
        blob=(json.dumps(stored,ensure_ascii=False,allow_nan=False,indent=2)+"\n").encode("utf8")
        if len(blob)>LIMIT:
            raise ValueError("project state exceeds limit")
        with NamedTemporaryFile(prefix=".project-",suffix=".tmp",dir=out.parent,delete=False) as f:
            temp=Path(f.name)
            f.write(blob);f.flush();os.fsync(f.fileno())
        try:
            _guard(out)
            os.replace(temp,out)
        finally:
            temp.unlink(missing_ok=True)
        return _effective(doc)

    def create(self,title,width=5760,height=5760,*,layout="unknown"):
        title=_text(title,100,"project title")
        if type(layout) is not str or layout not in LAYOUTS:
            raise ValueError("unknown input layout")
        res=_dimensions(width,height,layout)
        with LOCK:
            _guard(self.root).mkdir(parents=True,exist_ok=True)
            ident="p-"+uuid.uuid4().hex[:24]
            folder=self.project_dir(ident)
            folder.mkdir(exist_ok=False)
            for name in DIRS:
                _guard(folder/name).mkdir(exist_ok=False)
            (_guard(folder/"01_Source"/"HOW_TO_IMPORT.txt")).write_text(
                "把一个原片文件复制到本目录（MP4、MOV、MKV、M4V 或 WebM），然后返回工作站点击“启动审片”。\n"
                "不要把剪辑副本或多个素材同时放入。Studio 不会改写此处的原片。\n",encoding="utf8")
            doc={"schema":"rescene.production.v1","id":ident,"title":title,"createdAt":_now(),
                 "rootName":ident,"sourceDirectory":"01_Source","directories":list(DIRS),
                 "resolution":res,"layout":layout,"source":None,"revision":1,"approvedRevision":None,
                 "adoptionGeneration":0,"nodes":[],"jobs":[]}
            return self._save(doc)

    def list(self):
        with LOCK:
            if not _guard(self.root).is_dir():
                return []
            out=[]
            for p in self.root.iterdir():
                if PROJECT_ID.fullmatch(p.name) is None:
                    continue
                try:
                    doc=self._load(p.name)
                except (OSError,ValueError,KeyError,TypeError):
                    continue
                out.append({k:doc[k] for k in ("id","title","updatedAt","createdAt","source","resolution","layout","revision","approvedRevision")}|{
                           "nodeCount":len(doc["nodes"]),"jobCount":len(doc["jobs"])})
            return sorted(out,key=lambda d:d["updatedAt"],reverse=True)

    def read(self,project_id):
        with LOCK:
            return _effective(self._load(project_id))

    def discover_source(self,project_id):
        """Return exactly one original media file under 01_Source, never a user path."""
        with LOCK:
            self._load(project_id)
            return self._find_source(project_id)

    def _find_source(self,project_id):
        folder=_guard(self.project_dir(project_id)/"01_Source")
        if not folder.is_dir():
            raise ValueError("源素材目录缺失")
        files=[]
        for child in folder.iterdir():
            if child.suffix.lower() not in VIDEO_EXT:
                continue
            child=_guard(child)
            if not child.is_file():
                continue
            info=child.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_size<1:
                raise ValueError("原片是空文件或特殊文件")
            files.append(child)
        if len(files)!=1:
            raise ValueError("请将恰好一个非空原片放到 01_Source 文件夹")
        return files[0]

    def _master_file(self,project_id,supplied,suffix):
        root=self.project_dir(project_id)
        p=Path(supplied)
        path=Path(os.path.abspath(os.fspath(p if p.is_absolute() else root/p)))
        if not path.is_relative_to(root/"05_Masters") or path.suffix.lower()!=suffix:
            raise ValueError("candidate is outside the project masters directory or has wrong type")
        _stat_key(_guard(path))
        return path

    def _matching_input(self,doc,*,verify_hash=False,fresh=False):
        pin=doc.get("source")
        if not isinstance(pin,dict):
            return False
        try:
            original=self._find_source(doc["id"])
            st=original.stat()
            if (original.name,st.st_size,st.st_mtime_ns)!=(pin.get("name"),pin.get("bytes"),pin.get("mtimeNs")):
                return False
            if verify_hash:
                digest=pin.get("sha256")
                return isinstance(digest,str) and _sha(original,fresh=fresh)==digest
            return True
        except (OSError,TypeError,ValueError):
            return False

    def _validate_branch(self,doc,node,job,*,fresh=True):
        if job.get("projectId")!=doc["id"] or job.get("nodeId")!=node["id"] or job.get("status")!="done":
            raise ValueError("branch does not belong to this completed shot")
        if not _ranges_match(node,job.get("shot")) or not _source_match(doc.get("source"),job.get("source")):
            raise ValueError("branch range or source differs from current project")
        if not self._matching_input(doc,verify_hash=True,fresh=fresh):
            raise ValueError("indexed source fingerprint no longer matches")
        path=self._master_file(doc["id"],job.get("artifact"),".mp4")
        canonical=path.with_suffix(".provenance.json")
        proof=self._master_file(doc["id"],job.get("proof") or canonical,".json")
        if canonical!=proof or proof.stat().st_size>262144:
            raise ValueError("candidate sidecar is invalid")
        evidence=json.loads(proof.read_text(encoding="utf-8-sig"))
        if not isinstance(evidence,dict) or evidence.get("schema")!="rescene.360-candidate.v1" or evidence.get("name")!=path.name:
            raise ValueError("candidate provenance does not name this output")
        src=evidence.get("source",{}); tgt=evidence.get("target",{}); verify=evidence.get("verification",{})
        if not all(isinstance(x,dict) for x in (src,tgt,verify)):
            raise ValueError("candidate provenance is incomplete")
        pin=job["source"];shot=job["shot"];size=job["resolution"]
        if (src.get("name")!=pin["name"] or src.get("sha256")!=pin.get("sha256") or
            (src.get("start_frame"),src.get("end_frame"))!=(shot["firstFrame"]-1,shot["lastFrame"]-1) or
            (src.get("start_pts"),src.get("end_pts"))!=(shot.get("startTick"),shot.get("endTickExclusive")) or
            Fraction(src.get("time_base","0"))!=Fraction(shot.get("timeBase","0"))):
            raise ValueError("candidate provenance does not match verified source range")
        if ((tgt.get("width"),tgt.get("height"))!=(size["width"],size["height"]) or
            tgt.get("layout")!=doc.get("layout") or tgt.get("codec")!="hevc" or tgt.get("pix_fmt")!="yuv420p10le" or
            tgt.get("projection")!="equirectangular" or tgt.get("final_frame_end_matches") is not True or
            tgt.get("frame_count")!=shot["lastFrame"]-shot["firstFrame"]+1 or verify.get("exact_display_pts") is not True):
            raise ValueError("candidate proof failed geometry or presentation clock")
        if evidence.get("sha256")!=_sha(path,fresh=fresh):
            raise ValueError("candidate file has changed")
        base=self.project_dir(doc["id"])
        return path.relative_to(base).as_posix(),proof.relative_to(base).as_posix()

    def _migrate_branches(self,doc):
        """Compatibility: a proven old incumbent is selectable exactly as it was."""
        doc.setdefault("adoptionGeneration",0)
        doc["_sourceCurrent"]=self._matching_input(doc)
        root=self.project_dir(doc["id"])
        for j in doc["jobs"]:
            if j.get("status")!="done" or not j.get("artifact"):
                continue
            if not j.get("proof"):
                try:
                    original=self._master_file(doc["id"],j["artifact"],".mp4")
                    sidecar=self._master_file(doc["id"],original.with_suffix(".provenance.json"),".json")
                    j["proof"]=sidecar.relative_to(root).as_posix()
                except (OSError,TypeError,ValueError):
                    pass
        for n in doc["nodes"]:
            if n["stage"]!="shot-render":
                continue
            # Only a missing field signifies a pre-branch manifest. A None field
            # is explicit, and must not auto-adopt a new job now or on reopening.
            if "adopted" not in n:
                n["adopted"]=None
                old=n.get("artifact")
                if old:
                    j=next((j for j in reversed(doc["jobs"]) if j.get("nodeId")==n["id"] and j.get("artifact")==old),None)
                    if j is not None:
                        try:
                            artifact,proof=self._validate_branch(doc,n,j,fresh=False)
                        except (OSError,KeyError,TypeError,ValueError,ZeroDivisionError):
                            pass
                        else:
                            n["adopted"]=_branch_summary(j)|{"artifact":artifact,"proof":proof,
                                                          "adoptedAt":j.get("updatedAt"),"legacy":True}
            current=n.get("adopted")
            n["artifact"]=None
            prior=next((j for j in doc["jobs"] if current and j.get("id")==current.get("jobId") and
                        j.get("status")=="done" and j.get("nodeId")==n["id"] and j.get("artifact")==current.get("artifact") and
                        j.get("proof")==current.get("proof")),None)
            if current and prior and doc["_sourceCurrent"] and _source_match(prior.get("source"),doc.get("source")) and _ranges_match(prior.get("shot"),n):
                try:
                    self._master_file(doc["id"],current.get("artifact"),".mp4")
                    self._master_file(doc["id"],current.get("proof"),".json")
                except (OSError,TypeError,ValueError):
                    pass
                else:
                    n["artifact"]=current["artifact"]

    def adopt(self,project_id,node_id,job_id):
        if type(job_id) is not str or JOB_ID.fullmatch(job_id) is None:
            raise ValueError("invalid branch job ID")
        with LOCK:
            doc=self._load(project_id)
            n=next((n for n in doc["nodes"] if n["id"]==node_id and n["stage"]=="shot-render"),None)
            j=next((j for j in doc["jobs"] if j["id"]==job_id and j.get("nodeId")==node_id),None)
            if n is None or j is None:
                raise ValueError("unknown candidate branch")
            if any(r["nodeId"]==node_id and r["status"]=="running" for r in doc["jobs"]):
                raise ValueError("cannot adopt while this shot is rendering")
            artifact,proof=self._validate_branch(doc,n,j)
            if (n.get("adopted") or {}).get("jobId")==job_id:
                return _effective(doc)
            j.update(artifact=artifact,proof=proof)
            n["adopted"]=_branch_summary(j)|{"adoptedAt":_now(),"legacy":False}
            n["artifact"]=artifact
            doc["adoptionGeneration"]+=1
            for dep in doc["nodes"]:
                if dep["stage"] in {"assemble","qc"}:
                    dep["status"]="stale"
                    dep["artifact"]=None
            return self._save(doc)

    def build_graph(self,project_id,segments,ai=None,source=None,source_metadata=None):
        ranges=_parse_segments(segments)
        with LOCK:
            doc=self._load(project_id)
            original=self.discover_source(project_id)
            if source is not None and Path(os.path.abspath(os.fspath(source)))!=original:
                raise ValueError("analysis input does not match source folder")
            if any(j["status"]=="running" for j in doc["jobs"]):
                raise ValueError("stop or finish queued work before re-indexing")
            info=original.stat()
            signature={"name":original.name,"relativePath":f"01_Source/{original.name}",
                       "bytes":info.st_size,"mtimeNs":info.st_mtime_ns}
            if source_metadata is not None:
                if not isinstance(source_metadata,dict):raise ValueError("invalid source metadata")
                if source_metadata.get("layout",doc.get("layout","unknown"))!=doc.get("layout","unknown"):
                    raise ValueError("indexed layout differs from project layout")
                if "sha256" in source_metadata:
                    sha=source_metadata["sha256"]
                    if type(sha) is not str or not re.fullmatch(r"[0-9a-f]{64}",sha):
                        raise ValueError("invalid indexed source fingerprint")
                    signature["sha256"]=sha
                for k in ("width","height","frame_count"):
                    if type(source_metadata.get(k)) is int and source_metadata[k]>0:
                        signature[k]=source_metadata[k]
                for k in ("codec","time_base"):
                    if isinstance(source_metadata.get(k),str) and len(source_metadata[k])<=60:
                        signature[k]=source_metadata[k]
            ai={} if ai is None else ai
            if not isinstance(ai,dict) or len(ai)>2*MAX_NODES+4:
                raise ValueError("AI stage notes should be a keyed object")
            for k,v in ai.items():
                if not isinstance(k,str) or not isinstance(v,dict):
                    raise ValueError("invalid AI stage entry")
            nodes=[
                _node("analysis","analysis","原片审阅索引",[],["核对素材与原片时间码","记录可复查的帧区间"],
                      "以实际媒体探测和帧索引为准；没有逐帧视觉证据的段落不声称已观看。"),
                _node("storyboard","storyboard","分镜与制作计划",["analysis"],["检查镜头边界与叙事顺序","记录未确认内容"],
                      "脚本和提示词先审核，再推进镜头渲染。"),
            ]
            render_ids=[]
            for i,(timing,notes) in enumerate(ranges,1):
                prefix=f"shot-{i:04d}"
                p,r=prefix+"-plan",prefix+"-render"
                planned=_node(p,"shot-plan",f"镜头 {i:03d} · 分镜",["storyboard"],
                     ["核对本镜头起止帧","标明现有画面与需要补作的部分"],
                     "剪辑必须保持原片的时间对应。",metadata=timing)
                planned.update(notes)
                nodes.append(planned)
                nodes.append(_node(r,"shot-render",f"镜头 {i:03d} · 360 候选",[p],
                      ["确认合适的 360 原生输入","生成单独候选，保留输入","核验几何、帧率和时间戳"],
                      "仅支持实际已接的处理；无法补绘的空白不可标记为已完成。",metadata=timing))
                render_ids.append(r)
            nodes.extend([
                _node("assemble","assemble","母版组装",render_ids,["核对每段输出规格","核对相邻帧时间与重叠"],
                    "不跨缺段拼接，不把未验收的候选覆盖到母版。"),
                _node("qc","qc","交付验收",["assemble"],["检查输出可解码性","独立检查 360 四向与接缝","复核双目和音轨"],
                    "预览候选和正式母版要分开标记。"),
            ])
            for n in nodes:
                # Only editable descriptions come from the AI. IDs, dependencies and clocks are immutable.
                n.update(_content(ai.get(n["id"],{})))
                n["resolutionOverride"]=None
                n["artifact"]=None
                if n["stage"]=="shot-render":n["adopted"]=None
            nodes[0]["status"]="done"
            doc["nodes"]=nodes;doc["source"]=signature
            doc["_sourceCurrent"]=True
            doc["adoptionGeneration"]+=1
            for j in doc["jobs"]:
                if j["status"] in {"queued","held"}:j["status"]="stale"
            self._bump(doc)
            return self._save(doc)

    def _bump(self,doc):
        doc["revision"]+=1
        doc["approvedRevision"]=None

    def _invalidate(self,doc,changed,touch_changed=True):
        wanted=set(changed)
        while True:
            more={n["id"] for n in doc["nodes"] if wanted.intersection(n["dependsOn"])}
            if more.issubset(wanted):break
            wanted|=more
        if any(j["status"]=="running" and j["nodeId"] in wanted for j in doc["jobs"]):
            raise ValueError("cannot alter a node while it or a dependent task is running")
        for n in doc["nodes"]:
            if n["id"] in wanted and (touch_changed or n["id"] not in changed):
                n["status"]="stale" if n["status"]=="done" or n.get("artifact") else "draft"
                if n["stage"]!="shot-render" or not n.get("adopted"):
                    n["artifact"]=None
        for j in doc["jobs"]:
            if j["status"] in {"queued","held"}:
                # All unstarted jobs must be explicitly approved against the new graph revision.
                j["status"]="stale"
                j["updatedAt"]=_now()
        self._bump(doc)

    def edit_node(self,project_id,node_id,changes):
        if not isinstance(changes,dict) or not changes or not set(changes)<={"title","instructions","prompt","checklist","width","height","resolution"}:
            raise ValueError("only title, instructions, prompt, checklist or resolution may be changed")
        with LOCK:
            doc=self._load(project_id)
            n=next((n for n in doc["nodes"] if n["id"]==node_id),None)
            if n is None:raise ValueError("unknown production node")
            if "resolution" in changes or {"width","height"}.intersection(changes):
                if "resolution" in changes and {"width","height"}.intersection(changes):
                    raise ValueError("supply a resolution object or width/height, not both")
                r=changes.get("resolution") if "resolution" in changes else {x:changes.get(x) for x in ("width","height")}
                if r is None or r=={"width":None,"height":None}:
                    n["resolutionOverride"]=None
                elif isinstance(r,dict) and set(r)=={"width","height"}:
                    n["resolutionOverride"]=_dimensions(r["width"],r["height"],doc.get("layout","unknown"))
                else:
                    raise ValueError("invalid node resolution")
            n.update(_content(changes,True))
            self._invalidate(doc,{node_id})
            return self._save(doc)

    def apply_review_notes(self,project_id,expected_revision,notes):
        if type(notes) is not dict or not notes:raise ValueError("没有可应用的审片节点提示")
        with LOCK:
            doc=self._load(project_id)
            if type(expected_revision) is not int or doc["revision"]!=expected_revision:
                raise ValueError("节点图已改变，请刷新并重新确认")
            selected={n["id"]:n for n in doc["nodes"] if n["stage"] in {"storyboard","shot-plan"}}
            if not set(notes)<=selected.keys():
                raise ValueError("审片只能更新分镜和大纲节点")
            parsed={k:_content(v,True) for k,v in notes.items()}
            self._invalidate(doc,set(parsed))
            for k,v in parsed.items():selected[k].update(v)
            return self._save(doc)

    def set_resolution(self,project_id,width,height):
        with LOCK:
            doc=self._load(project_id)
            res=_dimensions(width,height,doc.get("layout","unknown"))
            if res==doc["resolution"]:return _effective(doc)
            changed={n["id"] for n in doc["nodes"] if n["stage"] in {"shot-render","assemble","qc"} and n["resolutionOverride"] is None}
            doc["resolution"]=res
            self._invalidate(doc,changed)
            return self._save(doc)

    def approve(self,project_id,revision):
        with LOCK:
            doc=self._load(project_id)
            if type(revision) is not int or revision!=doc["revision"] or not doc["nodes"]:
                raise ValueError("review the current graph revision before approving")
            doc["approvedRevision"]=revision
            for n in doc["nodes"]:
                if n["stage"] in {"storyboard","shot-plan"}:
                    n["status"]="approved"
            return self._save(doc)

    def enqueue(self,project_id,node_ids=None):
        with LOCK:
            doc=self._load(project_id)
            if doc["approvedRevision"]!=doc["revision"]:
                raise ValueError("current production graph is not approved")
            if node_ids is None:
                node_ids=[n["id"] for n in doc["nodes"] if n["stage"]=="shot-render" and n["status"]!="done"]
            if not isinstance(node_ids,list) or not node_ids or len(node_ids)>MAX_NODES or any(type(v) is not str for v in node_ids) or len(set(node_ids))!=len(node_ids):
                raise ValueError("invalid production node list")
            nodes={n["id"]:n for n in doc["nodes"] if n["stage"]=="shot-render"}
            if len(doc["jobs"])+len(node_ids)>MAX_JOBS or not set(node_ids)<=nodes.keys():
                raise ValueError("only registered shot-render nodes can be queued")
            if any(j["nodeId"] in node_ids and j["status"] in {"queued","held","running"} for j in doc["jobs"]):
                raise ValueError("selected nodes already have active jobs")
            path=self.discover_source(project_id)
            frozen_source=path.stat()
            if not doc["source"] or (path.name,frozen_source.st_size,frozen_source.st_mtime_ns)!=(doc["source"]["name"],doc["source"]["bytes"],doc["source"]["mtimeNs"]):
                raise ValueError("original file changed since indexing")
            for node_id in node_ids:
                n=nodes[node_id];dims=n["resolutionOverride"] or doc["resolution"]
                n["status"]="queued"
                doc["jobs"].append({"id":"job-"+uuid.uuid4().hex,"nodeId":node_id,"projectId":project_id,
                    "revision":doc["revision"],"createdAt":_now(),"updatedAt":_now(),"status":"queued",
                    "resolution":dict(dims),"source":dict(doc["source"]),
                    "shot":{k:n[k] for k in ("firstFrame","lastFrame","startTick","endTickExclusive","timeBase","prompt","checklist","instructions") if k in n},
                    "detail":None,"artifact":None})
            return self._save(doc)

    def update_job(self,project_id,job_id,status,detail=None,artifact=None,proof=None):
        allowed={"queued":{"held","running","failed","stale"},"held":{"running","failed","stale"},"running":{"done","failed","held"}}
        with LOCK:
            doc=self._load(project_id)
            j=next((j for j in doc["jobs"] if j["id"]==job_id),None)
            if j is None or status not in allowed.get(j["status"],set()):
                raise ValueError("invalid job transition")
            if status=="running":
                if j["revision"]!=doc["revision"] or doc["approvedRevision"]!=j["revision"]:
                    raise ValueError("job does not belong to the approved generation")
                source_path=self.discover_source(project_id)
                stat_source=source_path.stat()
                pin=j["source"]
                if (source_path.name,stat_source.st_size,stat_source.st_mtime_ns)!=(pin["name"],pin["bytes"],pin["mtimeNs"]):
                    raise ValueError("original changed between approval and execution")
            if detail is not None:
                detail=_text(detail,1000,"job detail",True)
            n=next((n for n in doc["nodes"] if n["id"]==j["nodeId"]),None)
            file_string=proof_string=None
            if status=="done":
                if artifact is None or n is None:
                    raise ValueError("completed render requires a real scoped artifact")
                path=self._master_file(project_id,artifact,".mp4")
                root=self.project_dir(project_id)
                file_string=path.relative_to(root).as_posix()
                if any(row.get("artifact")==file_string and row["id"]!=job_id for row in doc["jobs"]):
                    raise ValueError("render branch must have a new output filename")
                proposal={**j,"status":"done","artifact":file_string,"proof":proof}
                file_string,proof_string=self._validate_branch(doc,n,proposal)
            elif artifact is not None or proof is not None:
                raise ValueError("only completed renders may add an artifact or proof")
            j.update(status=status,detail=detail,artifact=file_string,proof=proof_string,updatedAt=_now())
            if n:
                n["status"]=status
                # n.artifact is the current adopted baseline. Rendering and changing
                # job status may never overwrite or clear that selection.
            return self._save(doc)
