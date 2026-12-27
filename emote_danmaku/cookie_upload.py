"""用浏览器 Cookie 直接投稿，不依赖 biliup 的 access_token。

为什么需要这个：biliup 1.3.8 的 ``upload`` 在开始时强制调
``validate_tokens()``，用 ``access_token`` + appkey 签名去 passport 验证。
纯浏览器 Cookie 没有 access_token，必然报 ``-400``。而 biliup 菜单里的
「网页Cookie登录」虽然能换 token，但它要交互式输入，且 confirm 接口在
非浏览器环境下常返回 ``-101``。

所以这里直接走 B 站的 UPOS 投稿链路：

    1. GET  member.bilibili.com/preupload   -> 拿 endpoint / auth / biz_id
    2. POST <endpoint>/<upos_uri>?uploads   -> 拿 upload_id
    3. PUT  分片到 <endpoint>/<upos_uri>?partNumber=N&uploadId=...
    4. POST <endpoint>/<upos_uri>?uploadId=...&name=...  -> 合并分片
    5. POST member.bilibili.com/x/vu/web/add/v3?csrf=...  -> 提交稿件

Cookie 里必须有 SESSDATA 和 bili_jct（bili_jct 就是 csrf）。

UPOS 分片参数约定：``partNumber`` 从 1 开始，``chunk`` 从 0 开始，
``chunks`` 是分片总数，``start``/``end`` 是当前分片的字节起止（end 含）。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36")

DEFAULT_CHUNK_SIZE = 10 * 1024 * 1024
DEFAULT_CONCURRENCY = 3
DEFAULT_PUT_RETRIES = 5
DEFAULT_PUT_BACKOFF = 0.5
COVER_UPLOAD_URL = "https://member.bilibili.com/x/vu/web/cover/up"

#: 必须立即熔断、禁止重试的 B 站错误码
FATAL_CODES = {
    21566: ("B 站限制投稿频率（code 21566）：投稿过于频繁。\n"
            "请等待一段时间（通常几小时到一天）后再试，\n"
            "期间不要反复重投，否则限制会延长。"),
    412: "B 站风控拦截（code 412），请检查网络环境或稍后再试。",
    601: "B 站账号异常（code 601），请检查账号状态或重新登录后再试。",
    -101: "B 站账号未登录或 Cookie 已失效（code -101），请重新登录后再试。",
}

DEFAULT_CHECKPOINT_DIR = (
    Path(__file__).resolve().parent.parent / ".tmp" / "chunks"
)


class CookieUploadError(RuntimeError):
    """Cookie 投稿过程中的可预期错误。"""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class CookieUploadFatalError(CookieUploadError):
    """账号/风控类致命错误，必须立即熔断，禁止重试。"""


class CookieUploadSessionError(CookieUploadError):
    """UPOS 上传会话失效，需要清断点后重建。"""


class CookieUploadCancelled(CookieUploadError):
    """用户取消上传。"""


def _fatal_message(code: int) -> str:
    return FATAL_CODES.get(code, f"B 站返回致命错误 code={code}")


def _check_fatal_response(data: dict) -> None:
    if not isinstance(data, dict):
        return
    code = data.get("code")
    if code is None:
        return
    try:
        icode = int(code)
    except (TypeError, ValueError):
        return
    if icode in FATAL_CODES:
        detail = data.get("message") or data.get("msg") or ""
        msg = _fatal_message(icode)
        if detail:
            msg = f"{msg}（{detail}）"
        raise CookieUploadFatalError(msg, code=icode)


_CTX_CACHE: dict[bool, ssl.SSLContext] = {}


def _ctx(insecure_tls: bool = False):
    """TLS context: system/certifi CA by default, opt-in insecure only."""
    key = bool(insecure_tls)
    cached = _CTX_CACHE.get(key)
    if cached is not None:
        return cached
    if key:
        c = ssl.create_default_context()
        c.check_hostname = False
        c.verify_mode = ssl.CERT_NONE
    else:
        try:
            import certifi  # type: ignore
        except ImportError:
            c = ssl.create_default_context()
        else:
            c = ssl.create_default_context(cafile=certifi.where())
    _CTX_CACHE[key] = c
    return c


class CookieClient:
    """带 Cookie 的极简 HTTP 客户端。"""

    def __init__(self, cookie: str, log=print, insecure_tls: bool = False):
        self.cookie = cookie.strip()
        self.log = log
        self.insecure_tls = bool(insecure_tls)
        self._ssl_ctx = _ctx(self.insecure_tls)
        self.fields = {}
        for part in self.cookie.split(";"):
            if "=" in part:
                k, _, v = part.partition("=")
                self.fields[k.strip()] = v.strip()
        if not self.fields.get("SESSDATA"):
            raise CookieUploadError("Cookie 里缺少 SESSDATA")
        if not self.fields.get("bili_jct"):
            raise CookieUploadError("Cookie 里缺少 bili_jct（提交稿件要用作 csrf）")

    @property
    def csrf(self) -> str:
        return self.fields["bili_jct"]

    def _headers(self, extra: dict | None = None,
                 upos_auth: str = "") -> dict:
        h = {"Cookie": self.cookie, "User-Agent": UA,
             "Referer": "https://member.bilibili.com/platform/upload/video/frame",
             "Origin": "https://member.bilibili.com"}
        if upos_auth:
            # UPOS 的鉴权走这个头，不是 query 参数
            h["X-Upos-Auth"] = upos_auth
        if extra:
            h.update(extra)
        return h

    def _open(self, req: urllib.request.Request, timeout: int):
        return urllib.request.urlopen(req, timeout=timeout,
                                      context=self._ssl_ctx)

    def get_json(self, url: str) -> dict:
        req = urllib.request.Request(url, headers=self._headers())
        with self._open(req, 60) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        _check_fatal_response(data)
        return data

    def post_json(self, url: str, payload: dict) -> dict:
        body = json.dumps(payload).encode()
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers=self._headers({"Content-Type": "application/json"}))
        with self._open(req, 120) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        _check_fatal_response(data)
        return data

    def post_form(self, url: str, form: dict, upos_auth: str = "") -> dict:
        body = urllib.parse.urlencode(form).encode()
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers=self._headers(
                {"Content-Type": "application/x-www-form-urlencoded"},
                upos_auth))
        with self._open(req, 120) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        _check_fatal_response(data)
        return data

    def put_chunk(self, url: str, data: bytes, upos_auth: str = "",
                  retries: int = DEFAULT_PUT_RETRIES,
                  backoff: float = DEFAULT_PUT_BACKOFF,
                  cancel_event=None) -> int:
        """PUT one chunk with exponential-backoff retries."""
        attempts = max(1, int(retries))
        last_exc: Exception | None = None
        for attempt in range(1, attempts + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise CookieUploadCancelled("上传已取消")
            req = urllib.request.Request(
                url, data=data, method="PUT",
                headers=self._headers(upos_auth=upos_auth))
            try:
                with self._open(req, 600) as r:
                    status = r.status
                    raw = r.read()
                if raw:
                    try:
                        payload = json.loads(raw.decode("utf-8", "replace"))
                    except ValueError:
                        payload = None
                    if isinstance(payload, dict):
                        _check_fatal_response(payload)
                        if payload.get("OK") in (0, False):
                            raise CookieUploadError(
                                f"分片上传被服务端拒绝：{payload}")
                return status
            except CookieUploadFatalError:
                raise
            except urllib.error.HTTPError as exc:
                # 400/404/409/410 说明 upload_id 会话已失效，重试无意义
                if exc.code in (400, 404, 409, 410):
                    raise CookieUploadSessionError(
                        f"分片上传会话失效（HTTP {exc.code}）",
                        code=exc.code) from exc
                last_exc = exc
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                last_exc = exc

            if attempt < attempts:
                delay = max(0.0, float(backoff)) * (2 ** (attempt - 1))
                self.log(f"        分片上传失败，{delay:.1f}s 后重试"
                         f"（{attempt}/{attempts}）：{last_exc}")
                if cancel_event is not None and hasattr(cancel_event, "wait"):
                    if cancel_event.wait(delay):
                        raise CookieUploadCancelled("上传已取消")
                else:
                    if delay > 0:
                        time.sleep(delay)
                    if cancel_event is not None and cancel_event.is_set():
                        raise CookieUploadCancelled("上传已取消")
        raise CookieUploadError(
            f"分片上传失败（已重试 {attempts} 次）：{last_exc}")


def preupload(client: CookieClient, filename: str, size: int,
              line: str = "tx") -> dict:
    """第一步：拿上传线路和 auth。"""
    params = {
        "name": filename,
        "size": size,
        "r": "upos",
        "profile": "ugcupos/bup",
        "ssl": "0",
        "version": "2.14.0",
    }
    if line:
        params["line"] = line
    qs = urllib.parse.urlencode(params)
    data = client.get_json(f"https://member.bilibili.com/preupload?{qs}")
    if not data.get("OK"):
        code = data.get("code")
        try:
            icode = int(code) if code is not None else None
        except (TypeError, ValueError):
            icode = None
        if icode in FATAL_CODES:
            raise CookieUploadFatalError(_fatal_message(icode), code=icode)
        raise CookieUploadError(f"preupload 失败：{data}")
    return data


def _pick_endpoint(info: dict, line: str) -> str:
    """从返回的线路里挑一个。line=tx 时优先腾讯云。"""
    eps = info.get("endpoints") or []
    if line:
        key = f"upcdn{line.lower()}"
        for e in eps:
            if key in e.lower():
                return e
    return info.get("endpoint") or (eps[0] if eps else "")


def _chunk_bounds(idx: int, cs: int, size: int) -> tuple[int, int, int]:
    start = (idx - 1) * cs
    length = max(0, min(cs, size - start))
    end = start + length - 1 if length > 0 else start
    return start, length, end


def _checkpoint_path(path: Path, checkpoint_dir: Path | str | None = None) -> Path:
    st = path.stat()
    resolved = str(path.resolve())
    raw = f"{resolved}|{st.st_size}|{st.st_mtime_ns}"
    key = hashlib.sha1(raw.encode("utf-8")).hexdigest()
    base = Path(checkpoint_dir) if checkpoint_dir else DEFAULT_CHECKPOINT_DIR
    return base / f"{key}.json"


def _load_checkpoint(file: Path) -> dict | None:
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if (not data.get("upload_id") or not data.get("upos_uri")
            or not data.get("endpoint")):
        return None
    return data


def _save_checkpoint(file: Path, data: dict) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_name(
        f"{file.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    os.replace(tmp, file)


def _clear_checkpoint(file: Path) -> None:
    try:
        file.unlink()
    except OSError:
        pass


def upload_file(client: CookieClient, path: Path, line: str = "tx",
                chunk_size: int = 0, *,
                concurrency: int = DEFAULT_CONCURRENCY,
                on_progress=None,
                cancel_event=None,
                checkpoint_dir: Path | str | None = None,
                put_retries: int = DEFAULT_PUT_RETRIES,
                retry_backoff: float = DEFAULT_PUT_BACKOFF) -> dict:
    """上传一个文件到 UPOS，返回 B 站需要的 video 描述。

    Supports chunk-level JSON checkpoints: reruns skip completed parts and
    rebuild the upload session automatically if the server invalidates it.
    """
    path = Path(path)
    size = path.stat().st_size
    ckpt_file = _checkpoint_path(path, checkpoint_dir)
    rebuilt = False
    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise CookieUploadCancelled("上传已取消")
        ckpt = _load_checkpoint(ckpt_file)
        try:
            return _upload_file_once(
                client, path, size, line, chunk_size,
                concurrency=concurrency, on_progress=on_progress,
                cancel_event=cancel_event, ckpt=ckpt, ckpt_file=ckpt_file,
                put_retries=put_retries, retry_backoff=retry_backoff)
        except CookieUploadSessionError as exc:
            _clear_checkpoint(ckpt_file)
            if rebuilt:
                raise CookieUploadError(
                    f"上传会话重建后仍失败：{exc}") from exc
            rebuilt = True
            client.log(f"      上传会话已失效，清除断点并重新上传：{exc}")


def _upload_file_once(client: CookieClient, path: Path, size: int,
                      line: str, chunk_size: int, *,
                      concurrency: int, on_progress, cancel_event,
                      ckpt: dict | None, ckpt_file: Path,
                      put_retries: int,
                      retry_backoff: float) -> dict:
    if ckpt is not None:
        upload_id = str(ckpt["upload_id"])
        upos_uri = str(ckpt["upos_uri"])
        endpoint = str(ckpt.get("endpoint") or "")
        auth = str(ckpt.get("auth") or "")
        cs = int(ckpt.get("chunk_size") or DEFAULT_CHUNK_SIZE)
        done_parts: set[int] = set()
        for x in ckpt.get("done_parts") or []:
            try:
                done_parts.add(int(x))
            except (TypeError, ValueError):
                continue
        base = f"{endpoint}/{upos_uri}"
        client.log(f"      发现断点：{path.name} 已完成 "
                   f"{len(done_parts)} 个分片，续传")
    else:
        client.log(f"      预上传：{path.name}（{size / 1048576:.1f} MB）")
        info = preupload(client, path.name, size, line)

        endpoint = _pick_endpoint(info, line)
        if endpoint.startswith("//"):
            endpoint = "https:" + endpoint
        upos_uri = info["upos_uri"].replace("upos://", "")
        auth = info.get("auth", "")
        cs = int(chunk_size or info.get("chunk_size") or 0) or DEFAULT_CHUNK_SIZE

        base = f"{endpoint}/{upos_uri}"

        # 1) 初始化分片上传（鉴权在 X-Upos-Auth 头里）
        init_url = f"{base}?uploads&output=json"
        r = client.post_form(init_url, {}, upos_auth=auth)
        upload_id = r.get("upload_id")
        if not upload_id:
            raise CookieUploadError(f"初始化上传失败：{r}")
        upload_id = str(upload_id)
        done_parts = set()
        client.log(f"      upload_id={upload_id}  分片 {cs / 1048576:.0f} MB")

    total = max(1, (size + cs - 1) // cs)
    done_parts = {p for p in done_parts if 1 <= p <= total}

    ckpt_data = {
        "file_path": str(path.resolve()),
        "file_size": size,
        "file_mtime": path.stat().st_mtime_ns,
        "upload_id": upload_id,
        "upos_uri": upos_uri,
        "endpoint": endpoint,
        "auth": auth,
        "chunk_size": cs,
        "done_parts": sorted(done_parts),
    }
    _save_checkpoint(ckpt_file, ckpt_data)

    remaining = [i for i in range(1, total + 1) if i not in done_parts]
    done_bytes = sum(
        _chunk_bounds(p, cs, size)[1] for p in done_parts
    )
    session_bytes = 0
    started = time.monotonic()
    ckpt_lock = threading.Lock()

    def _put_one(idx: int) -> tuple[int, int]:
        if cancel_event is not None and cancel_event.is_set():
            raise CookieUploadCancelled("上传已取消")
        start, length, end = _chunk_bounds(idx, cs, size)
        with path.open("rb") as fh:
            fh.seek(start)
            chunk = fh.read(length)
        url = (f"{base}?partNumber={idx}&uploadId={upload_id}"
               f"&chunk={idx - 1}&chunks={total}&size={len(chunk)}"
               f"&total={size}&start={start}&end={end}")
        client.put_chunk(url, chunk, upos_auth=auth,
                         retries=put_retries, backoff=retry_backoff,
                         cancel_event=cancel_event)
        return idx, len(chunk)

    if remaining:
        workers = max(1, min(int(concurrency or 1), len(remaining)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            queue = list(remaining)
            pending: dict = {}
            try:
                while queue or pending:
                    while queue and len(pending) < workers:
                        idx = queue.pop(0)
                        pending[pool.submit(_put_one, idx)] = idx
                    done, _ = wait(pending, return_when=FIRST_COMPLETED)
                    first_exc: Exception | None = None
                    for fut in done:
                        pending.pop(fut, None)
                        try:
                            idx, nbytes = fut.result()
                        except Exception as exc:
                            if first_exc is None:
                                first_exc = exc
                            continue
                        with ckpt_lock:
                            done_parts.add(idx)
                            done_bytes += nbytes
                            session_bytes += nbytes
                            ckpt_data["done_parts"] = sorted(done_parts)
                            _save_checkpoint(ckpt_file, ckpt_data)
                            elapsed = max(time.monotonic() - started, 1e-6)
                            speed = (session_bytes / elapsed
                                     if session_bytes else 0.0)
                            remain_bytes = max(0, size - done_bytes)
                            eta = (remain_bytes / speed) if speed > 0 else 0.0
                        client.log(f"        分片 {idx}/{total} 完成"
                                   f"（{done_bytes}/{size}）")
                        if on_progress is not None:
                            on_progress(done_bytes, size, speed, eta)
                    if first_exc is not None:
                        raise first_exc
            except Exception:
                for f in pending:
                    f.cancel()
                raise

    # 3) 合并
    done_url = (f"{base}?uploadId={upload_id}&output=json"
                f"&name={urllib.parse.quote(path.name)}"
                f"&profile=ugcupos%2Fbup")
    r = client.post_form(done_url, {}, upos_auth=auth)
    if not r.get("OK"):
        raise CookieUploadSessionError(f"合并分片失败：{r}")

    _clear_checkpoint(ckpt_file)

    # filename 必须是「UPOS 对象的 key，去掉扩展名」。
    # 带 .mp4 会被判成 21015「视频上传过程出现问题」。
    # title 可选（不给就用文件名），cid 新分P一定不能带。
    key = upos_uri.rsplit("/", 1)[-1]
    if "." in key:
        key = key.rsplit(".", 1)[0]
    return {
        "filename": key,
        "desc": "",
    }


def upload_cover(client: CookieClient, cover: Path | str) -> str:
    """Upload a cover image and return its URL."""
    p = Path(cover)
    raw = p.read_bytes()
    mime = {".png": "image/png", ".webp": "image/webp"}.get(
        p.suffix.lower(), "image/jpeg")
    b64 = base64.b64encode(raw).decode("ascii")
    form = {"cover": f"data:{mime};base64,{b64}", "csrf": client.csrf}
    url = f"{COVER_UPLOAD_URL}?csrf={urllib.parse.quote(client.csrf)}"
    r = client.post_form(url, form)
    if r.get("code") != 0:
        raise CookieUploadError(
            f"封面上传失败：code={r.get('code')} {r.get('message')}")
    data = r.get("data") or {}
    cover_url = data.get("url") or ""
    if not cover_url:
        raise CookieUploadError(f"封面上传返回缺少 url：{r}")
    return cover_url


def submit(client: CookieClient, title: str, videos: list[dict], *,
           tid: int = 130, tag: str = "", desc: str = "", source: str = "",
           cover: str = "", dtime: int | None = None,
           no_reprint: int = 0, copyright_: int = 1,
           extra_fields: dict | None = None) -> dict:
    """最后一步：提交稿件。"""
    payload = {
        "copyright": copyright_,
        "source": source,
        "tid": tid,
        "title": title,
        "desc": desc,
        "tag": tag,
        "videos": videos,
        "cover": cover,
        "no_reprint": no_reprint,
    }
    if dtime:
        payload["dtime"] = dtime
    if extra_fields:
        payload.update(extra_fields)

    ts = int(time.time() * 1000)
    url = (f"https://member.bilibili.com/x/vu/web/add/v3"
           f"?t={ts}&csrf={client.csrf}")
    r = client.post_json(url, payload)
    code = r.get("code")
    if code != 0:
        try:
            icode = int(code) if code is not None else None
        except (TypeError, ValueError):
            icode = None
        if icode in FATAL_CODES:
            raise CookieUploadFatalError(_fatal_message(icode), code=icode)
        raise CookieUploadError(
            f"提交稿件失败：code={code} {r.get('message')}")
    return r.get("data") or {}
