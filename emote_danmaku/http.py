"""Shared HTTP / TLS / cookie helpers for Bilibili requests.

Centralizes the things every emote source needs:

* a consistent UA / Referer and optional proxy;
* a TLS context that trusts ``certifi`` (or the system CA store) by default,
  with an explicit ``insecure_tls=True`` escape hatch;
* cookie resolution with a fixed priority:
  explicit argument > environment variable > ``config.local.json`` >
  ``config.json`` > biliup's ``cookies.json``;
* structured error classification (``auth_required``, ``risk_control``,
  ``rate_limited``, ``ssl_error``, ``timeout``, ``dependency_missing`` ...).
"""

from __future__ import annotations

import json
import os
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
)
DEFAULT_REFERER = "https://www.bilibili.com/"
LIVE_REFERER = "https://live.bilibili.com/"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.json"

_SSL_CACHE: dict[bool, ssl.SSLContext] = {}


class HttpError(RuntimeError):
    """Network / HTTP failure with a classified ``kind``."""

    def __init__(self, message: str, *, kind: str = "",
                 status: int | None = None, code: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.code = code


# Backwards-friendly alias for callers that prefer an explicit name.
HttpClientError = HttpError


def ssl_context(insecure_tls: bool = False) -> ssl.SSLContext:
    """Return a cached TLS context.

    By default uses ``certifi`` (with common system bundle fallbacks); only an
    explicit ``insecure_tls=True`` disables verification.
    """
    key = bool(insecure_tls)
    cached = _SSL_CACHE.get(key)
    if cached is not None:
        return cached

    if key:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        _SSL_CACHE[key] = ctx
        return ctx

    candidates: list[str] = []
    try:
        import certifi  # type: ignore
        candidates.append(certifi.where())
    except Exception:  # noqa: BLE001
        pass
    candidates += [
        r"C:\Program Files\Common Files\SSL\cert.pem",
        r"C:\Program Files\Git\mingw64\ssl\certs\ca-bundle.crt",
        r"C:\Program Files\Git\usr\ssl\certs\ca-bundle.crt",
    ]

    ctx: ssl.SSLContext | None = None
    for cafile in candidates:
        if not cafile or not os.path.isfile(cafile):
            continue
        try:
            trial = ssl.create_default_context(cafile=cafile)
        except Exception:  # noqa: BLE001
            continue
        try:
            if trial.get_ca_certs():
                ctx = trial
                break
        except Exception:  # noqa: BLE001
            continue
    if ctx is None:
        ctx = ssl.create_default_context()
    _SSL_CACHE[key] = ctx
    return ctx


# Alias used by older/newer call sites.
build_ssl_context = ssl_context


def _build_headers(cookie: str = "", *, referer: str = DEFAULT_REFERER,
                   extra: dict | None = None) -> dict[str, str]:
    headers = {
        "User-Agent": DEFAULT_UA,
        "Referer": referer or DEFAULT_REFERER,
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    if cookie:
        headers["Cookie"] = cookie
    if extra:
        headers.update(extra)
    return headers


def urlopen(req: urllib.request.Request, timeout: float = 20.0, *,
            proxy: str = "", insecure_tls: bool = False):
    """Open a request, honouring optional proxy and TLS settings."""
    ctx = ssl_context(insecure_tls)
    if proxy:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        opener = urllib.request.build_opener(
            handler, urllib.request.HTTPSHandler(context=ctx))
        return opener.open(req, timeout=timeout)
    try:
        return urllib.request.urlopen(req, timeout=timeout, context=ctx)
    except TypeError as exc:
        # Some offline tests monkeypatch urlopen with a (req, timeout) stub.
        if "context" in str(exc):
            return urllib.request.urlopen(req, timeout=timeout)
        raise


def _normalize_url(url: str) -> str:
    url = (url or "").strip()
    if url.startswith("//"):
        return "https:" + url
    return url


# --------------------------------------------------------------------------
# error classification
# --------------------------------------------------------------------------

def classify_code(code, message: str = "") -> str:
    """Map a Bilibili API code / error text to a stable category."""
    text = str(message or "")
    low = text.lower()
    try:
        c = int(code) if code is not None else None
    except (TypeError, ValueError):
        c = None

    if (c == -101 or "未登录" in text or "auth_required" in low
            or ("cookie" in low and ("失效" in text or "缺少" in text))):
        return "auth_required"
    if (c in (-412, 412) or "请求被拦截" in text or "风控" in text
            or "risk_control" in low):
        return "risk_control"
    if (c in (21566, -509) or "投稿过于频繁" in text or "频率" in text
            or "rate_limited" in low):
        return "rate_limited"
    if ("EXIT_DEP" in text or "缺少依赖" in text or "biliemoji" in low
            or "no module named" in low or "dependency_missing" in low):
        return "dependency_missing"
    if ("CERTIFICATE_VERIFY_FAILED" in text or "ssl_error" in low
            or "ssl:" in low or "ssl" in low
            or "certificate verify failed" in low
            or "certificate_verify_failed" in low):
        return "ssl_error"
    if ("timed out" in low or "timeout" in low or "超时" in text):
        return "timeout"
    if c == -404 or "not_found" in low or "不存在" in text:
        return "not_found"
    if c is not None:
        return "api_error"
    if ("connection" in low or "urlopen" in low or "url error" in low
            or "name or service" in low or "max retries" in low):
        return "network_error"
    return "unknown"


def classify_error(exc) -> str:
    """Classify an exception into a stable error kind."""
    kind = getattr(exc, "kind", "")
    if kind:
        return str(kind)
    if isinstance(exc, HttpError):
        return exc.kind or classify_code(exc.code, str(exc))
    if isinstance(exc, urllib.error.HTTPError):
        return classify_code(exc.code, str(exc))
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, ssl.SSLError):
            return "ssl_error"
        text = str(reason)
        if "CERTIFICATE" in text.upper() or "SSL" in text.upper():
            return "ssl_error"
        if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in text.lower():
            return "timeout"
        return "network_error"
    if isinstance(exc, ssl.SSLError):
        return "ssl_error"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(exc, FileNotFoundError):
        return "not_found"
    return classify_code(None, str(exc))


def describe_error(exc) -> str:
    """Return ``kind: message`` without dropping the original reason."""
    kind = classify_error(exc)
    msg = str(exc) or type(exc).__name__
    if kind and kind not in msg.lower():
        return f"{kind}: {msg}"
    return msg


# --------------------------------------------------------------------------
# requests
# --------------------------------------------------------------------------

def request_bytes(url: str, *, cookie: str = "", headers: dict | None = None,
                  timeout: float = 20.0, proxy: str = "",
                  insecure_tls: bool = False,
                  referer: str = DEFAULT_REFERER,
                  retries: int = 2) -> bytes:
    """GET raw bytes with a few retries for transient CDN resets."""
    url = _normalize_url(url)
    attempts = max(1, int(retries) + 1)
    last_exc: Exception | None = None
    for attempt in range(attempts):
        req = urllib.request.Request(
            url, headers=_build_headers(cookie, referer=referer,
                                        extra=headers))
        try:
            with urlopen(req, timeout=timeout, proxy=proxy,
                         insecure_tls=insecure_tls) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt + 1 < attempts:
                time.sleep(0.1)
    assert last_exc is not None
    raise HttpError(describe_error(last_exc), kind=classify_error(last_exc),
                    status=getattr(last_exc, "code", None)) from last_exc


def request_json(url: str, *, cookie: str = "", headers: dict | None = None,
                 timeout: float = 20.0, proxy: str = "",
                 insecure_tls: bool = False,
                 referer: str = DEFAULT_REFERER,
                 method: str | None = None, data=None,
                 json_body: dict | None = None,
                 retries: int = 0) -> dict:
    """Request JSON from an API endpoint."""
    url = _normalize_url(url)
    extra = dict(headers or {})
    body: bytes | None = None
    if json_body is not None:
        body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        extra.setdefault("Content-Type", "application/json")
    elif isinstance(data, dict):
        body = urllib.parse.urlencode(data).encode("utf-8")
        extra.setdefault("Content-Type",
                         "application/x-www-form-urlencoded")
    elif isinstance(data, (bytes, bytearray)):
        body = bytes(data)
    elif isinstance(data, str):
        body = data.encode("utf-8")

    verb = method or ("POST" if body is not None else "GET")
    attempts = max(1, int(retries) + 1)
    last_exc: Exception | None = None
    for attempt in range(attempts):
        req = urllib.request.Request(
            url, data=body, method=verb,
            headers=_build_headers(cookie, referer=referer, extra=extra))
        try:
            with urlopen(req, timeout=timeout, proxy=proxy,
                         insecure_tls=insecure_tls) as resp:
                raw = resp.read()
            try:
                return json.loads(raw.decode("utf-8", "replace"))
            except ValueError as exc:
                raise HttpError(
                    f"invalid_json: {raw[:200]!r}",
                    kind="invalid_json") from exc
        except HttpError:
            raise
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:300]
            except Exception:  # noqa: BLE001
                pass
            msg = f"HTTP {exc.code}: {exc.reason} {detail}".strip()
            raise HttpError(msg, kind=classify_code(exc.code, msg),
                            status=exc.code) from exc
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt + 1 < attempts:
                time.sleep(0.1)
                continue
            raise HttpError(describe_error(exc),
                            kind=classify_error(exc)) from exc
    assert last_exc is not None
    raise HttpError(describe_error(last_exc), kind=classify_error(last_exc))


