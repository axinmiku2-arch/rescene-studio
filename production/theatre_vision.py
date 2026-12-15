"""Exact-frame, bounded visual evidence exchange for Theatre onboarding.

This library does not invoke rendering, infer a model name, start a model server,
or upload to an external provider. Manual external exchange is provenance-bound.
"""
from __future__ import annotations
import base64
from fractions import Fraction
from pathlib import Path
import hashlib, json, os, re, tempfile, time, urllib.request, uuid, zipfile

import media_pipeline as media

MAX_BATCH = 48
MAX_JSON = 512 * 1024
MAX_JPEG = 512 * 1024
MAX_INDEX = 100_000_000
MANIFEST = "manifest.json"
FRAME_RESULT = "frame-review.json"
STORY_RESULT = "storyboard.json"
STORY_SCHEMA = "rescene.theatre-storyboard.v1"
REVIEW_SCHEMA = "rescene.theatre-frame-review.v1"


def _load(path, limit=MAX_JSON):
    p = Path(path)
    media._without_links(p)
    if not p.is_file() or p.stat().st_size > limit:
        raise ValueError("JSON 文件缺失或超出安全大小")
    with p.open("rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError("JSON 文件超出安全大小")
    return json.loads(data, object_pairs_hook=_no_duplicates)


def _no_duplicates(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("JSON 中出现重复字段：" + k[:40])
        out[k] = v
    return out


def _write_new(path, data):
    p = Path(path)
    media._without_links(p.parent)
    if p.exists() or p.is_symlink():
        raise FileExistsError("此版本已经保存，不能覆盖；请使用新的批次")
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_JSON:
        raise ValueError("结果过大")
    with tempfile.TemporaryDirectory(dir=p.parent, prefix=".review-save-") as td:
        tmp = Path(td) / p.name
        tmp.write_bytes(raw)
        media._exclusive_publish(tmp, p)


def _summary(m):
    return {"batchId": m["batchId"], "sourceSha256": m["sourceSha256"], "sourceName": m["sourceName"],
            "start": m["start"], "count": m["count"], "total": m["total"], "timeBase": m["timeBase"],
            "frames": list(m["frames"]), "prompt": m["prompt"]}


def _frame_prompt(m):
    mlabel = f'{m["start"]}–{m["start"] + m["count"] - 1} / {m["total"]}'
    example = json.dumps({"schema": REVIEW_SCHEMA, "batchId": m["batchId"],
                          "sourceSha256": m["sourceSha256"], "observations": [
                            {"frame": m["start"], "description": "实际画面；看不清的写不确定"}
                          ]}, ensure_ascii=False, indent=2)
    return (f"你是 ReScene 无界剧场的原片审片员。请把提供的 ZIP 解包，读取 manifest.json，"
            f"逐一查看 frames 内每张真实画面。当前批次原片显示帧（从 1 起数）：{mlabel}。"
            "只能描述你实际看到的内容：主体、动作、光线、构图或不可分辨之处。"
            "没有发送的帧不能评论；不能根据文件名、剧本或相邻帧替代逐图观看。"
            "每张已提供帧都要输出一个 observation，使用 manifest 对应的 frame 数字；不得省略或重复。"
            "如果没看到完整图片批次，请先说明缺哪些，不要编造。"
            "先只返回如下 JSON，不要加 Markdown：\n" + example)


def storyboard_prompt(workspace):
    m = _manifest(workspace)
    notes = _load(Path(workspace) / FRAME_RESULT)
    expected = json.dumps({"schema": STORY_SCHEMA, "batchId": m["batchId"],
                           "sourceSha256": m["sourceSha256"], "summary": "本批已审范围",
                           "shots":[{"title":"镜头名","startFrame":m["start"],
                                     "endFrame":m["start"] + m["count"] - 1,
                                     "prompt":"本镜制作提示词","tasks":["实际可执行的制作步骤"]}],
                           "script":"仅对本批证据的剧本草案"}, ensure_ascii=False, indent=2)
    context = json.dumps(notes["observations"], ensure_ascii=False)
    return ("基于下面已经逐帧审阅的证据，为这一批生成分镜和剧本草案。镜头范围有序、不重叠，"
            "恰好覆盖本批全部帧。分镜和剧本分别填写，结构为 JSON，不猜测未见全片或对白，"
            "建议性创作与观察事实分开。输出格式：\n" + expected + "\n逐帧证据：\n" +
            context)


def _manifest(workspace):
    w = Path(workspace)
    m = _load(w / MANIFEST)
    if (m.get("schema") != "rescene.theatre-frame-batch.v1" or
        not re.fullmatch(r"batch-[0-9a-f]{32}", str(m.get("batchId"))) or
        not re.fullmatch(r"[0-9a-f]{64}", str(m.get("sourceSha256")))):
        raise ValueError("不是有效审片批次")
    if not all(type(m.get(k)) is int for k in ("start", "count", "total")):
        raise ValueError("批次范围无效")
    if not 1 <= m["count"] <= MAX_BATCH or not 1 <= m["start"] <= m["start"] + m["count"] - 1 <= m["total"]:
        raise ValueError("批次范围无效")
    frames = m.get("frames")
    if type(frames) is not list or len(frames) != m["count"]:
        raise ValueError("批次没有完整帧清单")
    for n, f in enumerate(frames, m["start"]):
        if (type(f) is not dict or f.get("frame") != n or f.get("filename") != f"F{n:08d}.jpg"
                or type(f.get("pts")) is not int or not re.fullmatch(r"[0-9a-f]{64}", str(f.get("sha256")))):
            raise ValueError("批次帧清单无效")
    return m


def _frame_bytes(workspace, row):
    path = Path(workspace) / "frames" / row["filename"]
    media._without_links(path)
    if not path.is_file() or path.stat().st_size > MAX_JPEG:
        raise ValueError("批次画面被修改或丢失")
    with path.open("rb") as f:
        raw = f.read(MAX_JPEG + 1)
    if len(raw) > MAX_JPEG or hashlib.sha256(raw).hexdigest() != row["sha256"]:
        raise ValueError("批次画面被修改或丢失")
    return raw


def prepare(source, index_path, workspace, start=1, count=12):
    """Prepare an immutable display-frame batch, verifying ffmpeg PTS against the index."""
    src = media._source(source)
    index = _load(index_path, MAX_INDEX) if not isinstance(index_path, dict) else index_path
    if type(start) is not int or start < 1 or type(count) is not int or not 1 <= count <= MAX_BATCH:
        raise ValueError(f"开始帧从 1 起，批次限 1–{MAX_BATCH} 帧")
    total = index.get("source", {}).get("frame_count")
    if type(total) is not int or total != len(index.get("frames", [])) or start > total:
        raise ValueError("开始帧超出索引")
    count = min(count, total - start + 1)
    info, records, tb = media._indexed_interval(src, index, start - 1, start + count - 2)
    w = Path(os.path.abspath(workspace))
    media._without_links(w.parent)
    if os.path.lexists(w):
        media._without_links(w)
        if not w.is_dir() or any(w.iterdir()):
            raise FileExistsError("批次目录不空，拒绝覆盖历史证据")
    else:
        w.mkdir()
    before = media._stat_signature(src)
    first = records[0]["pts"]
    stop = records[-1]["end_pts"]
    with tempfile.TemporaryDirectory(dir=w, prefix=".decode-") as td:
        tmp = Path(td)
        _, notes = media._run("ffmpeg", ["-hide_banner", "-nostdin", "-loglevel", "info", "-n",
            *media._seek_args(src, info, first, tb), "-map", "0:v:0", "-an", "-sn", "-dn", "-filter_threads", "2",
            "-vf", f"trim=start_pts={first}:end_pts={stop},scale=640:640:force_original_aspect_ratio=decrease:force_divisible_by=2,showinfo",
            "-fps_mode", "passthrough", "-frames:v", str(count), "-c:v", "mjpeg", "-threads", "1", "-q:v", "3",
            tmp/"img-%03d.jpg"], timeout=120)
        logs = notes.decode("utf-8", "replace")
        got_pts = [int(x) for x in re.findall(r"\bn:\s*\d+\s+pts:\s*(-?\d+)", logs)]
        if got_pts != [f["pts"] for f in records] or len(list(tmp.glob("img-*.jpg"))) != count:
            raise ValueError("解出的 JPEG 与索引显示帧时钟不一致；不发布证据")
        if media._stat_signature(src) != before:
            raise RuntimeError("原片在解码时发生变化；请重新导入")
        rows = []
        for i, rec in enumerate(records, 1):
            frame = start + i - 1
            old = tmp/f"img-{i:03d}.jpg"
            if not old.is_file() or not 10 < old.stat().st_size <= MAX_JPEG:
                raise ValueError("缺少解码画面或 JPEG 超限")
            new = f"F{frame:08d}.jpg"
            old.rename(tmp/new)
            rows.append({"frame": frame, "filename": new, "pts": rec["pts"], "endPts": rec["end_pts"],
                         "sha256": media._sha(tmp/new)})
        dst = w/"frames"
        tmp.rename(dst)
    m = {"schema":"rescene.theatre-frame-batch.v1", "batchId":"batch-"+uuid.uuid4().hex,
         "sourceSha256":info["sha256"], "sourceName":info["name"], "start":start,
         "count":count, "total":total, "timeBase":str(tb), "frames":rows}
    m["prompt"] = _frame_prompt(m)
    _write_new(w/MANIFEST, m)
    return _summary(m)


def bundle(workspace):
    """Produce a local archive for manual transfer; no model or network request."""
    w = Path(workspace)
    m = _manifest(w)
    p = w/"frame-evidence.zip"
    if p.exists():
        media._without_links(p)
        if not p.is_file():
            raise ValueError("帧证据包不是文件")
        with zipfile.ZipFile(p, "r") as existing:
            names = ["manifest.json", "PROMPT.txt"] + [f'frames/{f["filename"]}' for f in m["frames"]]
            if existing.namelist() != names or existing.testzip() is not None:
                raise ValueError("帧证据包已损坏")
            if existing.read("manifest.json") != (w/MANIFEST).read_bytes():
                raise ValueError("帧证据包不匹配")
            for row in m["frames"]:
                if existing.read(f'frames/{row["filename"]}') != _frame_bytes(w, row):
                    raise ValueError("帧证据包不匹配")
        return p
    with tempfile.TemporaryDirectory(dir=w, prefix=".exchange-") as td:
        tmp = Path(td)/p.name
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", (w/MANIFEST).read_bytes())
            z.writestr("PROMPT.txt", m["prompt"].encode("utf-8"))
            for row in m["frames"]:
                z.writestr(f'frames/{row["filename"]}', _frame_bytes(w,row))
        media._exclusive_publish(tmp,p)
    return p


def _claim(payload, m, schema, allowed):
    if type(payload) is not dict or set(payload) != {"schema", "batchId", "sourceSha256", *allowed}:
        raise ValueError("结果字段或格式不正确，请直接粘贴约定 JSON")
    if (payload["schema"] != schema or payload["batchId"] != m["batchId"]
            or payload["sourceSha256"] != m["sourceSha256"]):
        raise ValueError("结果与当前批次或原片指纹不符")


def _txt(value, limit):
    if type(value) is not str or not value.strip() or len(value) > limit:
        raise ValueError(f"文字字段为空或超过 {limit} 字符")
    return value.strip()


def _accept_review(workspace, payload, *, provider, model=None):
    w = Path(workspace)
    m = _manifest(w)
    _claim(payload, m, REVIEW_SCHEMA, {"observations"})
    obs = payload["observations"]
    if type(obs) is not list or len(obs) != m["count"]:
        raise ValueError("结果必须包含批次的每一帧，不能缺少或重复")
    actual = {}
    for row in obs:
        if type(row) is not dict or set(row) != {"frame", "description"} or type(row["frame"]) is not int:
            raise ValueError("逐帧结果字段不正确")
        if row["frame"] in actual:
            raise ValueError("结果中的显示帧重复")
        actual[row["frame"]] = _txt(row["description"], 1600)
    if set(actual) != {row["frame"] for row in m["frames"]}:
        raise ValueError("不允许批次范围外的显示帧")
    saved = {"schema":REVIEW_SCHEMA,"batchId":m["batchId"],"sourceSha256":m["sourceSha256"],
             "provider":provider,"model":model,"observations":[]}
    for row in m["frames"]:
        n = row["frame"]
        _frame_bytes(w,row)
        saved["observations"].append({"frame":n,"pts":row["pts"],"timeBase":m["timeBase"],
                                      "description":actual[n],"imageSha256":row["sha256"]})
    _write_new(w/FRAME_RESULT,saved)
    return saved


def accept_external(workspace, payload):
    # Imported descriptions are externally supplied; seeing them never proves which model saw the images.
    return _accept_review(workspace, payload, provider="manual-external-unverified")


def accept_storyboard(workspace, payload, *, provider="manual-external-unverified", model=None):
    w = Path(workspace)
    m = _manifest(w)
    reviewed = _load(w/FRAME_RESULT)
    if (reviewed.get("batchId") != m["batchId"] or reviewed.get("sourceSha256") != m["sourceSha256"]
        or [r.get("frame") for r in reviewed.get("observations", [])] != [r["frame"] for r in m["frames"]]):
        raise ValueError("先保存本批完整的逐帧结果")
    _claim(payload,m,STORY_SCHEMA,{"summary","shots","script"})
    shots = payload["shots"]
    if type(shots) is not list or not 1 <= len(shots) <= MAX_BATCH:
        raise ValueError("缺少分镜或分镜过多")
    first = m["start"]
    stop = first + m["count"]
    out = []
    for shot in shots:
        if (type(shot) is not dict or set(shot) != {"title","startFrame","endFrame","prompt","tasks"}
            or type(shot["startFrame"]) is not int or type(shot["endFrame"]) is not int
            or shot["startFrame"] != first or not first <= shot["endFrame"] < stop
            or type(shot["tasks"]) is not list or not 1 <= len(shot["tasks"]) <= 10):
            raise ValueError("分镜须有序、无重叠或缺口，只可覆盖已审帧")
        first = shot["endFrame"] + 1
        out.append({"title":_txt(shot["title"],120),"startFrame":shot["startFrame"],"endFrame":shot["endFrame"],
                    "prompt":_txt(shot["prompt"],2400),"tasks":[_txt(t,360) for t in shot["tasks"]]})
    if first != stop:
        raise ValueError("分镜须恰好覆盖本批全部已审帧")
    saved={"schema":STORY_SCHEMA, "batchId":m["batchId"], "sourceSha256":m["sourceSha256"],
           "provider":provider, "model":model, "draft":True, "summary":_txt(payload["summary"],2000),
           "shots":out, "script":_txt(payload["script"],10000)}
    _write_new(w/STORY_RESULT,saved)
    return saved


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise ValueError("模型地址尝试跳转：未发送到任何其他地址")


def validate_provider(model, endpoint):
    if type(model) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,95}",model):
        raise ValueError("须明确填入已安装的视觉模型名")
    if re.search(r"qwen3.{0,8}1[._-]?7b", model, re.I):
        raise ValueError("Qwen3 1.7B 已停用，不是此流程的视觉模型")
    if re.search(r"(?:^|[-:/])cloud(?:$|[-:/])|^https?:",model,re.I):
        raise ValueError("自动流程不允许云模型或远程标签")
    if type(endpoint) is not str or not re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}",endpoint) or int(endpoint.rsplit(":",1)[1]) > 65535:
        raise ValueError("内部模型只允许 http://127.0.0.1:端口；外部 AI 请手动交换")
    return model, endpoint


