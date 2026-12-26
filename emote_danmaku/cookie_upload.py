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
"""

from __future__ import annotations

import json
import ssl
import sys
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36")


class CookieUploadError(RuntimeError):
    """Cookie 投稿过程中的可预期错误。"""


def _ctx():
    """B 站证书在这台机器上校验会随机失败，跳过（只影响本进程）。"""
    c = ssl.create_default_context()
    c.check_hostname = False
    c.verify_mode = ssl.CERT_NONE
    return c


class CookieClient:
    """带 Cookie 的极简 HTTP 客户端。"""

    def __init__(self, cookie: str, log=print):
        self.cookie = cookie.strip()
        self.log = log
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

    def get_json(self, url: str) -> dict:
        req = urllib.request.Request(url, headers=self._headers())
        with urllib.request.urlopen(req, timeout=60, context=_ctx()) as r:
            return json.loads(r.read().decode("utf-8", "replace"))

    def post_json(self, url: str, payload: dict) -> dict:
        body = json.dumps(payload).encode()
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers=self._headers({"Content-Type": "application/json"}))
        with urllib.request.urlopen(req, timeout=120, context=_ctx()) as r:
            return json.loads(r.read().decode("utf-8", "replace"))

    def post_form(self, url: str, form: dict, upos_auth: str = "") -> dict:
        body = urllib.parse.urlencode(form).encode()
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers=self._headers(
                {"Content-Type": "application/x-www-form-urlencoded"},
                upos_auth))
        with urllib.request.urlopen(req, timeout=120, context=_ctx()) as r:
            return json.loads(r.read().decode("utf-8", "replace"))

    def put_chunk(self, url: str, data: bytes, upos_auth: str = "") -> int:
        req = urllib.request.Request(url, data=data, method="PUT",
                                     headers=self._headers(upos_auth=upos_auth))
        with urllib.request.urlopen(req, timeout=600, context=_ctx()) as r:
            return r.status


def preupload(client: CookieClient, filename: str, size: int,
              line: str = "tx") -> dict:
    """第一步：拿上传线路和 auth。"""
    qs = urllib.parse.urlencode({
        "name": filename,
        "size": size,
        "r": "upos",
        "profile": "ugcupos/bup",
        "ssl": "0",
        "version": "2.14.0",
    })
    data = client.get_json(f"https://member.bilibili.com/preupload?{qs}")
    if not data.get("OK"):
        raise CookieUploadError(f"preupload 失败：{data}")
    return data


def _pick_endpoint(info: dict, line: str) -> str:
    """从返回的线路里挑一个。line=tx 时优先腾讯云。"""
    eps = info.get("endpoints") or []
    if line == "tx":
        for e in eps:
            if "upcdntx" in e:
                return e
    return info.get("endpoint") or (eps[0] if eps else "")


def upload_file(client: CookieClient, path: Path, line: str = "tx",
                chunk_size: int = 0) -> dict:
    """上传一个文件到 UPOS，返回 B 站需要的 video 描述。"""
    size = path.stat().st_size
    client.log(f"      预上传：{path.name}（{size / 1048576:.1f} MB）")
    info = preupload(client, path.name, size, line)

    endpoint = _pick_endpoint(info, line)
    if endpoint.startswith("//"):
        endpoint = "https:" + endpoint
    upos_uri = info["upos_uri"].replace("upos://", "")
    auth = info.get("auth", "")
    cs = chunk_size or info.get("chunk_size") or 10 * 1024 * 1024

    base = f"{endpoint}/{upos_uri}"
    put_query = info.get("put_query", "os=upos&profile=ugcupos%2Fbup")

    # 1) 初始化分片上传（鉴权在 X-Upos-Auth 头里）
    init_url = f"{base}?uploads&output=json"
    r = client.post_form(init_url, {}, upos_auth=auth)
    upload_id = r.get("upload_id")
    if not upload_id:
        raise CookieUploadError(f"初始化上传失败：{r}")
    client.log(f"      upload_id={upload_id}  分片 {cs / 1048576:.0f} MB")

    # 2) 逐片上传
    total = (size + cs - 1) // cs
    with path.open("rb") as fh:
        for idx in range(1, total + 1):
            chunk = fh.read(cs)
            url = (f"{base}?partNumber={idx}&uploadId={upload_id}"
                   f"&chunk={idx}&chunks={total}&size={len(chunk)}")
            client.put_chunk(url, chunk, upos_auth=auth)
            client.log(f"        分片 {idx}/{total}")

    # 3) 合并
    done_url = (f"{base}?uploadId={upload_id}&output=json"
                f"&name={urllib.parse.quote(path.name)}"
                f"&profile=ugcupos%2Fbup")
    r = client.post_form(done_url, {}, upos_auth=auth)
    if not r.get("OK"):
        raise CookieUploadError(f"合并分片失败：{r}")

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


def submit(client: CookieClient, title: str, videos: list[dict], *,
           tid: int = 130, tag: str = "", desc: str = "", source: str = "",
           cover: str = "", dtime: int | None = None,
           no_reprint: int = 0, copyright_: int = 1) -> dict:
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

    ts = int(time.time() * 1000)
    url = (f"https://member.bilibili.com/x/vu/web/add/v3"
           f"?t={ts}&csrf={client.csrf}")
    r = client.post_json(url, payload)
    if r.get("code") != 0:
        raise CookieUploadError(
            f"提交稿件失败：code={r.get('code')} {r.get('message')}")
    return r.get("data") or {}
