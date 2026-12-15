
"""Read-only, by-reference connector to Studio's existing Cosmos review catalog."""
from pathlib import Path
from urllib.parse import urlencode
import json,math,re
from project_graph import _guard
import storyboard_store

WORKBENCH=Path(__file__).resolve().parent.parent/"workbench"
CATALOG=WORKBENCH/"data"/"project.json"
ROWS={"id","title","start","end","firstFrame","lastFrame","startTick","endTickExclusive",
      "status","nativeStatus","reviewStatus","note","reviewResolution"}
VIEWS={"front","left","right","rear"}
MEDIA={"source","review","sourcePoster","reviewPoster","sourceVideo","reviewVideo"}
FIELDS=MEDIA|{"candidateStatus","view","viewYaw","start","end","frames","startFrame","endFrame",
              "reviewView","proxyScope","nominalPts","nominalTick","status","note","sourceKind","reviewKind",
              "sourceLabel","reviewLabel","candidateResolution","proxyWidth","proxyHeight","sourceFrame"}

def _module():
    if not _guard(CATALOG).is_file():raise ValueError("此电脑没有关联旧审片片单")
    import preview
    if Path(preview.__file__).resolve().parent!=WORKBENCH:raise RuntimeError("未找到受信任的本地审片模块")
    return preview
def catalog():
    path=_guard(CATALOG)
    if not path.is_file():return {"available":False,"title":"关联审片","shots":[],"projectKey":"cosmos-catalog"}
    with path.open(encoding="utf-8-sig") as f: doc=json.load(f)
    if not isinstance(doc.get("shots"),list):raise ValueError("审片片单格式有误")
    shots=[]
    for s in doc["shots"]:
        if not isinstance(s,dict) or not re.fullmatch(r"[a-z][a-z0-9-]{0,39}",str(s.get("id",""))):
            raise ValueError("镜头标识无效")
        item={k:v for k,v in s.items() if k in ROWS}
        item["taskStatus"]=("native-candidate" if item.get("nativeStatus")=="candidate" else
              "native-gap" if item.get("nativeStatus")=="missing" else "review-only" if item.get("reviewStatus")=="available" else "source-only")
        shots.append(item)
    if len({s["id"] for s in shots})!=len(shots):raise ValueError("镜头 ID 重复")
    counts={k:sum(q["taskStatus"]==k for q in shots) for k in ("native-candidate","native-gap","review-only","source-only")}
    return {"available":True,"title":"《宇宙末日》","projectKey":"cosmos-catalog","type":"linked-catalog",
            "defaultShot":doc.get("defaultShot"),"shots":shots,"duration":doc.get("duration"),"counts":counts,
            "sourceOnlyCount":counts["source-only"],"referenceOnly":True,
            "notice":"引用现有原片与候选，不复制素材；关联片单的任务说明不是生产队列。"}
def shot_of(ident):
    row=next((s for s in catalog()["shots"] if s["id"]==ident),None)
    if not row:raise ValueError("未找到镜头")
    return row
def shot_tasks(ident):
    s=shot_of(ident);has_pair=s.get("reviewStatus")=="available"
    native=s["taskStatus"]
    def node(id,title,stage,status,dep,lines,ins,prompt):
        return {"id":id,"title":title,"stage":stage,"status":status,"dependsOn":dep,
                "checklist":lines,"instructions":ins,"prompt":prompt}
    frames=f'原片 F{s["firstFrame"]}–F{s["lastFrame"]}'
    nodes=[
       node("index","原片时钟","analysis","done",[],["保留源帧号","保留 1/16000 时钟"],frames+"。索引取自原片。",
            "以原片显示帧时间为准，禁止改帧号或把总览当作单镜头。"),
       node("review","四向审片","storyboard","available" if has_pair else "blocked",["index"],
            ["查看正前、左侧、右侧与后方","确认有无缺口及闪屏"],"用真实成对桌面视口审阅；单眼代理不是头显验收。"
                  if has_pair else "当前区段只有原片，没有可对照的 360 候选。",
            "按输入帧对照，不用单眼代理判定双眼最终质量。"),
    ]
    if native=="native-candidate":
        title,status,action="原生 360 候选","available","保留已核对的 5760 原生候选，先审片，后决定是否需要重制。"
    elif native=="native-gap":
        title,status,action="原生 360 缺口","blocked","可以查看现有审阅版，正式 5760 段缺失；不得直接拼入母版。"
    elif native=="review-only":
        title,status,action="审阅总览","available","总览只用于快速对照，不能与时间重叠的独立镜头一起进入合成。"
    else:
        title,status,action="360 待接入","blocked","只显示原片，未关联该整段的 360 候选。"
    nodes.append(node("native",title,"shot-render",status,["review"],
                      ["核对源帧边界与素材来源","不覆盖已有版本"],action,
                      "只有已核对的原生素材能进入候选制作；未做的画面不得冒充。"))
    nodes.append(node("qc","画面与接缝复核","qc","pending",["native"],
                      ["核对邻接镜头","在目标设备检查双目"],"视觉与头显终验未自动标为完成。",
                      "记录有问题的源帧号与方向，并明确是否影响母版。"))
    return {"shot":s,"nodes":nodes,"referenceOnly":True,
            "storyboard":storyboard_store.intersects(s.get("firstFrame"),s.get("lastFrame"))}

