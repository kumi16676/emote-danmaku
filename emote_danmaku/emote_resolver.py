"""Resolve danmaku ``[emote]`` tokens into the local :class:`EmoteLibrary`.

Resolution order (cheap / reliable -> expensive fallback):

* **L0** local library (``<workspace>/emotes/``)
* **L1a** live room pack ``GetEmoticons``
* **L1b** main-site reply panel ``x/emote/user/panel/web?business=reply``
* **L1c** public package API ``x/emote/package?business=reply&ids={id}``
* **L2** ``bem.py`` fallback (errors are recorded, never silently swallowed)
* **L3** optional raw XML harvest (only when ``enable_raw_harvest=True``)
"""

from __future__ import annotations

import dataclasses
import json
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from . import http
from .library import normalize_key

ROOM_EMOTICON_API = (
    "https://api.live.bilibili.com/xlive/web-ucenter/v2/emoticon/GetEmoticons"
)
PANEL_API = "https://api.bilibili.com/x/emote/user/panel/web"
PACKAGE_API = "https://api.bilibili.com/x/emote/package"

TOKEN_RE = re.compile(r"\[[^\[\]\n\r]{1,40}\]")


@dataclass
class EmoteFetchReport:
    """Structured result of one emote resolution pass."""

    added: list[str] = field(default_factory=list)
    existed: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    errors_by_source: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "added": list(self.added),
            "existed": list(self.existed),
            "missing": list(self.missing),
            "errors_by_source": dict(self.errors_by_source),
        }


def _canonical_token(token) -> str:
    text = str(token or "").strip()
    if not text:
        return ""
    if text.startswith("[") and text.endswith("]"):
        return text
    return f"[{text}]"


def _as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _normalize_emote(item, package: str = "",
                     package_id: int | None = None) -> dict | None:
    if not isinstance(item, dict):
        return None
    text = str(item.get("text") or item.get("emoji")
               or item.get("descript") or item.get("name") or "").strip()
    url = str(item.get("url") or "").strip()
    if not text or not url:
        return None
    if url.startswith("//"):
        url = "https:" + url
    unique = item.get("emoticon_unique") or item.get("unique") or ""
    unique = str(unique).strip()
    pid = item.get("package_id")
    if pid is None:
        pid = item.get("pkg_id")
    if pid is None:
        pid = package_id
    try:
        pid_int = int(pid) if pid is not None else None
    except (TypeError, ValueError):
        pid_int = None
    return {
        "text": text,
        "url": url,
        "unique": unique,
        "width": _as_int(item.get("width")),
        "height": _as_int(item.get("height")),
        "package": str(package or item.get("package") or ""),
        "package_id": pid_int,
    }


def _extract_emotes(payload) -> tuple[list[dict], list[int], list[int]]:
    """Extract ``(emotes, package_ids, empty_package_ids)`` from an API body."""
    data = payload.get("data") if isinstance(payload, dict) else None
    containers: list = []
    if isinstance(data, list):
        containers = list(data)
    elif isinstance(data, dict):
        for key in ("packages", "package", "data", "list"):
            val = data.get(key)
            if isinstance(val, list):
                containers.extend(val)
            elif isinstance(val, dict):
                inner = val.get("packages") or val.get("package") or val.get("data")
                if isinstance(inner, list):
                    containers.extend(inner)
                elif isinstance(inner, dict):
                    containers.append(inner)
                else:
                    containers.append(val)
        if not containers:
            containers = [data]

    emotes: list[dict] = []
    package_ids: list[int] = []
    empty_package_ids: list[int] = []

    for pkg in containers:
        if not isinstance(pkg, dict):
            continue
        pid = pkg.get("id")
        if pid is None:
            pid = pkg.get("pkg_id")
        if pid is None:
            pid = pkg.get("package_id")
        pid_int: int | None = None
        if pid is not None:
            try:
                pid_int = int(pid)
            except (TypeError, ValueError):
                pid_int = None
            if pid_int is not None:
                package_ids.append(pid_int)
        pkg_name = str(pkg.get("text") or pkg.get("name")
                       or pkg.get("pkg_name") or "")
        items = None
        for key in ("emote", "emotes", "emoticons"):
            val = pkg.get(key)
            if isinstance(val, list):
                items = val
                break
            if isinstance(val, dict):
                items = list(val.values())
                break
        if items is None:
            if pkg.get("emoticon_unique") or pkg.get("emoji"):
                norm = _normalize_emote(pkg, pkg_name, pid_int)
                if norm:
                    emotes.append(norm)
            elif pid_int is not None:
                empty_package_ids.append(pid_int)
            continue
        for item in items:
            norm = _normalize_emote(item, pkg_name, pid_int)
            if norm:
                emotes.append(norm)

    if isinstance(data, dict):
        for key in ("emote", "emotes", "emoticons"):
            val = data.get(key)
            if isinstance(val, list):
                for item in val:
                    norm = _normalize_emote(item)
                    if norm:
                        emotes.append(norm)
    return emotes, package_ids, empty_package_ids


