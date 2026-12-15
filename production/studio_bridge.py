
"""Studio external clients. Local loopback, authenticated, structured API/MCP."""
from pathlib import Path
import argparse,base64,hmac,json,os,re,secrets,sys,tempfile,urllib.request,urllib.error
from urllib.parse import urlencode

DIR=Path(os.environ.get("LOCALAPPDATA",str(Path.home()))) / "ReSceneStudio"
DESCRIPTOR=DIR/"production-bridge.json"
OPS={
 "theatre_review_status":("GET","/v1/theatre/review","读原片审片覆盖、提示词和证据帧",{"id":"string"}),
 "theatre_prepare_review":("POST","/v1/theatre/prepare","提取真实指定范围的外部审片帧",{"id":"string"}),
 "theatre_run_local_review":("POST","/v1/theatre/review","调用项目已配置的本机视觉模型审片",{"id":"string"}),
 "theatre_import_review":("POST","/v1/theatre/import","导入与当前源片和审片批次匹配的逐帧分析",{"id":"string","review":"object"}),
 "theatre_import_storyboard":("POST","/v1/theatre/storyboard","导入引用已审帧的分镜和剧本，不自动覆盖现有节点",{"id":"string","storyboard":"object"}),
 "theatre_apply_storyboard":("POST","/v1/theatre/apply","经确认把已核对分镜写入相关节点，不替换制片产物",{"id":"string","revision":"integer"}),
 "media_capabilities":("GET","/v1/mediaflow/capabilities","查看四种本地媒体工作流的依赖、格式和参数",{}),
 "media_jobs":("GET","/v1/mediaflow/jobs","列出本地媒体任务",{}),
 "media_state":("GET","/v1/mediaflow/job","读取本地媒体任务、进度和已登记结果",{"id":"string"}),
 "media_create":("POST","/v1/mediaflow/create","建立本地媒体任务与素材文件夹，不开始计算",{"kind":"string"}),
 "media_start":("POST","/v1/mediaflow/start","使用已放入素材目录的输入显式开始真实计算",{"id":"string"}),
 "list_projects":("GET","/v1/projects","列出本机制片项目",{}),
 "project_state":("GET","/v1/project","读取节点图、原片索引摘要、版本、任务和产物",{"id":"string"}),
 "doctor":("GET","/v1/doctor","读取依赖、模型和硬件检查",{}),
 "storyboard_search":("GET","/v1/storyboard","按编号、标题或画面文字全文查询历史拆片数据库",{}),
 "storyboard_shot":("GET","/v1/storyboard-shot","读取所选历史镜头的画面、正前、侧后、景深和 Shader 方案",{"shot":"string"}),
 "node_storyboard":("GET","/v1/project-storyboard","查询经证明与拆片稿同源的制片节点历史画面说明",{"id":"string","nodeId":"string"}),
 "film_catalog":("GET","/v1/catalog","读取已关联真实项目片单及当前素材状态",{}),
 "film_shot_tasks":("GET","/v1/catalog-shot","读取所选关联镜头的证据任务图",{"shot":"string"}),
 "film_preview":("GET","/v1/catalog-preview","读取同源、同朝向的 360 对照窗口；只访问本地关联素材",{"shot":"string"}),
 "review_versions":("GET","/v1/review-versions","列出选定节点真实可核对的渲染版本",{"id":"string","nodeId":"string"}),
 "review_pair":("POST","/v1/review-pair","为指定真实版本生成同步原片和 360 对照预览，返回本机媒体地址",{"id":"string","nodeId":"string","jobId":"string"}),
 "frame_index":("GET","/v1/index","读取已经分析的真实逐帧索引与镜头区段（分页）",{"id":"string"}),
 "request_frame":("POST","/v1/extract_frame","从已校验原片抽取精确帧，返回本机 JPEG 路径",{"id":"string","frame":"integer"}),
 "wait_status":("GET","/v1/status","读取制片游标；带 after 可等待至多 10 秒的真实任务更新",{"id":"string"}),
 "monitor":("GET","/v1/monitor","任务状态、设备与磁盘测量",{"id":"string"}),
 "create_project":("POST","/v1/projects","建立标准项目和原片目录",{"title":"string","layout":"string"}),
 "scan_source":("POST","/v1/scan","启动真实帧索引、抽帧和策划草案",{"id":"string"}),
 "plan_project":("POST","/v1/plan","基于已落盘的索引重新生成节点计划；会撤销旧审批",{"id":"string"}),
 "set_resolution":("POST","/v1/settings","设定全局输出宽度",{"id":"string","resolution":"integer"}),
 "edit_node":("POST","/v1/node","更新节点及其下游状态；可调提示词、清单、分辨率和 360 色彩参数",{"id":"string","nodeId":"string"}),
 "select_models":("POST","/v1/models","选择本机模型并可提供硬件画像",{"id":"string","models":"array"}),
 "produce":("POST","/v1/produce","以当前 revision 作为明确批准，开始制片；可限定 nodeIds",{"id":"string","revision":"integer"}),
 "adopt_branch":("POST","/v1/adopt","明确将完成的镜头分支并入当前版本；只在用户选择后调用",{"id":"string","nodeId":"string","jobId":"string","revision":"integer"}),
 "assemble_master":("POST","/v1/assemble","尝试合成完整同规格 360 母版候选并保留实际原音轨",{"id":"string","revision":"integer"}),
 "stop_at_boundary":("POST","/v1/stop","要求在安全节点边界暂停",{"id":"string"}),
}
OPTIONAL={
 "theatre_prepare_review":{"firstFrame":{"type":"integer","minimum":1},"count":{"type":"integer","minimum":1,"maximum":48}},
 "theatre_run_local_review":{"firstFrame":{"type":"integer","minimum":1},"count":{"type":"integer","minimum":1,"maximum":48}},
 "media_create":{"options":{"type":"object"}},
 "media_start":{"options":{"type":"object"}},
 "wait_status":{"after":{"type":"string","maxLength":32},"wait":{"type":"integer","minimum":0,"maximum":10}},
 "storyboard_search":{"query":{"type":"string","maxLength":120},"offset":{"type":"integer","minimum":0},
                       "limit":{"type":"integer","minimum":1,"maximum":60}},
 "film_preview":{"view":{"type":"string","enum":["front","left","right","rear"]},"seek":{"type":"number"},"play":{"type":"integer","enum":[0,1]}},
 "review_pair":{"view":{"type":"string","enum":["front","left","right","rear"]},"startFrame":{"type":"integer","minimum":1}},
 "frame_index":{"offset":{"type":"integer","minimum":0},"limit":{"type":"integer","minimum":1,"maximum":1000}},
 "doctor":{"id":{"type":"string"}},
 "create_project":{"resolution":{"type":"integer","enum":[960,1920,3840,5760,7680]}},
 "edit_node":{"title":{"type":"string"},"instructions":{"type":"string"},"prompt":{"type":"string"},
      "checklist":{"type":"array","items":{"type":"string"}},
      "resolution":{"type":["integer","null"],"enum":[None,960,1920,3840,5760,7680]},
      "grade":{"type":"object","additionalProperties":False,"properties":{
          "yaw":{"type":"integer","minimum":-180,"maximum":180},"brightness":{"type":"number","minimum":-.1,"maximum":.1},
          "contrast":{"type":"number","minimum":.85,"maximum":1.15},"saturation":{"type":"number","minimum":.75,"maximum":1.25}}}},
 "select_models":{"profile":{"type":["object","null"]}},
 "produce":{"nodeIds":{"type":"array","items":{"type":"string"},"minItems":1,"uniqueItems":True}},
}
ROUTES={(method,path):"/api"+path[3:] for method,path,_,_ in OPS.values() if path!="/v1/status"}

