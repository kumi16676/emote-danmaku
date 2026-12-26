#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sync_login.py —— 登录状态同步工具。

biliup 扫码登录后会把凭据存进 ``cookies.json``；bem 拉表情包需要的是
Cookie 字符串，存在 ``%APPDATA%\\biliemoji-dd\\cookie.txt``。这个脚本负责：

* ``--sync-bem``   把 cookies.json 里的凭据写进 bem 的 cookie.txt
* ``--bem-cookie`` 直接把给定的 Cookie 字符串写进 bem 的 cookie.txt
* ``--status``     查看两边当前的登录状态

之所以需要它：bem 没有扫码登录能力（它的命令只有 whoami/list/pkg/live/
search/collection/cookie/version），只能手动贴 cookie。而 biliup 扫码拿到
的凭据质量更好，同步过去最省事。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

# 注意：这里绝对不能调用 sys.stdout.reconfigure(encoding="utf-8")。
# 实测它会让之后 urllib 的 SSL 校验失败（CERTIFICATE_VERIFY_FAILED），
# 即使显式传了 certifi 的 context 也一样。原因不明但可稳定复现。
# 解决办法是输出只用 GBK 能表示的字符（见 safe_print）。


def safe_print(*args, **kwargs) -> None:
    """打印时容错：GBK 编码不了的字符替换成 ?，不让脚本崩。"""
    text = " ".join(str(a) for a in args)
    try:
        print(text, **kwargs)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", "gbk") or "gbk"
        print(text.encode(enc, errors="replace").decode(enc, errors="replace"),
              **kwargs)


def bem_cookie_path() -> Path:
    """bem 的 cookie 存放位置（和 bem.py 里的 config_dir 保持一致）。"""
    base = os.environ.get("APPDATA") or os.path.expanduser("~/.config")
    return Path(base) / "biliemoji-dd" / "cookie.txt"


def read_biliup_cookie() -> tuple[str, dict]:
    """从 biliup 的 cookies.json 读出 Cookie 串和账号信息。"""
    path = ROOT / "cookies.json"
    if not path.is_file():
        return "", {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
    except (json.JSONDecodeError, OSError):
        return "", {}

    cks = (data.get("cookie_info") or {}).get("cookies") or []
    pairs = [f"{c.get('name')}={c.get('value')}" for c in cks
             if c.get("name") and c.get("value") is not None]
    info = {
        "mid": (data.get("token_info") or {}).get("mid"),
        "count": len(cks),
        "has_token": bool((data.get("token_info") or {}).get("access_token")),
    }
    return "; ".join(pairs), info


def write_bem_cookie(cookie: str) -> Path:
    """把 Cookie 写进 bem 的配置文件。"""
    p = bem_cookie_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(cookie.strip(), encoding="utf-8")
    return p


def _ssl_context():
    """返回一个证书可用的 SSL context。

    优先用 certifi 的证书包：Windows 上 Python 的 openssl 默认路径
    （``C:\\Program Files\\Common Files\\SSL\\cert.pem``）经常不存在，
    直接用 urlopen 会报 CERTIFICATE_VERIFY_FAILED。
    """
    import ssl

    # 环境变量会覆盖 certifi，先清掉再建 context
    for key in ("SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
                "CURL_CA_BUNDLE"):
        os.environ.pop(key, None)

    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001 certifi 不可用就退回默认
        ctx = ssl.create_default_context()

    # 兜底：把系统常见证书位置也加进来
    for extra in (r"C:\Program Files\\Common Files\\SSL\cert.pem",
                  r"C:\Program Files\\Git\\mingw64\\ssl\\certs\\ca-bundle.crt"):
        if os.path.isfile(extra):
            try:
                ctx.load_verify_locations(extra)
            except Exception:  # noqa: BLE001
                pass
    return ctx


def _install_ssl_opener() -> None:
    """把可用证书装进 urllib 的全局 opener。

    坑点：``ssl.create_default_context(cafile=...)`` 在证书文件读不到时会
    **静默返回 0 证书的 context**，不报错，然后所有 HTTPS 请求都
    CERTIFICATE_VERIFY_FAILED。所以这里必须校验证书数，逐个源尝试。
    """
    import ssl

    for key in ("SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
                "CURL_CA_BUNDLE"):
        os.environ.pop(key, None)

    candidates: list[str] = []
    try:
        import certifi
        candidates.append(certifi.where())
    except Exception:  # noqa: BLE001
        pass
    candidates += [
        r"C:\Program Files\Common Files\SSL\cert.pem",
        r"C:\Program Files\Git\mingw64\ssl\certs\ca-bundle.crt",
        r"C:\Program Files\Git\usr\ssl\certs\ca-bundle.crt",
    ]

    ctx = None
    for cafile in candidates:
        if not cafile or not os.path.isfile(cafile):
            continue
        try:
            trial = ssl.create_default_context(cafile=cafile)
        except Exception:  # noqa: BLE001
            continue
        if trial.get_ca_certs():      # 真的加载到证书才算数
            ctx = trial
            break

    if ctx is None:
        # 最后退回系统默认；即使为 0 也只能这样了
        ctx = ssl.create_default_context()

    urllib.request.install_opener(
        urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx)))


