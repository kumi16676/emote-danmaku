"""``python -m backend`` entry point."""

from __future__ import annotations

import argparse
import os

import uvicorn

from backend.app import create_app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m backend",
        description="emote-danmaku FastAPI 后端（桌面 / 服务端模式）")
    parser.add_argument("--host", default="127.0.0.1",
                        help="监听地址（桌面默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--workspace", default=os.environ.get("EMOTE_WORKSPACE", ""),
                        help="工作目录（首次启动向导也会引导选择）")
    parser.add_argument("--mode", choices=("desktop", "server"),
                        default="desktop")
    parser.add_argument("--token", default=os.environ.get("EMOTE_APP_TOKEN", ""),
                        help="API 鉴权 Token（非本机监听时必填）")
    parser.add_argument("--no-worker", action="store_true",
                        help="不启动后台任务线程（调试用）")
    parser.add_argument("--debounce", type=float, default=60.0,
                        help="Webhook SessionEnded 静默防抖秒数")
    args = parser.parse_args(argv)

    token = (args.token or "").strip()
    local_hosts = ("127.0.0.1", "localhost", "::1")
    if args.host not in local_hosts and not token:
        parser.error("非本机监听（如 0.0.0.0）必须提供 --token 或 EMOTE_APP_TOKEN")
    workspace = args.workspace.strip() or None
    app = create_app(
        workspace=workspace,
        start_worker=not args.no_worker,
        auth_token=token,
        debounce_delay=args.debounce,
    )
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
