"""WebSocket event stream."""

from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

router = APIRouter(tags=["ws"])


def _ws_token(websocket: WebSocket) -> str:
    auth = websocket.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (websocket.headers.get("x-api-token")
            or websocket.query_params.get("token") or "").strip()


@router.websocket("/api/ws/events")
async def events_ws(websocket: WebSocket):
    state = websocket.app.state.app_state
    if state.auth_token and _ws_token(websocket) != state.auth_token:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()

    def on_event(event: dict) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, event)

    unsubscribe = state.bus.subscribe(on_event)
    try:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=30.0)
            except asyncio.TimeoutError:
                await websocket.send_json({
                    "type": "ping", "data": {},
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%S")})
                continue
            await websocket.send_json(event)
    except WebSocketDisconnect:
        pass
    except asyncio.CancelledError:
        raise
    finally:
        unsubscribe()
