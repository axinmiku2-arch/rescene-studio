"""ReScene Studio local, scoped MCP bridge. UTF-8 JSON-RPC over stdio only."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone

HERE = Path(__file__).resolve().parent
CORE = HERE / "studio_core.py"
VERSIONS = ("2025-11-25","2025-06-18","2025-03-26","2024-11-05")
SERVER_VERSION = "0.1.0"
MAX_MESSAGE = 262144
MAX_TREE = 50000
PLAN_SECONDS = 300
MAX_JOBS = 64
REPARSE = getattr(stat,"FILE_ATTRIBUTE_REPARSE_POINT",1024)
RESERVED = re.compile(r"^(?:CON|PRN|AUX|NUL|CLOCK\$|COM[1-9¹²³]|LPT[1-9¹²³])(?:[.]|$)", re.I)
IDENT = re.compile(r"^[a-z][a-z0-9-]{0,59}$")
OUTPUT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
TOK = re.compile(r"^[0-9a-f]{32}$")
FILE_TYPES = {
    "spatial-photo":{".jpg",".jpeg",".png",".webp",".tif",".tiff"},
    "stereo-video":{".mp4"},
    "beyond-frame":{".mp4"},
    "theatre-package":{".mp4"},
    "panorama-photo":{".zip",".json",".jpg",".jpeg",".png"},
    "reconstruction":{".zip",".ply"},
    "reconstruction-preview":{".zip",".ply"},
    "exchange-import":{".jpg",".jpeg",".png",".webp",".tif",".tiff",".exr",".mp4",
                       ".mov",".mkv",".avi",".m4v",".wav",".aac",".flac",".ply",
                       ".splat",".spz",".glb",".gltf",".obj",".zip"},
}
FILE_TYPES["exchange-export"]=FILE_TYPES["exchange-import"]
VIDEO_TYPES={"stereo-video","beyond-frame","theatre-package"}
SAFE_MANIFESTS={
    "exchange-import":("capture.json","manifest.json","exchange-receipt.json"),
    "exchange-export":("exchange.json","exchange-receipt.json"),
    "reconstruction":("result.json",),
    "reconstruction-preview":("result.json",),
    "panorama-photo":("result.json","manifest.json"),
    "beyond-frame":("projection.json",),
    "theatre-package":("Theatre.rscene/manifest.json",),
    "spatial-photo":("manifest.json","stereo-result.json","result.json"),
    "stereo-video":("manifest.json","stereo-result.json","result.json"),
}

class Invalid(Exception):
    pass

def checked(ok, msg):
    if not ok:
        raise Invalid(msg)

def utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def rel_parts(s):
    checked(type(s) is str and 1<=len(s)<=480,"Provide a relative input path")
    parts=s.replace("\\","/").split("/")
    for p in parts:
        checked(p and p not in (".","..") and p[-1] not in ". " and not p.startswith(".")
                and not RESERVED.match(p) and not any(ord(c)<32 or c in ':*?"<>|' for c in p),
                "Unsafe relative path; no absolute paths, traversal, hidden entries, or device names")
    return parts

def nodup(pairs):
    out={}
    for k,v in pairs:
        if k in out: raise Invalid("Duplicate JSON key")
        out[k]=v
    return out

def constant(_):
    raise Invalid("Invalid non-finite JSON number")

def linked(p):
    st=p.lstat()
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st,"st_file_attributes",0)&REPARSE)

def check_path(p):
    for cur in [*reversed(p.parents),p]:
        checked(not linked(cur),"Links and junctions are not allowed")
    return p

def root_arg(path):
    if not path: return None
    p=Path(path)
    checked(p.is_absolute() and not str(p).startswith(("\\\\","//")) and ".." not in p.parts,
            "Workspace roots must be absolute local directories")
    checked(not p.samefile(p.anchor),"Do not scope an entire drive")
    check_path(p)
    checked(p.is_dir(),"Workspace root must be an existing directory")
    return p.resolve(strict=True)

def scope_input(root, rel):
    checked(root is not None,"No input workspace has been configured")
    p=root.joinpath(*rel_parts(rel))
    try:
        check_path(p)
        p=p.resolve(strict=True)
    except OSError as exc:
        raise Invalid("Selected input is unavailable in the configured workspace") from exc
    checked(p.is_relative_to(root) and p!=root and (p.is_file() or p.is_dir()),
            "Selected input is outside the configured workspace")
    return p

def scope_output(root, leaf):
    checked(root is not None,"No output workspace has been configured")
    checked(type(leaf) is str and OUTPUT.fullmatch(leaf) and not leaf.endswith(".") and not RESERVED.match(leaf),
            "Output must be a single safe folder name under the configured output workspace")
    check_path(root)
    p=root/leaf
    checked(not os.path.lexists(p),"Output already exists; overwrite is disabled")
    return p

def scan_directory(p):
    total=0
    def failed(_):
        raise Invalid("Input directory cannot be fully checked")
    for base, dirs, files in os.walk(p,followlinks=False,onerror=failed):
        for name in dirs+files:
            total+=1
            checked(total<=MAX_TREE,"Input directory exceeds the entry limit")
            item=Path(base)/name
            checked(not linked(item),"Input directory contains a link or reparse point")
            mode=item.stat().st_mode
            checked(stat.S_ISDIR(mode) or stat.S_ISREG(mode),"Non-regular input entry")

def validate_media(workflow,p,kind,deep):
    if kind=="file":
        checked(p.is_file(),"This workflow requires a local media file")
    if kind=="directory":
        checked(p.is_dir(),"This workflow requires a source directory")
    if p.is_file():
        checked(p.suffix.lower() in FILE_TYPES[workflow] and p.stat().st_size>0,
                "Unsupported or empty local input for this workflow")
        if workflow in VIDEO_TYPES:
            with p.open("rb") as f:
                checked(f.read(12)[4:8]==b"ftyp","Expected a local MP4 file")
    elif deep:
        scan_directory(p)

def strings(value, fields):
    return {k:v for k,v in value.items() if k in fields and isinstance(v,str)}

def tools_schema(fields, required=()):
    return {"type":"object","additionalProperties":False,"properties":fields,"required":list(required)}

STR={"type":"string","minLength":1}
PLAN_PROPS={
    "workflow":STR.copy(),
    "input":{**STR,"description":"Relative path within configured input workspace; never an absolute path."},
    "output":{**STR,"description":"A new leaf directory name within configured output workspace."},
    "options":{"type":"object","additionalProperties":{"type":"string"}}
}
TOOLS=[
    {"name":"studio_catalog","description":"List real Studio workflow IDs, parameter choices and availability. Does not enumerate personal files.",
     "inputSchema":tools_schema({}),"annotations":{"readOnlyHint":True,"openWorldHint":False}},
    {"name":"studio_plan_workflow","description":"Validate scoped local workflow parameters and prepare a short-lived, single-use plan. No jobs start.",
     "inputSchema":tools_schema(PLAN_PROPS,("workflow","input","output")),
     "annotations":{"readOnlyHint":True,"openWorldHint":False}},
    {"name":"studio_start_workflow","description":"Start a local Studio workflow from a previously validated plan. Use only after user authorized the operation. Never overwrites files or uploads materials.",
     "inputSchema":tools_schema({"plan_id":STR,"confirm":{"type":"boolean"}},("plan_id","confirm")),
     "annotations":{"readOnlyHint":False,"destructiveHint":False,"idempotentHint":False,"openWorldHint":False}},
    {"name":"studio_job_status","description":"Return status of this connection's Studio job and safe result-manifest names; no logs or source file contents.",
     "inputSchema":tools_schema({"job_id":STR},("job_id",)),
     "annotations":{"readOnlyHint":True,"openWorldHint":False}},
]

def load_core():
    spec=importlib.util.spec_from_file_location("rescene_core_bridge",CORE)
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

def safe_fields(fields):
    result=[]
    for field in fields:
        key=field.get("key")
        choices=field.get("choices")
        default=field.get("default")
        if (type(key) is str and IDENT.fullmatch(key) and type(choices) is list and
            0<len(choices)<=64 and all(type(c) is str and re.fullmatch(r"[A-Za-z0-9_.-]{0,80}",c) for c in choices)
            and default in choices):
            result.append({"key":key,"label":str(field.get("label",key))[:160],
                           "choices":choices,"default":default})
    return result

def as_content(value,is_error=False):
    return {"content":[{"type":"text","text":json.dumps(value,ensure_ascii=False,separators=(",",":"))}],
            "isError":is_error}

class Server:
    def __init__(self, conf):
        self.src=root_arg(conf.input_root)
        self.dst=root_arg(conf.output_root)
        self.enabled=set(conf.enable_workflow)
        self.writes=conf.enable_run
        checked(not self.src or not self.dst or (self.src!=self.dst and self.src not in self.dst.parents
                and self.dst not in self.src.parents),"Input and output workspaces must not overlap or contain each other")
        checked(not self.writes or self.src and self.dst and self.enabled,
                "To run jobs, configure separate input/output scopes and explicitly enable each workflow")
        checked(self.enabled<=FILE_TYPES.keys(),"Unknown enabled workflow")
        self.core=load_core()
        self.state="new"
        self.plans={}
        self.jobs={}
        self.live=False
        self.lock=threading.Lock()

    def catalog(self):
        inv=self.core.inventory()
        rows=[]
        for e in inv.get("workflows",[]):
            ident=e.get("id")
            if ident not in FILE_TYPES: continue
            source_kind=e.get("input_kind","either")
            rows.append({**strings(e,{"id","title","description","availability"}),
                         "input_kind":source_kind if source_kind in ("file","directory","either") else "either",
                         "parameters":safe_fields(e.get("fields",[])),
                         "run_enabled":self.writes and ident in self.enabled})
        return {"version":inv.get("version","unknown"),"execution_enabled":self.writes,
                "configured_input":self.src is not None,"configured_output":self.dst is not None,
                "workflows":rows}

    def plan(self,a):
        checked(set(a)>=PLAN_PROPS.keys()-{"options"} and set(a)<=PLAN_PROPS.keys(),"Invalid plan arguments")
        work=a["workflow"]
        checked(type(work) is str and work in FILE_TYPES,"Unknown workflow")
        row=next((x for x in self.catalog()["workflows"] if x["id"]==work),None)
        checked(row is not None and row["availability"]!="missing","Workflow is not installed locally")
        opts=a.get("options",{})
        allowed={x["key"]:x["choices"] for x in row["parameters"]}
        checked(type(opts) is dict and len(opts)<=32 and all(k in allowed and type(v) is str and v in allowed[k] for k,v in opts.items()),
                "Parameter is not on the Studio workflow's fixed choice list")
        params={f["key"]:opts.get(f["key"],f["default"]) for f in row["parameters"]}
        src=scope_input(self.src,a["input"])
        scope_output(self.dst,a["output"])
        validate_media(work,src,row["input_kind"],False)
        cfg={"workflow":work,"input":"/".join(rel_parts(a["input"])),"output":a["output"],
             "options":params,"input_kind":row["input_kind"]}
        now=time.monotonic()
        self.plans={x:y for x,y in self.plans.items() if now-y[0]<PLAN_SECONDS}
        checked(len(self.plans)<MAX_JOBS,"Too many pending plans; retry after they expire")
        key=uuid.uuid4().hex
        self.plans[key]=(now,cfg)
        return {"plan_id":key,**cfg,"expires_in_seconds":PLAN_SECONDS,"run_enabled":row["run_enabled"],"started":False}

    def start(self,a):
        checked(set(a)=={"plan_id","confirm"} and a["confirm"] is True,"Explicit confirmation is required")
        checked(self.writes,"Execution is disabled in this server configuration")
        key=a["plan_id"]
        checked(type(key) is str and TOK.fullmatch(key) and key in self.plans,"Unknown or used plan")
        then,job=self.plans[key]
        checked(time.monotonic()-then<PLAN_SECONDS,"Plan expired; request a new plan")
        work=job["workflow"]
        checked(work in self.enabled,"This workflow was not enabled by the operator")
        with self.lock:
            checked(not self.live,"A Studio job is already running on this connection")
            checked(len(self.jobs)<MAX_JOBS,"Connection job limit reached; reconnect to start more jobs")
            src=scope_input(self.src,job["input"])
            dest=scope_output(self.dst,job["output"])
            validate_media(work,src,job["input_kind"],True)
            self.plans.pop(key)
            identity=uuid.uuid4().hex
            self.jobs[identity]={"job_id":identity,"workflow":work,"stage":"accepted",
                                 "output":job["output"],"accepted_utc":utc()}
            self.live=True
        thread=threading.Thread(target=self.worker,args=(identity,job,src,dest),name="StudioJob")
        try:
            thread.start()
        except RuntimeError:
            with self.lock:
                self.live=False
                self.jobs[identity]["stage"]="failed"
            raise Invalid("Could not create a local job worker")
        return {"job_id":identity,"workflow":work,"stage":"accepted","output":job["output"]}

    def worker(self,ident,job,src,dest):
        code=None
        stages=()
        stage="failed"
        with self.lock:
            self.jobs[ident].update(stage="running",started_utc=utc())
        try:
            check_path(src)
            scope_output(self.dst,job["output"])
            work=job["workflow"]
            argv=[sys.executable,"-I","-B",str(CORE),"run","--workflow",work,
                  "--input",str(src),"--output",str(dest)]
            for k,v in job["options"].items():
                argv+=["--option",k+"="+v]
            env={**os.environ,"HF_HUB_OFFLINE":"1","TRANSFORMERS_OFFLINE":"1",
                 "PYTHONDONTWRITEBYTECODE":"1","PIP_NO_INDEX":"1"}
            # User paths and core logs never leave this process on stdout.
            with subprocess.Popen(argv,cwd=HERE,env=env,stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                  creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),
                                  close_fds=True) as proc:
                code=proc.wait()
            if dest.is_dir() and not linked(dest):
                stages=tuple(f for f in SAFE_MANIFESTS.get(work,()) if self.safe_manifest(dest,f))
                if any(dest.iterdir()):
                    stage="completed" if code==0 else "preview_only" if code==2 and work=="panorama-photo" else "failed"
        except (OSError,Invalid,RuntimeError):
            stage="failed"
        finally:
            with self.lock:
                self.jobs[ident].update(stage=stage,exit_code=code,result_manifests=stages,finished_utc=utc())
                self.live=False

    @staticmethod
    def safe_manifest(root,name):
        try:
            return check_path(root.joinpath(*name.split("/"))).is_file()
        except (OSError,Invalid):
            return False

    def status(self,a):
        checked(set(a)=={"job_id"} and type(a["job_id"]) is str,"Invalid job status arguments")
        with self.lock:
            checked(a["job_id"] in self.jobs,"Unknown job for this connection")
            return dict(self.jobs[a["job_id"]])

    def call(self,p):
        checked(type(p) is dict and not set(p)-{"name","arguments","_meta"},"Invalid tool request")
        name,args=p.get("name"),p.get("arguments",{})
        checked(type(args) is dict,"Tool arguments must be an object")
        if name=="studio_catalog":
            checked(not args,"Catalog takes no arguments")
            return self.catalog()
        if name=="studio_plan_workflow": return self.plan(args)
        if name=="studio_start_workflow": return self.start(args)
        if name=="studio_job_status": return self.status(args)
        raise Invalid("Unknown Studio tool")

    def process(self,req):
        def err(code,msg,ident=None):
            return {"jsonrpc":"2.0","id":ident,"error":{"code":code,"message":msg}}
        if type(req) is not dict or req.get("jsonrpc")!="2.0" or type(req.get("method")) is not str:
            return err(-32600,"Invalid Request")
        ident=req.get("id")
        if "id" in req and type(ident) not in (int,str):
            return err(-32600,"Invalid request ID")
        method,p=req["method"],req.get("params",{})
        if "id" not in req:
            if method=="notifications/initialized" and self.state=="negotiated":
                self.state="ready"
            return None
        if type(p) is not dict:
            return err(-32602,"Invalid params",ident)
        def ok(result):
            return {"jsonrpc":"2.0","id":ident,"result":result}
        if method=="initialize" and self.state=="new":
            offered=p.get("protocolVersion")
            if type(offered) is not str:
                return err(-32602,"Invalid protocolVersion",ident)
            self.state="negotiated"
            return ok({"protocolVersion":offered if offered in VERSIONS else VERSIONS[0],
                       "capabilities":{"tools":{"listChanged":False}},
                       "serverInfo":{"name":"rescene-studio","version":SERVER_VERSION},
                       "instructions":"Local Studio only. Use catalog, then plan, then start only if user authorized."})
        if method=="ping":
            return ok({})
        if self.state!="ready":
            return err(-32002,"Complete initialization first",ident)
        if method=="tools/list":
            return ok({"tools":TOOLS})
        if method=="tools/call":
            try:
                return ok(as_content(self.call(p)))
            except Invalid as exc:
                return ok(as_content({"ok":False,"error":str(exc)},True))
            except (OSError,ValueError,TypeError,RuntimeError,KeyError):
                return ok(as_content({"ok":False,"error":"Local Studio check failed"},True))
        return err(-32601,"Method not found",ident)

def serve(server):
    src,dst=sys.stdin.buffer,sys.stdout.buffer
    while True:
        line=src.readline(MAX_MESSAGE+1)
        if not line: break
        try:
            checked(len(line)<=MAX_MESSAGE and line.endswith(b"\n"),"Invalid message framing")
            req=json.loads(line.decode("utf-8"),object_pairs_hook=nodup,parse_constant=constant)
        except (ValueError,Invalid,UnicodeError,RecursionError):
            oversized=len(line)>MAX_MESSAGE
            if oversized and not line.endswith(b"\n"):
                while True:
                    tail=src.readline(MAX_MESSAGE+1)
                    if not tail or tail.endswith(b"\n"): break
            reply={"jsonrpc":"2.0","id":None,"error":{"code":-32700,"message":"Parse error"}}
        else:
            reply=server.process(req)
        if reply is not None:
            try:
                dst.write((json.dumps(reply,ensure_ascii=True,separators=(",",":"))+"\n").encode("utf-8"))
                dst.flush()
            except BrokenPipeError:
                break

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-root",help="Explicit local workspace root for source files")
    parser.add_argument("--output-root",help="Separate explicit local root for new results")
    parser.add_argument("--enable-run",action="store_true",help="Enable local execution with trusted scopes")
    parser.add_argument("--enable-workflow",action="append",default=[],help="Allow one fixed workflow ID (repeatable)")
    args=parser.parse_args()
    try:
        serve(Server(args))
    except (Invalid,OSError,ImportError) as exc:
        # Do not disclose configured filesystem paths to the host process.
        print("ReScene Studio MCP failed: "+(str(exc) if isinstance(exc,Invalid) else "local configuration unavailable"),
              file=sys.stderr)
        return 2
    return 0

if __name__=="__main__":
    raise SystemExit(main())