def spec(name):
    method,path,desc,required=OPS[name]
    props={k:{"type":v} for k,v in required.items()}|OPTIONAL.get(name,{})
    if "models" in props:props["models"]["items"]={"type":"string"}
    if name=="media_create":props["kind"]["enum"]=["stereo-photo","stereo-video","panorama-photo","gaussian"]
    if "layout" in props:props["layout"]["enum"]=["unknown","planar","erp-mono","erp-tb"]
    return {"name":name,"description":desc,"inputSchema":{"type":"object","additionalProperties":False,
                                                           "properties":props,"required":list(required)}}
def openapi():
    paths={"/v1/openapi.json":{"get":{"responses":{"200":{"description":"Local API discovery"}}}},
           "/v1/status":{"get":{"parameters":[{"name":"id","in":"query","required":True,"schema":{"type":"string"}},
                 {"name":"after","in":"query","schema":{"type":"string"}},{"name":"wait","in":"query","schema":{"type":"integer","maximum":10}}],
                 "responses":{"200":{"description":"Project task and jobs snapshot"}}}}}
    for name,(method,path,_,_) in OPS.items():
        s=spec(name); p=s["inputSchema"]
        op={"operationId":name,"description":s["description"],"responses":{"200":{"description":"Success"},
                                                                           "400":{"description":"Invalid or blocked"},
                                                                           "401":{"description":"No authorized local token"}}}
        if method=="GET":
            op["parameters"]=[{"name":k,"in":"query","required":k in p["required"],"schema":v} for k,v in p["properties"].items()]
        else:op["requestBody"]={"required":True,"content":{"application/json":{"schema":p}}}
        paths.setdefault(path,{})[method.lower()]=op
    return {"openapi":"3.1.0","info":{"title":"ReScene Studio Production local bridge","version":"1.0"},
            "security":[{"localToken":[]}],"components":{"securitySchemes":{"localToken":{"type":"http","scheme":"bearer"}}},"paths":paths}

