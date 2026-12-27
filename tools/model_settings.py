"""本机单个活动模型。界面只读公开字段，试连不落盘。"""
import json
import os
from pathlib import Path
import re
import ssl
import tempfile
import threading
import urllib.request
import urllib.error
from urllib.parse import urlsplit

BASE = "https://api.deepseek.com"
DEFAULT = "deepseek-v4-flash"
LOCK = threading.Lock()


class Invalid(Exception):
    pass


def location():
    if os.name == "nt":
        folder = Path(os.environ["LOCALAPPDATA"]) / "Lemon"
    else:
        folder = Path.home() / "Library/Application Support/com.lemon.desktop.community"
    return folder / "model-settings.json"


def current():
    file = location()
    if file.is_file():
        return validate(json.loads(file.read_text(encoding="utf-8")), {})
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key and os.name == "nt":
        from win_compat import deepseek_key
        key = deepseek_key()
    legacy = file.with_name("deepseek.key")
    if not key and os.name != "nt" and legacy.is_file():
        key = legacy.read_text(encoding="utf-8").strip()
    return dict(provider="deepseek", baseUrl=BASE, model=DEFAULT, key=key)


def validate(data, previous):
    if not isinstance(data, dict) or not all(isinstance(data.get(k,""), str)
            for k in ("provider","baseUrl","model","key")):
        raise Invalid("请检查模型设置。")
    provider = data.get("provider")
    if provider not in ("deepseek", "custom"):
        raise Invalid("请选择模型服务商。")
    url = BASE if provider == "deepseek" else data.get("baseUrl","").strip().rstrip("/")
    url = url.removesuffix("/chat/completions").rstrip("/")
    try:
        parts = urlsplit(url)
        valid = (len(url) <= 512 and re.fullmatch(r"https?://(?:[a-zA-Z0-9.-]+|\[::1\])(?::[0-9]+)?(?:/[a-zA-Z0-9._~/-]*)?",url)
                 and parts.hostname and parts.port != 0 and (parts.scheme == "https" or parts.hostname in ("127.0.0.1","::1","localhost")))
    except ValueError:
        valid = False
    if not valid:
        raise Invalid("请填写 HTTPS 接口地址，不要附带密钥或查询参数。本机可用 http://127.0.0.1。")
    model = data.get("model","").strip()
    if not re.fullmatch(r"[\w.][\w./:@+-]{0,199}", model):
        raise Invalid("请填写正确的模型名称。")
    key = data.get("key","").strip()
    if not key and url == previous.get("baseUrl"):
        key = previous["key"]
    if not key:
        raise Invalid("请去模型设置填写密钥。更换地址后需要重新填写。")
    if not re.fullmatch(r"[!-~]{1,4096}",key):
        raise Invalid("请检查密钥中是否有多余字符。")
    if any(k and len(k)>=6 and (k in url or k in model) for k in (key,previous.get("key"))):
        raise Invalid("请只在密钥栏中填写密钥。")
    return dict(provider=provider,baseUrl=url,model=model,key=key)


def save(cfg):
    path = location()
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as stream:
            json.dump(cfg,stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp,path)
    finally:
        Path(tmp).unlink(missing_ok=True)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def complete(url,key,body,timeout):
    # 试连和剪辑共用传输层，绝不向重定向地址转发凭据。
    handlers = [NoRedirect(), urllib.request.ProxyHandler({})]
    if url.startswith("https:"):
        import truststore
        handlers.append(urllib.request.HTTPSHandler(context=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)))
    req = urllib.request.Request(url, data=json.dumps(body).encode(),headers={
        "Content-Type":"application/json","Authorization":"Bearer "+key})
    with urllib.request.build_opener(*handlers).open(req,timeout=timeout) as res:
        raw = res.read(8*1024*1024)
    result = json.loads(raw)
    if len(key)>=6 and key in json.dumps(result,ensure_ascii=False):
        raise ValueError()
    return result


def handle(action,data):
    try:
        with LOCK:
            cfg = current()
            if action != "get":
                cfg = validate(data,cfg)
            if action == "save":
                save(cfg)
        if action == "test":
            body = dict(model=cfg["model"], messages=[dict(role="user",content="Reply OK")],max_tokens=32)
            if cfg["baseUrl"] == BASE and cfg["model"] == DEFAULT:
                body["thinking"] = {"type":"disabled"}
            res = complete(cfg["baseUrl"]+"/chat/completions",cfg["key"],body,15)
            content = res["choices"][0]["message"]["content"]
            if not isinstance(content,str) or not content.strip():
                raise ValueError()
        return 200, dict(ok=True,provider=cfg["provider"],model=cfg["model"],baseUrl=cfg["baseUrl"],
                         hasKey=bool(cfg["key"]),msg={"get":"","save":"模型设置已保存。","test":"连接成功"}[action])
    except Invalid as exc:
        return 400,dict(ok=False,code="MODEL_INVALID",msg=str(exc))
    except urllib.error.HTTPError as exc:
        msg = {401:"密钥未通过验证。",403:"没有使用此模型的权限。",429:"请求过多或额度不足。",404:"请检查接口地址和模型名称。"}
        return 502,dict(ok=False,code="MODEL_HTTP",msg=msg.get(exc.code,"模型接口拒绝了请求，请检查设置。"))
    except Exception:
        return 502,dict(ok=False,code="MODEL_ERROR",msg="连接失败，请检查地址、模型和网络。" if action=="test" else "无法读写本机模型设置。")
