"""Opt-in loopback model planner. Produces data, never executes or reads media."""
from __future__ import annotations
import argparse
import http.client
import json
import os
import re
import sys
from urllib.parse import urlsplit

from studio_core import WORKFLOWS

ENDPOINT_ENV = "RESCENE_AI_ENDPOINT"
MODEL_ENV = "RESCENE_AI_MODEL"
MAX_PROMPT_BYTES = 8192
MAX_RESPONSE_BYTES = 96 * 1024
MAX_PLAN_BYTES = 8192
LOOPBACK = {"127.0.0.1": "127.0.0.1", "localhost": "127.0.0.1", "::1": "::1"}
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+:/@-]{0,127}\Z")
SELECTABLE = {
    "spatial-photo", "stereo-video", "panorama-photo", "reconstruction",
    "reconstruction-preview", "beyond-frame", "theatre-package",
    "exchange-import", "exchange-export",
}
FILE_REF = re.compile(
    r"(?i)(?:\b(?:file|data):|(?:^|[\s\u4e00-\u9fff(])(?:[a-z]:)|"
    r"[^\s.]\.(?:3gp|aac|avi|avif|bin|bmp|csv|docx?|dng|exr|fbx|flac|gif|glb|gltf|heic|heif|"
    r"jpeg|jpg|json|m4a|mkv|mov|mp[34]|mpeg|obj|pdf|ply|png|psd|rscene|sbs|splat|srt|tar|tiff?|"
    r"ts|usdz?|vtt|wav|webm|webp|wmv|xmp|zip)(?![a-z0-9]))"
)
LONG_TOKEN = re.compile(r"(?i)(?:[a-z0-9+_=.-]{80,})")


class AIError(ValueError):
    pass


def config(endpoint: str | None, model: str | None) -> tuple[str, int, str, str]:
    if not endpoint or not model:
        raise AIError("Configure a local model endpoint and model ID first.")
    if (not endpoint.isascii() or len(endpoint) > 180 or
            any(c.isspace() or ord(c) < 32 for c in endpoint) or "\\" in endpoint):
        raise AIError("Use an explicit loopback HTTP URL with a port and /v1.")
    try:
        u = urlsplit(endpoint)
        port = u.port
        host = LOOPBACK.get(u.hostname or "")
    except ValueError:
        raise AIError("Invalid loopback URL.") from None
    if (u.scheme != "http" or host is None or port is None or port < 1 or
            u.username is not None or u.password is not None or u.query or u.fragment or
            u.path not in ("/v1", "/v1/", "/v1/chat/completions")):
        raise AIError("Only explicit loopback HTTP /v1 endpoints are allowed; no external host, credentials, query or fragment.")
    expected_hosts = {u.hostname, f"[{u.hostname}]"} if u.hostname == "::1" else {u.hostname}
    # Require exact syntactic hostname: no alternate IP spellings, userinfo or encodings.
    if u.netloc.lower() not in {f"{h}:{port}" for h in expected_hosts}:
        raise AIError("Invalid loopback hostname or port.")
    if not MODEL_ID.fullmatch(model):
        raise AIError("Use a plain model ID, not a path, URL, credential, or configuration string.")
    if (model.startswith(("http:", "https:", "file:")) or "://" in model or
            model.startswith(("./", "../")) or re.match(r"^[A-Za-z]:/", model) or ".." in model.split("/")):
        raise AIError("Use a plain model ID, not a path or URL.")
    display_host = f"[{host}]" if host == "::1" else host
    return host, port, f"http://{display_host}:{port}/v1", model


def task_prompt(raw: bytes) -> str:
    if not raw or len(raw) > MAX_PROMPT_BYTES:
        raise AIError(f"Enter a short task description ({MAX_PROMPT_BYTES} UTF-8 bytes maximum).")
    try:
        task = raw.decode("utf-8").strip()
    except UnicodeError:
        raise AIError("Task text must be UTF-8.") from None
    # No files, URLs, shell data, encoded payloads, credentials or chat attachments.
    # ASCII/fullwidth slashes are deliberately disallowed; write e.g. '180 or 360'.
    if (not task or any(ord(c) < 32 and c not in "\r\n\t" for c in task) or
            any(c in task for c in "/\\／＼") or FILE_REF.search(task) or LONG_TOKEN.search(task)):
        raise AIError("Describe the media operation without filenames, file paths, links, credentials, or pasted payloads.")
    return task


