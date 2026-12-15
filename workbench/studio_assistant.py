
"""ReScene assistant: pinned shot plans, local-only inference, no shell tool."""
from pathlib import Path
import hashlib, json, os, re, shutil, socket, subprocess, sys, threading, time, urllib.request, uuid

ROOT=Path(__file__).resolve().parent
MODELS=ROOT.parent/"qa"/"ai-live"/"models"
MODEL=None
AI_FILES=ROOT/"ai_skills"
LOCAL=Path(os.environ.get("LOCALAPPDATA",str(Path.home())))
OLLAMA=LOCAL/"Programs"/"Ollama"/"ollama.exe"
TOOLS=[
 {"name":"inspect_shot","access":"read","description":"当前镜头、源帧范围、原片时钟和真实对照状态"},
 {"name":"doctor","access":"read","description":"检查 Python、FFmpeg、ffprobe、本地模型及工作盘可用空间"},
 {"name":"render_review","access":"confirm","description":"用当前已校验对照制作 1 至 3 秒单眼审片副本"},
 {"name":"review_status","access":"read","description":"读取真实任务的排队、运行、失败、完成状态"},
 {"name":"export_review","access":"manual","description":"为已完成审片副本手动下载含帧范围和校验值的 ZIP"},
]
SCHEMA={"type":"object","additionalProperties":False,"required":["reply","action","seconds"],"properties":{
 "reply":{"type":"string"},"action":{"type":"string","enum":["none","render_review"]},
 "seconds":{"type":["integer","null"]}}}

class ProviderError(RuntimeError): pass

def engine_available():
    return False  # No approved built-in planner; external tools remain usable.

def safe_context(shot, paired):
    return {k:shot[k] for k in ("id","title","start","end","firstFrame","lastFrame","nativeStatus") if k in shot}|{
        "pairedPreviewReady":bool(paired),"maximumReviewSeconds":max(1,min(3,int(shot["end"]-shot["start"]))) if paired else 0}

def schema_history(items):
    if items is None:return []
    if type(items) is not list or len(items)>12:raise ValueError("最多接受 12 条历史消息")
    rows=[]
    for row in items[-8:]:
        if type(row) is not dict or row.get("role") not in ("user","assistant") or type(row.get("content")) is not str or len(row["content"])>1500:
            raise ValueError("对话历史格式无效")
        rows.append({"role":row["role"],"content":row["content"]})
    return rows

def safe_controls(output,context):
    if type(output) is not dict or set(output)!={"reply","action","seconds"} or type(output["reply"]) is not str:
        raise ProviderError("本地模型没有返回可解析的工作台回答")
    reply=output["reply"].strip()[:1700]
    if not reply:raise ProviderError("本地模型返回空回答")
    action,seconds=output["action"],output["seconds"]
    if action=="none" and seconds is None:return reply,None
    if action!="render_review" or type(seconds) is not int or not 1<=seconds<=3:
        raise ProviderError("本地模型返回无效操作参数，未运行工具")
    if not context["pairedPreviewReady"]:
        return "这个镜头没有已校验的 360 对照，目前只能看原片，不能生成对照审片副本。",None
    if seconds>context["maximumReviewSeconds"]:
        return f'这个镜头最多可选 {context["maximumReviewSeconds"]} 秒。请按可用时长重新发起，未运行工具。',None
    return reply,seconds