# Aliases for callers that prefer explicit names.
http_get_json = request_json
http_get_bytes = request_bytes


# --------------------------------------------------------------------------
# config / cookies
# --------------------------------------------------------------------------

def _read_json_file(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig",
                                               errors="replace"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_config(path: str | Path | None = None) -> dict:
    """Read ``config.json`` and merge ``config.local.json`` overrides."""
    p = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    data = _read_json_file(p)
    local = p.with_name("config.local.json")
    if local.is_file() and local.resolve() != p.resolve():
        override = _read_json_file(local)
        for k, v in override.items():
            if not k.startswith("_"):
                data[k] = v
    return data


def cookie_from_config_file(path: str | Path) -> str:
    data = _read_json_file(Path(path))
    return str(data.get("cookie") or "").strip()


def cookie_from_biliup(path: str | Path | None = None, *,
                       project_root: str | Path | None = None) -> str:
    """Build a browser-style cookie string from biliup's ``cookies.json``."""
    cands: list[Path] = []
    if path:
        cands.append(Path(path).expanduser())
    env = os.environ.get("BILIUP_COOKIE", "").strip()
    if env:
        cands.append(Path(env).expanduser())
    root = Path(project_root) if project_root else PROJECT_ROOT
    cands += [root / "cookies.json", Path.home() / "cookies.json"]

    for p in cands:
        if not p.is_file():
            continue
        data = _read_json_file(p)
        info = data.get("cookie_info") or {}
        cks = info.get("cookies") or []
        pairs = [f"{c.get('name')}={c.get('value')}" for c in cks
                 if c.get("name") and c.get("value") is not None]
        if pairs:
            return "; ".join(pairs)
    return ""


def parse_cookie(cookie: str) -> dict[str, str]:
    """Parse a ``k=v; k2=v2`` cookie string into a dict."""
    fields: dict[str, str] = {}
    for part in (cookie or "").split(";"):
        if "=" in part:
            k, _, v = part.partition("=")
            fields[k.strip()] = v.strip()
    return fields


def resolve_cookie(cfg: dict | None = None, *, explicit: str = "",
                   config_path: str | Path | None = None,
                   biliup_path: str | Path | None = None,
                   env_var: str = "BILIBILI_COOKIE",
                   project_root: str | Path | None = None) -> tuple[str, str]:
    """Resolve a cookie string, returning ``(cookie, source)``.

    Priority: explicit > environment variable > ``config.local.json`` >
    ``config.json`` > biliup ``cookies.json``.  When ``cfg`` is supplied it is
    assumed to be the already-merged config (as returned by :func:`load_config`).
    """
    if explicit and explicit.strip():
        return explicit.strip(), "命令行"

    if env_var:
        env = os.environ.get(env_var, "").strip()
        if env:
            return env, f"环境变量 {env_var}"

    if config_path is not None:
        cp = Path(config_path)
        local_cookie = cookie_from_config_file(
            cp.with_name("config.local.json"))
        if local_cookie:
            return local_cookie, "config.local.json"
        base_cookie = cookie_from_config_file(cp)
        if base_cookie:
            return base_cookie, "config.json"

    if cfg is not None:
        legacy = str(cfg.get("cookie") or "").strip()
        if legacy:
            return legacy, "config.cookie"
    elif config_path is None:
        root = Path(project_root) if project_root else PROJECT_ROOT
        cp = root / "config.json"
        local_cookie = cookie_from_config_file(
            cp.with_name("config.local.json"))
        if local_cookie:
            return local_cookie, "config.local.json"
        base_cookie = cookie_from_config_file(cp)
        if base_cookie:
            return base_cookie, "config.json"

    got = cookie_from_biliup(biliup_path, project_root=project_root)
    if got:
        return got, "biliup cookies.json"
    return "", ""