def schemas() -> list[dict]:
    # Public capability labels only. Do not pass application inventory, selected media,
    # recent files, source paths, user/project metadata, or executable commands.
    out = []
    for ident, title, desc, input_kind, fields in WORKFLOWS:
        if ident not in SELECTABLE:
            continue
        out.append(dict(workflow=ident, title=title, purpose=desc, input_kind=input_kind,
                        options={x["key"]: {"choices": list(x["choices"]), "default": x["default"]}
                                 for x in fields}))
    return out


def keys_once(pairs):
    d = {}
    for key, val in pairs:
        if key in d:
            raise AIError("The model returned duplicate JSON keys.")
        d[key] = val
    return d


def invalid_constant(_):
    raise AIError("Non-finite model data is not supported.")


def decode_json(data: bytes | str):
    try:
        return json.loads(data, object_pairs_hook=keys_once, parse_constant=invalid_constant)
    except (json.JSONDecodeError, UnicodeError, RecursionError) as exc:
        raise AIError("The model did not return valid JSON.") from None


def validated_plan(content: str) -> dict:
    if not isinstance(content, str) or len(content.encode("utf-8", "replace")) > MAX_PLAN_BYTES:
        raise AIError("The model reply was not a short workflow JSON object.")
    plan = decode_json(content)
    if not isinstance(plan, dict) or set(plan) != {"workflow", "options"}:
        raise AIError("The model must return exactly the workflow and options fields.")
    if not isinstance(plan["workflow"], str):
        raise AIError("Invalid workflow.")
    schema = next((v for v in schemas() if v["workflow"] == plan["workflow"]), None)
    if not schema:
        raise AIError("The model suggested an unsupported workflow.")
    incoming = plan["options"]
    if not isinstance(incoming, dict) or set(incoming) - schema["options"].keys():
        raise AIError("The model suggested an unsupported option.")
    out = {k: s["default"] for k, s in schema["options"].items()}
    for k, v in incoming.items():
        if not isinstance(v, str) or v not in schema["options"][k]["choices"]:
            raise AIError("The model suggested an unsupported option value.")
        out[k] = v
    return {"workflow": plan["workflow"], "options": out}


def suggest(cfg: tuple[str, int, str, str], text: str, timeout=25, connect=http.client.HTTPConnection):
    host, port, _, model = cfg
    policy = (
        "You are a ReScene Studio media workflow planner, not a computer operator. "
        "Pick exactly one available workflow using the attached static schema. Do not output "
        "file paths, shell commands, tool calls, analysis, code, markdown, or additional keys. "
        "Return only one JSON object with the keys workflow and options. Options are JSON string values "
        "from the schema. Omitted options use defaults. If the request does not describe a supported "
        "media job or asks for security testing, privileged access or actions outside this list, return {} "
        "so the client refuses to build a plan. Workflows: " +
        json.dumps(schemas(), ensure_ascii=False, separators=(",", ":"))
    )
    body = json.dumps({"model": model, "temperature": 0, "max_tokens": 384, "stream": False,
                       "messages": [{"role": "system", "content": policy},
                                    {"role": "user", "content": text}]},
                      ensure_ascii=False).encode("utf-8")
    # Direct literal loopback only, so no proxy environment variables, DNS, redirect follow,
    # internet fallback, cookies, key loading, or telemetry are involved.
    connection = connect(host, port, timeout=timeout)
    try:
        connection.request("POST", "/v1/chat/completions", body=body,
                           headers={"Content-Type": "application/json", "Accept": "application/json",
                                    "Connection": "close"})
        response = connection.getresponse()
        if response.status != 200:
            raise AIError(f"Local model returned HTTP {response.status}; no redirect or remote fallback was attempted.")
        if response.getheader("Content-Type", "").split(";",1)[0].strip().lower() != "application/json":
            raise AIError("The local model did not return application/json.")
        received = response.read(MAX_RESPONSE_BYTES + 1)
        if len(received) > MAX_RESPONSE_BYTES:
            raise AIError("The local model response exceeded its size limit.")
    except (OSError, http.client.HTTPException):
        raise AIError("The configured local model server could not be reached or did not finish in time.") from None
    finally:
        connection.close()
    decoded = decode_json(received)
    try:
        choices = decoded["choices"]
        if not isinstance(choices, list) or len(choices) != 1:
            raise AIError("Expected one model reply.")
        message = choices[0]["message"]
        if (choices[0].get("finish_reason") not in ("stop", None) or
                message.get("tool_calls") or message.get("function_call")):
            raise AIError("Truncated replies and tool calls are not accepted.")
        return validated_plan(message["content"])
    except (AttributeError, TypeError, KeyError, IndexError):
        raise AIError("The local model returned an invalid completion envelope.") from None