def _post_json(endpoint, route, data, timeout):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    req = urllib.request.Request(endpoint + route, data=json.dumps(data, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type":"application/json"}, method="POST")
    with opener.open(req,timeout=timeout) as response:
        raw = response.read(MAX_JSON + 1)
    if len(raw) > MAX_JSON:
        raise ValueError("内部模型响应过大")
    parsed = json.loads(raw,object_pairs_hook=_no_duplicates)
    if type(parsed) is not dict:
        raise ValueError("内部模型返回了无效 JSON")
    return parsed


def _model_details(model,endpoint,*,vision):
    info = _post_json(endpoint,"/api/show",{"model":model},15)
    details = info.get("details") if isinstance(info.get("details"),dict) else {}
    metadata = info.get("model_info") if isinstance(info.get("model_info"),dict) else {}
    caps = info.get("capabilities")
    manifest_text = info.get("modelfile") if isinstance(info.get("modelfile"),str) else ""
    if (any(t.get(k) for t in (info,details,metadata) for k in ("remote_model","remote_host","remote_url","cloud"))
            or re.search(r"(?im)^\s*FROM\s+https?://",manifest_text)):
        raise ValueError("检测到远程模型配置；请改用外部手动交换")
    # Block renamed copies as well as the exact retired model tag.
    family = str(details.get("family",""))+" "+str(metadata.get("general.architecture",""))
    size = str(details.get("parameter_size",""))
    params = metadata.get("general.parameter_count")
    if "qwen3" in family.lower() and (size.upper().replace(" ","").startswith("1.7B")
            or (type(params) is int and 1_500_000_000 <= params <= 1_850_000_000)):
        raise ValueError("该标签实际指向已停用的 Qwen3 1.7B")
    if type(caps) is not list or (vision and "vision" not in caps) or (not vision and not {"vision","completion"}.intersection(caps)):
        raise ValueError("本地 Ollama 未确认模型具备所需能力；请安装支持图片输入的视觉模型")


def _ollama(endpoint, data, timeout):
    parsed = _post_json(endpoint,"/api/chat",data,timeout)
    message = parsed.get("message",{})
    result = message.get("content")
    if not isinstance(result,str) or not result.strip():
        raise ValueError("内部模型未返回有效内容")
    return json.loads(result,object_pairs_hook=_no_duplicates)


def _request(model, prompt, schema, image=None):
    msg={"role":"user","content":prompt}
    if image is not None:
        msg["images"]=[base64.b64encode(image).decode("ascii")]
    return {"model":model, "messages":[msg], "stream":False, "keep_alive":"15s",
            "format":schema, "options":{"temperature":0,"num_predict":500 if image is not None else 1600}}


def run_local(workspace, model, endpoint="http://127.0.0.1:11434", progress=None, *, cancelled=None):
    """Run image-bearing calls to an explicitly selected local Ollama model."""
    model, endpoint = validate_provider(model,endpoint)
    w = Path(workspace)
    m = _manifest(w)
    if os.path.lexists(w/FRAME_RESULT):
        raise FileExistsError("此批已审片，不能重复写入")
    _model_details(model,endpoint,vision=True)
    schema = {"type":"object","additionalProperties":False,"required":["description"],
              "properties":{"description":{"type":"string"}}}
    items = []
    until = time.monotonic() + 90*MAX_BATCH
    for row in m["frames"]:
        if cancelled is not None and cancelled():
            raise RuntimeError("用户停在安全边界；未发布不完整批次")
        left = until-time.monotonic()
        if left <= 0:
            raise TimeoutError("逐帧审片超过允许时长")
        image = _frame_bytes(w,row)
        prompt = (f'你正在逐图审片。现在只有一张真实画面，原片显示帧 {row["frame"]}，'
                  '描述能实际看见的主体、动作迹象、光线、构图，不编造声音或前后场景。'
                  '如果不确定请明确说明。只输出 JSON {"description":"..."}。')
        response = _ollama(endpoint, _request(model,prompt,schema,image),min(90,left))
        if type(response) is not dict or set(response) != {"description"}:
            raise ValueError("视觉模型没有返回约定的逐帧字段")
        items.append({"frame":row["frame"],"description":_txt(response["description"],1600)})
        if progress:
            progress(len(items),m["count"])
    p = {"schema":REVIEW_SCHEMA,"batchId":m["batchId"],"sourceSha256":m["sourceSha256"],"observations":items}
    return _accept_review(w,p,provider="local-ollama-vision",model=model)


def run_local_storyboard(workspace, model, endpoint="http://127.0.0.1:11434"):
    model, endpoint = validate_provider(model,endpoint)
    w = Path(workspace)
    if os.path.lexists(w/STORY_RESULT):
        raise FileExistsError("此批分镜已经保存")
    # Keep the batch ID and hash generated by Studio instead of asking the model to copy them.
    _model_details(model,endpoint,vision=False)
    result = _ollama(endpoint,_request(model,storyboard_prompt(w),"json"),100)
    m = _manifest(w)
    if type(result) is not dict or not {"summary","shots","script"}<=set(result):
        raise ValueError("模型未返回完整分镜与剧本字段")
    payload = {k:result[k] for k in ("summary","shots","script")}
    payload.update(schema=STORY_SCHEMA,batchId=m["batchId"],sourceSha256=m["sourceSha256"])
    return accept_storyboard(w,payload,provider="local-ollama-storyboard",model=model)


def status(workspace):
    w = Path(workspace)
    m = _manifest(w)
    review = _load(w/FRAME_RESULT) if (w/FRAME_RESULT).exists() else None
    storyboard = _load(w/STORY_RESULT) if (w/STORY_RESULT).exists() else None
    reviewed = len(review.get("observations", [])) if review else 0
    return _summary(m)|{"reviewed":reviewed,"batchComplete":reviewed==m["count"],
                         "wholeSourceReviewed":reviewed==m["total"] and m["start"]==1,
                         "frameReview":review, "storyboard":storyboard,
                         "storyboardPrompt":storyboard_prompt(w) if review else None}