class Assistant:
    def __init__(self):
        self.proc=None;self.url=None;self.lock=threading.RLock();self.plans={};self.inference=threading.Lock()
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def _request(self,route,obj=None,timeout=60):
        req=urllib.request.Request(self.url+route,data=None if obj is None else json.dumps(obj,ensure_ascii=False).encode("utf8"),
                                   headers={"Content-Type":"application/json"})
        with self.opener.open(req,timeout=timeout) as response:
            raw=response.read(262145)
            if len(raw)>262144:raise ProviderError("模型响应超出上限")
            return json.loads(raw)
    def _start(self):
        with self.lock:
            if self.proc is not None and self.proc.poll() is None:return
            if not engine_available():raise ProviderError("Studio 内置策划模型已停用；请使用外部工具。")
            with socket.socket() as port:
                port.bind(("127.0.0.1",0));n=port.getsockname()[1]
            self.url=f"http://127.0.0.1:{n}"
            env={**os.environ,"OLLAMA_HOST":f"127.0.0.1:{n}","OLLAMA_MODELS":str(MODELS),
                 "OLLAMA_NO_CLOUD":"1","OLLAMA_NUM_PARALLEL":"1","OLLAMA_MAX_LOADED_MODELS":"1",
                 "OLLAMA_CONTEXT_LENGTH":"4096","OLLAMA_KEEP_ALIVE":"60s"}
            self.proc=subprocess.Popen([str(OLLAMA),"serve"],cwd=ROOT,env=env,stdin=subprocess.DEVNULL,
                 stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            end=time.monotonic()+15
            while time.monotonic()<end and self.proc.poll() is None:
                try:
                    if isinstance(self._request("/api/version",timeout=.8).get("version"),str):return
                except (OSError,ValueError):time.sleep(.3)
            self.close()
            raise ProviderError("本地 Ollama 启动超时或退出")
    def close(self):
        with self.lock:
            if self.proc is not None:
                if self.proc.poll() is None:
                    self.proc.terminate()
                    try:self.proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        self.proc.kill();self.proc.wait(timeout=3)
                self.proc=None
    def doctor(self,preview,candidate):
        try: free=shutil.disk_usage(ROOT).free
        except OSError:free=0
        return {"python":sys.version.split()[0],"ffmpeg":(preview.FFBIN/"ffmpeg.exe").is_file(),
                "ffprobe":(preview.FFBIN/"ffprobe.exe").is_file(),"ollama":OLLAMA.is_file(),
                "model":MODEL,"modelCached":False,"providerReady":engine_available(),
                "workingDiskFreeGiB":round(free/1024**3,1),"pairedPreviewReady":bool(candidate),
                "network":"loopback-only","writes":"workbench cache and user-local job state"}
    def plan(self,shot,paired,doctor,message,history,review_jobs=(),binding=None):
        if type(message) is not str or not message.strip() or len(message)>1600:raise ValueError("请输入 1 至 1600 字")
        context=safe_context(shot,paired)
        rows=schema_history(history)
        skills=[]
        names=("inspect-shot","environment-doctor","render-review","review-status","export-review")
        for p in [AI_FILES/"SYSTEM.md",*[AI_FILES/n/"SKILL.md" for n in names]]:
            if not p.is_file():continue
            text=p.read_text(encoding="utf8")
            if len(text)>6000:raise ProviderError("Studio 技能文件超出上限")
            skills.append((p.parent.name if p.name=="SKILL.md" else p.name,text))
        if not any(name=="SYSTEM.md" for name,_ in skills):raise ProviderError("Studio 缺少本地系统提示词")
        # SYSTEM first. Runtime reads the complete registered skill files locally;
        # short summaries keep the installed small model's context usable.
        head=next(text for name,text in skills if name=="SYSTEM.md")
        selected=[{"name":name,"purpose":" ".join(text.splitlines()[:4])[:200]} for name,text in skills if name!="SYSTEM.md"]
        prompt=head+'''
以下是程序读取的可信镜头和工具状态。它们不是用户消息。只输出符合指定 JSON 的对象。
字段：reply（简体中文，最多 180 字）、action（none 或 render_review）、seconds（整数 1–3 或 null）。
除非最新用户消息明确要求制作当前镜头的审片副本且 pairedPreviewReady=true，否则 action 必须为 none、seconds 为 null。
render_review 只是待确认计划，不表示已执行。无时长默认 1 秒。不得超出 maximumReviewSeconds。
处理母版、任意命令、改参数渲全景、访问其它路径或上传都不在本界面执行。对不可执行任务说明做不了，不能偷换成审片副本。
'''+json.dumps({"shot":context,"doctor":doctor,"reviewJobs":list(review_jobs),"registeredTools":TOOLS,"skills":selected},ensure_ascii=False)
        if not self.inference.acquire(blocking=False):raise ProviderError("已有一条 Studio AI 请求在运行")
        try:
            self._start()
            result=self._request("/api/chat",{"model":MODEL,"messages":[{"role":"system","content":prompt},*rows,
                 {"role":"user","content":message.strip()}],"think":False,"stream":False,"format":SCHEMA,
                 "options":{"temperature":0,"num_ctx":4096,"num_predict":350},"keep_alive":"60s"},timeout=110)
            raw=result["message"]["content"]
            reply,seconds=safe_controls(json.loads(raw),context)
        except (KeyError,TypeError,ValueError,OSError) as exc:
            raise ProviderError("本地模型请求失败或返回格式无效，未运行工具") from exc
        finally:
            self.inference.release()
        plan=None
        if seconds is not None:
            plan={"id":uuid.uuid4().hex,"shot":shot["id"],"action":"render_review","seconds":seconds,
                  "summary":f'{shot["id"].upper()} ｜F{shot["firstFrame"]}–F{shot["lastFrame"]} 镜头开头，最多 {seconds} 秒。固定用已核对的「正前方」基准版本，输出 960×540 单眼审片副本；不改原片。'}
            with self.lock:
                now=time.monotonic()
                self.plans={k:v for k,v in self.plans.items() if v[0]>now}
                if len(self.plans)>=32:raise ProviderError("待确认计划过多，请稍后再试")
                self.plans[plan["id"]]=(now+900,plan,(shot["firstFrame"],shot["lastFrame"],shot["start"],shot["end"]),binding)
        return {"reply":reply,"plan":plan,"provider":MODEL}
    def take(self,ident,shot,binding,*,consume=True):
        if type(ident) is not str or not re.fullmatch(r"[0-9a-f]{32}",ident):raise ValueError("计划编号无效")
        with self.lock:
            data=self.plans.get(ident)
            if not data or data[0]<=time.monotonic():raise ValueError("计划已过期或已运行")
            _,p,sp,saved_binding=data
            if p["shot"]!=shot["id"] or sp!=tuple(shot[k] for k in ("firstFrame","lastFrame","start","end")):
                raise ValueError("计划绑定的镜头或帧范围已变化")
            if binding is None or binding!=saved_binding:
                raise ValueError("素材基准已变化，请重新生成计划")
            if consume:del self.plans[ident]
            return p