def self_test():
    cfg = config("http://localhost:11434/v1", "qwen2.5:7b")
    assert cfg[0] == "127.0.0.1" and config("http://[::1]:8000/v1", "foo/bar")[0] == "::1"
    for bad in ("http://example.org:11434/v1","http://127.0.0.2:11434/v1","https://localhost:11434/v1",
                "http://127.0.0.1.evil.test:11434/v1","http://user@localhost:11434/v1","http://localhost:80/v1?x=y"):
        try:
            config(bad, "local")
        except AIError:
            continue
        raise AssertionError("Accepted unsafe endpoint")
    for bad in (r"C:\personal\clip.mp4", "用movie.mp4生成预览", "/var/tmp/a", "https://service.invalid/",
                r"\\user\share\file", "base64 " + "A"*100):
        try:
            task_prompt(bad.encode())
        except AIError:
            continue
        raise AssertionError("Accepted path/payload")
    text = task_prompt("建议生成三秒的立体视频预览。".encode("utf-8"))
    answer = '{"workflow":"stereo-video","options":{"preview-seconds":"3"}}'
    assert validated_plan(answer)["options"]["preview-seconds"] == "3"
    for bad in ('{"workflow":"shell","options":{}}',
                '{"workflow":"stereo-video","options":{"preview-seconds":"999"}}',
                '{"workflow":"stereo-video","options":{"preview-seconds":3}}',
                '{"workflow":"stereo-video","workflow":"beyond-frame","options":{}}',
                '{"workflow":"stereo-video","options":{},"command":"start"}', "{}"):
        try:
            validated_plan(bad)
        except AIError:
            continue
        raise AssertionError("Accepted invalid plan")

    class Response:
        status = 200
        def getheader(self, name, default):
            return "application/json; charset=utf-8"
        def read(self, n):
            return json.dumps({"choices":[{"finish_reason": "stop", "message":{"content": answer}}]}).encode()
    class Transport:
        def __init__(self, host, port, timeout):
            assert (host,port) == ("127.0.0.1",11434) and timeout > 0
        def request(self, method, path, body, headers):
            assert method == "POST" and path == "/v1/chat/completions"
            obj = json.loads(body)
            assert obj["messages"][1]["content"] == text and "Authorization" not in headers
            assert "E:\\" not in obj["messages"][0]["content"] and "ffmpeg_path" not in body.decode()
        def getresponse(self):
            return Response()
        def close(self):
            pass
    assert suggest(cfg,text,connect=Transport)["workflow"]=="stereo-video"
    class RedirectTransport(Transport):
        def getresponse(self):
            response=Response()
            response.status=302
            return response
    try:
        suggest(cfg,text,connect=RedirectTransport)
    except AIError:
        return
    raise AssertionError("Accepted redirect")


def emit(value):
    print(json.dumps(value, ensure_ascii=True), flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=["doctor","plan","validate","self-test"])
    p.add_argument("--endpoint")
    p.add_argument("--model")
    p.add_argument("--timeout", type=int, choices=range(1,61), default=25)
    args=p.parse_args()
    try:
        if args.action=="self-test":
            self_test()
            emit(dict(ok=True,self_test="pass",network_probe=False))
            return 0
        if args.action=="validate":
            try:
                raw=sys.stdin.buffer.read(MAX_PLAN_BYTES + 1).decode("utf-8")
            except UnicodeError:
                raise AIError("Plan JSON must be UTF-8.") from None
            emit(dict(ok=True,plan=validated_plan(raw),confirmation_required=True,executed=False))
            return 0
        endpoint=args.endpoint if args.endpoint is not None else os.environ.get(ENDPOINT_ENV)
        model=args.model if args.model is not None else os.environ.get(MODEL_ENV)
        if args.action=="doctor" and not endpoint and not model:
            emit(dict(ok=True,configured=False,endpoint=None,model=None,network_probe=False))
            return 0
        cfg=config(endpoint,model)
        if args.action=="doctor":
            emit(dict(ok=True,configured=True,endpoint=cfg[2],model=cfg[3],network_probe=False))
            return 0
        text=task_prompt(sys.stdin.buffer.read(MAX_PROMPT_BYTES + 1))
        result=suggest(cfg,text,args.timeout)
        emit(dict(ok=True,plan=result,confirmation_required=True,executed=False))
        return 0
    except AIError as exc:
        emit(dict(ok=False,error=str(exc),executed=False))
        return 2


if __name__=="__main__":
    sys.exit(main())