class _PackageMapCache:
    """Persist token/package-id mappings for login-free L1c lookups."""

    def __init__(self, cache_dir: Path):
        self.path = Path(cache_dir) / "emote_packages.json"
        self.tokens: dict[str, int] = {}
        self.packages: dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        raw_tokens = data.get("tokens") or {}
        if isinstance(raw_tokens, dict):
            for k, v in raw_tokens.items():
                try:
                    self.tokens[str(k)] = int(v)
                except (TypeError, ValueError):
                    continue
        raw_pkgs = data.get("packages") or {}
        if isinstance(raw_pkgs, dict):
            self.packages = {str(k): str(v) for k, v in raw_pkgs.items()}

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"tokens": self.tokens, "packages": self.packages}
            self.path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=1),
                encoding="utf-8")
        except OSError:
            pass

    def remember(self, token: str, package_id: int,
                 package_name: str = "") -> bool:
        key = normalize_key(token)
        if not key:
            return False
        pid = int(package_id)
        changed = False
        if self.tokens.get(key) != pid:
            self.tokens[key] = pid
            changed = True
        if package_name and self.packages.get(str(pid)) != package_name:
            self.packages[str(pid)] = package_name
            changed = True
        return changed

    def package_id_for(self, token: str) -> int | None:
        return self.tokens.get(normalize_key(token))