def production_storyboard(project,node_id):
    n=next((q for q in project.get("nodes",[]) if q.get("id")==node_id),None)
    info=project.get("source") or {}
    local_a=(n or {}).get("firstFrame");local_b=(n or {}).get("lastFrame")
    no_match={"available":False,"overlaps":[],"note":"这个生产节点没有已核对的《宇宙末日》历史帧映射。"}
    digest=info.get("sha256")
    index_path=_guard(WORKBENCH/"data"/"native_inputs.json")
    if not isinstance(digest,str) or not re.fullmatch(r"[0-9a-f]{64}",digest) or not index_path.is_file():
        return no_match
    if type(local_a) is not int or type(local_b) is not int or not 1<=local_a<=local_b:
        return no_match
    with index_path.open(encoding="utf-8-sig") as f:refs=json.load(f)
    provenance=[k for k,v in refs.items() if isinstance(v,dict) and v.get("sha256","").lower()==digest]
    for ident in provenance:
        src=shot_of(ident);a,b=src["firstFrame"],src["lastFrame"]
        if info.get("frame_count")!=b-a+1 or local_b>b-a+1:continue
        out=storyboard_store.intersects(a+local_a-1,a+local_b-1)
        return out|{"sourceCatalogShot":ident,"productionFirstFrame":local_a,"productionLastFrame":local_b,
                    "note":"按经过哈希核对的原生候选换算原片帧号。"+out["note"]}
    return no_match
def preview_for(ident,view,seek=None,play=False):
    if view not in VIEWS:raise ValueError("不支持的朝向")
    row=shot_of(ident)
    if seek is not None and (not math.isfinite(seek) or not row["start"]<=seek<row["end"]):
        raise ValueError("定位时间超出当前镜头范围")
    p=_module()
    result=p.preview_for(row,seek,play=play,view=view)
    out={k:v for k,v in result.items() if k in FIELDS}
    for key in MEDIA:
        url=out.get(key)
        if not url:continue
        if not isinstance(url,str) or not url.startswith("/preview/"):raise ValueError("审片缓存地址无效")
        name=url[len("/preview/"):]
        if not p.is_generated_media_name(name):raise ValueError("审片缓存名无效")
        out[key]="/api/catalog-media?"+urlencode({"name":name})
    sf=out.get("sourceFrame")
    if type(sf) is int and row["firstFrame"]<=sf<=row["lastFrame"]:
        ticks=p._ticks()
        out.update(prevPts=ticks[sf-2]/p.CLOCK if sf>row["firstFrame"] else None,
                   nextPts=ticks[sf]/p.CLOCK if sf<row["lastFrame"] else None)
    out.update(shotStart=row["start"],shotEnd=row["end"])
    return out
def media_file(name):
    p=_module()
    if not isinstance(name,str) or not p.is_generated_media_name(name):raise ValueError("审片缓存名无效")
    path=_guard(p.known_media(name))
    if not path.is_file() or path.suffix.lower() not in {".mp4",".png"}:raise FileNotFoundError("审片缓存未生成")
    return path