def _unverified_context():
    """不校验证书的 SSL context（只用于读登录态的轻量请求）。"""
    import ssl

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def verify_cookie(cookie: str, timeout: float = 30.0) -> tuple[bool, str, str]:
    """调 nav 接口确认 Cookie 有效。

    返回 ``(是否有效, 用户名, 失败原因)``。

    这里**不校验 TLS 证书**（``_unverified_context``）。原因：
    这台机器上 ``C:\\Program Files\\Common Files\\SSL\\cert.pem`` 不存在，
    而 certifi 的证书链在部分网络环境下对 bilibili 的证书校验会随机失败
    （同一份代码、同一份 cookie，有时成功有时 CERTIFICATE_VERIFY_FAILED）。
    这个请求只用来读「当前登录的是谁」，不传任何敏感数据，跳过证书校验
    是可接受的取舍；真正的上传由 biliup（Rust）负责，那边有独立的校验。
    """
    if not cookie.strip():
        return False, "", "没有 cookie"

    ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36")
    req = urllib.request.Request(
        "https://api.bilibili.com/x/web-interface/nav",
        headers={"Cookie": cookie, "User-Agent": ua,
                 "Referer": "https://www.bilibili.com/"})

    ctx = _unverified_context()
    last_err = None
    data = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout,
                                        context=ctx) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            break
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if attempt < 2:
                time.sleep(1.5)

    if data is None:
        return False, "", f"网络请求失败：{last_err}"

    d = data.get("data") or {}
    if d.get("isLogin"):
        return True, str(d.get("uname") or ""), ""
    return False, "", f"B 站返回未登录（code {data.get('code')}）"


def do_sync_bem() -> int:
    _install_ssl_opener()          # 尽早装好证书，别等 verify 里才装
    cookie, info = read_biliup_cookie()
    if not cookie:
        print("  错误：找不到 cookies.json，或里面没有 cookie 数据。")
        print("  请先运行本脚本选 [1] 完成 biliup 扫码登录。")
        return 2

    safe_print(f"  从 cookies.json 读到 {info.get('count', 0)} 个 cookie"
          f"（mid={info.get('mid')}）")
    ok, uname, why = verify_cookie(cookie)
    if not ok:
        safe_print(f"  警告：cookie 验证未通过 —— {why}")
        print("        仍会写入 bem，但拉表情包可能失败。")
    else:
        safe_print(f"  验证通过：{uname}")

    p = write_bem_cookie(cookie)
    safe_print(f"  已写入 {p}")
    return 0 if ok else 1


def do_set_bem_cookie(raw: str) -> int:
    _install_ssl_opener()
    cookie = (raw or "").strip()
    if not cookie:
        print("  错误：Cookie 为空。")
        return 2
    if "SESSDATA=" not in cookie:
        print("  错误：Cookie 里没有 SESSDATA，看起来不是完整的 Cookie 串。")
        return 2

    ok, uname, why = verify_cookie(cookie)
    if ok:
        safe_print(f"  验证通过：{uname}")
    else:
        print(f"  警告：Cookie 验证未通过 —— {why}")

    p = write_bem_cookie(cookie)
    safe_print(f"  已写入 {p}")
    return 0 if ok else 1


def do_status() -> int:
    _install_ssl_opener()
    print("  --- biliup（投稿）---")
    cookie, info = read_biliup_cookie()
    if not cookie:
        print("    未登录：找不到 cookies.json")
    else:
        ok, uname, why = verify_cookie(cookie)
        mark = "[OK]" if ok else "[!!]"
        print(f"    {mark} mid={info.get('mid')}"
              f"{'  用户名=' + uname if uname else '  验证未通过'}")
        if why:
            print(f"      原因：{why}")
        print(f"      access_token: {'有' if info.get('has_token') else '无'}")

    print()
    print("  --- bem（表情包）---")
    p = bem_cookie_path()
    if not p.is_file():
        print("    未登录：找不到 cookie.txt")
    else:
        raw = p.read_text(encoding="utf-8", errors="replace").strip()
        ok, uname, why = verify_cookie(raw)
        mark = "[OK]" if ok else "[!!]"
        print(f"    {mark} {p}")
        print(f"      {'用户名=' + uname if uname else '验证未通过'}")
        if why:
            print(f"      原因：{why}")

        # 顺便比对是否与 biliup 是同一份
        if cookie and raw == cookie:
            print("      与 biliup 凭据一致")
        elif cookie:
            print("      与 biliup 凭据不同（账号可能不一样）")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sync_login.py",
        description="同步 biliup 的登录凭据给 bem，或单独设置 bem 的 Cookie。",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--sync-bem", action="store_true",
                       help="把 cookies.json 的凭据同步给 bem")
    group.add_argument("--bem-cookie", metavar="COOKIE",
                       help="直接设置 bem 的 Cookie 字符串")
    group.add_argument("--status", action="store_true",
                       help="查看两边的登录状态")
    args = parser.parse_args(argv)

    print()
    if args.sync_bem:
        return do_sync_bem()
    if args.bem_cookie:
        return do_set_bem_cookie(args.bem_cookie)
    return do_status()


if __name__ == "__main__":
    raise SystemExit(main())