class EmoteResolver:
    """Resolve missing emotes through L0 -> L1a/b/c -> L2 -> optional L3."""

    def __init__(self, library, *, cookie: str = "",
                 room_id: int | None = None, proxy: str = "",
                 timeout: float = 20.0, insecure_tls: bool = False,
                 log=None, cache_dir: str | Path | None = None,
                 enable_raw_harvest: bool = False,
                 bem_path: str | Path | None = None,
                 bem_query: str = "", bem_limit: int = 0,
                 bem_full_scan: bool = False,
                 bem_max_age: float = 7 * 86400):
        self.library = library
        self.cookie = cookie or ""
        try:
            self.room_id = int(room_id) if room_id not in (None, "") else None
        except (TypeError, ValueError):
            self.room_id = None
        self.proxy = proxy or ""
        self.timeout = float(timeout)
        self.insecure_tls = bool(insecure_tls)
        self.log = log
        self.enable_raw_harvest = bool(enable_raw_harvest)
        self.bem_path = bem_path
        self.bem_query = bem_query or ""
        self.bem_limit = int(bem_limit or 0)
        self.bem_full_scan = bool(bem_full_scan)
        self.bem_max_age = float(bem_max_age)
        base = Path(cache_dir) if cache_dir else Path(library.root) / ".cache"
        self.package_cache = _PackageMapCache(base)

    @classmethod
    def from_config(cls, library, cfg: dict, *, log=None,
                    cache_dir=None, **kwargs) -> "EmoteResolver":
        cfg = cfg or {}
        cookie, _source = http.resolve_cookie(cfg)
        params = dict(
            cookie=cookie,
            room_id=cfg.get("room_id"),
            proxy=cfg.get("bem_proxy") or cfg.get("proxy") or "",
            insecure_tls=bool(cfg.get("insecureTls")
                              or cfg.get("insecure_tls")),
            log=log,
            cache_dir=cache_dir,
            enable_raw_harvest=bool(cfg.get("enable_raw_harvest", False)),
            bem_path=cfg.get("bem_path") or None,
            bem_query=cfg.get("bem_query") or "",
            bem_limit=_as_int(cfg.get("bem_limit"), 0),
            bem_full_scan=bool(cfg.get("bem_full_scan", False)),
        )
        params.update(kwargs)
        return cls(library, **params)

    def _log(self, message: str) -> None:
        if self.log:
            try:
                self.log(message)
            except Exception:  # noqa: BLE001
                pass

    def _remember(self, emotes: list[dict],
                  fallback_pid: int | None = None) -> None:
        changed = False
        for emote in emotes:
            pid = emote.get("package_id")
            if pid is None:
                pid = fallback_pid
            if pid is None:
                continue
            changed |= self.package_cache.remember(
                emote["text"], int(pid), emote.get("package", ""))
            if emote.get("unique"):
                changed |= self.package_cache.remember(
                    emote["unique"], int(pid), emote.get("package", ""))
        if changed:
            self.package_cache.save()

    def _get_json(self, url: str, source: str,
                  report: EmoteFetchReport) -> dict | None:
        referer = (http.LIVE_REFERER if source == "room"
                   else http.DEFAULT_REFERER)
        try:
            payload = http.request_json(
                url, cookie=self.cookie, timeout=self.timeout,
                proxy=self.proxy, insecure_tls=self.insecure_tls,
                referer=referer)
        except Exception as exc:  # noqa: BLE001
            text = http.describe_error(exc)
            report.errors_by_source[source] = text
            self._log(f"      [{source}] {text}")
            return None
        if not isinstance(payload, dict):
            report.errors_by_source[source] = (
                f"invalid_response: {type(payload).__name__}")
            return None
        code = payload.get("code")
        if code not in (0, "0", None):
            msg = str(payload.get("message") or payload.get("msg") or "")
            kind = http.classify_code(code, msg)
            text = f"{kind} (code {code}): {msg}".strip()
            report.errors_by_source[source] = text
            self._log(f"      [{source}] {text}")
            return None
        return payload

    def _absorb(self, source: str, emotes: list[dict],
                todo: dict[str, None], report: EmoteFetchReport) -> None:
        if not emotes or not todo:
            return
        token_by_key = {normalize_key(tok): tok for tok in todo}
        errors: list[str] = []
        for emote in emotes:
            keys = {normalize_key(emote["text"])}
            if emote.get("unique"):
                keys.add(normalize_key(emote["unique"]))
            for key in keys:
                tok = token_by_key.get(key)
                if tok is None or tok not in todo:
                    continue
                if self.library.find(tok) is not None:
                    report.existed.append(tok)
                    todo.pop(tok, None)
                    continue
                try:
                    self.library.add_remote(
                        emote["url"], emote["text"],
                        unique=emote.get("unique", ""),
                        cookie=self.cookie, timeout=self.timeout,
                        proxy=self.proxy,
                        insecure_tls=self.insecure_tls)
                except Exception as exc:  # noqa: BLE001
                    detail = http.describe_error(exc)
                    errors.append(f"{tok}: {detail}")
                    self._log(f"      下载失败 {tok}：{detail}")
                else:
                    report.added.append(tok)
                    todo.pop(tok, None)
        if errors:
            joined = "; ".join(errors)
            prev = report.errors_by_source.get(source)
            report.errors_by_source[source] = (
                f"{prev}; {joined}" if prev else joined)

    def resolve(self, tokens, xml_path: str | Path | None = None
                ) -> EmoteFetchReport:
        report = EmoteFetchReport()
        todo: dict[str, None] = {}
        seen: set[str] = set()
        for raw_tok in tokens or []:
            tok = _canonical_token(raw_tok)
            if not tok or tok in seen:
                continue
            seen.add(tok)
            if self.library.find(tok) is not None:
                report.existed.append(tok)
            else:
                todo[tok] = None
        if not todo:
            return report

        # L1a: live room pack
        if self.room_id is not None and todo:
            qs = urllib.parse.urlencode(
                {"platform": "pc", "room_id": self.room_id})
            payload = self._get_json(f"{ROOM_EMOTICON_API}?{qs}",
                                     "room", report)
            if payload:
                emotes, _pkg_ids, _empty = _extract_emotes(payload)
                self._remember(emotes)
                self._absorb("room", emotes, todo, report)

        # L1b: main-site reply panel (free yellow faces / tv / hot words)
        pending_ids: set[int] = set()
        if todo:
            payload = self._get_json(f"{PANEL_API}?business=reply",
                                     "panel", report)
            if payload:
                emotes, _pkg_ids, empty_ids = _extract_emotes(payload)
                self._remember(emotes)
                self._absorb("panel", emotes, todo, report)
                pending_ids.update(empty_ids)

        # L1c: public package API by id (login-free; ids come from local cache
        # or from panel packages that only carried metadata)
        if todo:
            ids = set(pending_ids)
            for tok in list(todo):
                pid = self.package_cache.package_id_for(tok)
                if pid is not None:
                    ids.add(pid)
            for pid in sorted(ids):
                if not todo:
                    break
                url = f"{PACKAGE_API}?business=reply&ids={pid}"
                payload = self._get_json(url, "package", report)
                if not payload:
                    continue
                emotes, _pkg_ids, _empty = _extract_emotes(payload)
                self._remember(emotes, fallback_pid=pid)
                self._absorb("package", emotes, todo, report)

        # L2: bem fallback (never silently swallow errors)
        if todo:
            try:
                from . import bem as bem_mod
                res = bem_mod.fetch_missing(
                    list(todo.keys()), self.library,
                    bem=self.bem_path, cookie=self.cookie, proxy=self.proxy,
                    query=self.bem_query, limit=self.bem_limit,
                    log=self.log, timeout=self.timeout,
                    max_age=self.bem_max_age, full_scan=self.bem_full_scan,
                    insecure_tls=self.insecure_tls)
            except Exception as exc:  # noqa: BLE001
                text = http.describe_error(exc)
                report.errors_by_source["bem"] = text
                self._log(f"      [bem] {text}")
            else:
                added_set = set(res.added)
                existed_set = set(res.existed)
                for tok in list(todo):
                    if tok in added_set:
                        report.added.append(tok)
                        todo.pop(tok, None)
                    elif tok in existed_set:
                        report.existed.append(tok)
                        todo.pop(tok, None)
                if res.failed:
                    msg = "download_failed: " + ", ".join(res.failed)
                    prev = report.errors_by_source.get("bem")
                    report.errors_by_source["bem"] = (
                        f"{prev}; {msg}" if prev else msg)

        # L3: optional raw XML harvest (off by default)
        if todo and self.enable_raw_harvest and xml_path:
            try:
                from .xmlfile import harvest_emotes
                harvest = harvest_emotes(xml_path)
            except Exception as exc:  # noqa: BLE001
                report.errors_by_source["harvest"] = http.describe_error(exc)
            else:
                for tok in list(todo):
                    info = harvest.emotes.get(tok)
                    if info is None:
                        for code, candidate in harvest.emotes.items():
                            if normalize_key(code) == normalize_key(tok):
                                info = candidate
                                break
                    if info is None or not info.url:
                        continue
                    try:
                        self.library.add_remote(
                            info.url, tok.strip("[]"), unique=info.unique,
                            cookie=self.cookie, timeout=self.timeout,
                            proxy=self.proxy,
                            insecure_tls=self.insecure_tls)
                    except Exception as exc:  # noqa: BLE001
                        report.errors_by_source["harvest"] = (
                            http.describe_error(exc))
                    else:
                        report.added.append(tok)
                        todo.pop(tok, None)

        report.missing.extend(todo.keys())
        return report

    def resolve_xml(self, xml_path: str | Path,
                    tokens=None) -> EmoteFetchReport:
        if tokens is None:
            tokens = tokens_from_xml(xml_path)
        return self.resolve(tokens, xml_path=xml_path)

    def fetch_missing(self, tokens, xml_path: str | Path | None = None
                      ) -> EmoteFetchReport:
        return self.resolve(tokens, xml_path=xml_path)