class Bridge:
    def __init__(self,port,descriptor=DESCRIPTOR):
        self.full=secrets.token_urlsafe(32);self.read=secrets.token_urlsafe(32)
        self.port=port;self.descriptor=Path(descriptor)
    def authorize(self,value,post):
        if not isinstance(value,str) or len(value)>170 or not value.startswith("Bearer "):return False
        raw=value[len("Bearer "):]
        if not re.fullmatch(r"[A-Za-z0-9_-]+",raw):return False
        return hmac.compare_digest(raw,self.full) or (not post and hmac.compare_digest(raw,self.read))
    def publish(self):
        f=self.descriptor
        f.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=f.parent,delete=False,mode="w",encoding="utf8") as out:
            p=Path(out.name)
            json.dump({"apiVersion":"v1","endpoint":f"http://127.0.0.1:{self.port}","pid":os.getpid(),
                       "token":self.full,"readToken":self.read},out)
        try:
            if os.name!="nt":p.chmod(0o600)
            os.replace(p,f)
        finally:p.unlink(missing_ok=True)
    def close(self):
        try:
            with self.descriptor.open(encoding="utf8") as f:data=json.load(f)
            if data.get("token")==self.full:self.descriptor.unlink(missing_ok=True)
        except (OSError,ValueError):pass

def client(name,args,*,descriptor=DESCRIPTOR,readonly=False):
    if name not in OPS:raise ValueError("unrecognized Studio operation")
    method,path,_,required=OPS[name]
    if readonly and method!="GET":raise ValueError("read-only Studio client")
    allowed=spec(name)["inputSchema"]["properties"]
    if type(args) is not dict or not set(required)<=args.keys() or not set(args)<=allowed.keys():raise ValueError("invalid tool arguments")
    with Path(descriptor).open(encoding="utf8") as f:login=json.load(f)
    endpoint=login["endpoint"]
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}",endpoint):raise ValueError("invalid loopback endpoint")
    url=endpoint+path
    data=None
    if method=="GET" and args:url+="?"+urlencode(args)
    if method=="POST":data=json.dumps(args,ensure_ascii=False,allow_nan=False).encode("utf8")
    auth=login["readToken" if readonly else "token"]
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),_NoRedirect)
    req=urllib.request.Request(url,method=method,data=data,headers={"Authorization":"Bearer "+auth,"Content-Type":"application/json"})
    try:
        with opener.open(req,timeout=30) as r:
            if r.headers.get_content_type()!="application/json":raise ValueError("unexpected Studio response")
            return json.load(r)
    except urllib.error.HTTPError as exc:
        try:msg=json.loads(exc.read(8192)).get("error","Studio rejected request")
        except (TypeError,ValueError):msg="Studio rejected request"
        raise ValueError(f"HTTP {exc.code}: {msg}") from None

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*_):return None

def stdio(descriptor,readonly):
    for line in sys.stdin:
        try:
            x=json.loads(line);ident=x.get("id")
            if ident is None:continue
            method=x.get("method")
            if method=="initialize":
                result={"protocolVersion":"2024-11-05","capabilities":{"tools":{}},
                        "serverInfo":{"name":"rescene-production","version":"1.0"}}
            elif method=="ping":result={}
            elif method=="tools/list":result={"tools":[spec(n) for n,o in OPS.items() if not readonly or o[0]=="GET"]}
            elif method=="tools/call":
                p=x.get("params",{})
                try:
                    r=client(p.get("name"),p.get("arguments",{}),descriptor=descriptor,readonly=readonly)
                    result={"content":[{"type":"text","text":json.dumps(r,ensure_ascii=False)}]}
                    if p.get("name")=="request_frame":
                        img=Path(r["localPath"])
                        if img.is_file() and not img.is_symlink() and img.suffix.lower()==".jpg" and img.stat().st_size<=2_000_000:
                            result["content"].append({"type":"image","data":base64.b64encode(img.read_bytes()).decode("ascii"),"mimeType":"image/jpeg"})

                except (OSError,ValueError,TypeError,KeyError) as exc:
                    result={"isError":True,"content":[{"type":"text","text":str(exc)}]}
            else:
                print(json.dumps({"jsonrpc":"2.0","id":ident,"error":{"code":-32601,"message":"Method not found"}}),flush=True)
                continue
            print(json.dumps({"jsonrpc":"2.0","id":ident,"result":result},ensure_ascii=False),flush=True)
        except (TypeError,ValueError,AttributeError):
            print('{"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"Invalid request"}}',flush=True)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--mcp",action="store_true");p.add_argument("--readonly",action="store_true")
    p.add_argument("--descriptor",type=Path,default=DESCRIPTOR);p.add_argument("operation",nargs="?",choices=OPS)
    p.add_argument("arguments",nargs="?",default="{}");a=p.parse_args()
    if a.mcp:stdio(a.descriptor,a.readonly)
    elif a.operation:
        try: print(json.dumps(client(a.operation,json.loads(a.arguments),descriptor=a.descriptor,readonly=a.readonly),ensure_ascii=False,indent=2))
        except (OSError,ValueError,KeyError) as exc:p.exit(1,str(exc)+"\n")
    else:p.print_help()
if __name__=="__main__":main()
