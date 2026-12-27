"""Shared FastAPI dependencies."""

from __future__ import annotations

from fastapi import HTTPException, Request

from backend.app import AppState, get_state


def state_of(request: Request) -> AppState:
    return get_state(request)


def require_db(state: AppState):
    if state.db is None:
        raise HTTPException(status_code=503,
                            detail="尚未初始化工作目录，请先调用 POST /api/workspace")
    return state.db


def require_paths(state: AppState) -> dict:
    if state.paths is None:
        raise HTTPException(status_code=503,
                            detail="尚未初始化工作目录，请先调用 POST /api/workspace")
    return state.paths