def tokens_from_xml(xml_path: str | Path) -> list[str]:
    """Extract unique ``[token]`` strings from a standard (no-raw) XML."""
    from .xmlfile import parse_xml

    tokens: list[str] = []
    seen: set[str] = set()
    for danmaku in parse_xml(xml_path):
        for match in TOKEN_RE.finditer(danmaku.text or ""):
            tok = match.group(0)
            if tok not in seen:
                seen.add(tok)
                tokens.append(tok)
    return tokens


def resolve_emotes(tokens, library, *, xml_path: str | Path | None = None,
                   cfg: dict | None = None, **kwargs) -> EmoteFetchReport:
    if cfg is not None:
        resolver = EmoteResolver.from_config(library, cfg, **kwargs)
    else:
        resolver = EmoteResolver(library, **kwargs)
    return resolver.resolve(tokens, xml_path=xml_path)


def resolve_xml(xml_path: str | Path, library, *, tokens=None,
                cfg: dict | None = None, **kwargs) -> EmoteFetchReport:
    if tokens is None:
        tokens = tokens_from_xml(xml_path)
    return resolve_emotes(tokens, library, xml_path=xml_path, cfg=cfg,
                          **kwargs)


# Common aliases for callers/tests.
fetch_missing_emotes = resolve_emotes
fetch_missing = resolve_emotes
resolve_missing = resolve_emotes
resolve_xml_emotes = resolve_xml
EmoteResolverReport = EmoteFetchReport
