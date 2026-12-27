"""Workspace endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from backend.db.workspace import WorkspaceError

from .deps import state_of

router = APIRouter(prefix="/api/workspace", tags=["workspace"])


class WorkspaceRequest(BaseModel):
    path: str
    create: bool = True


@router.get("")
def get_workspace(request: Request):
    return state_of(request).workspace_info()


@router.post("")
def set_workspace(body: WorkspaceRequest, request: Request):
    state = state_of(request)
    try:
        return state.switch_workspace(body.path, create=body.create)
    except WorkspaceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=400,
                            detail=f"工作目录不可用：{exc}") from exc


@router.post("/init")
def init_workspace_alias(body: WorkspaceRequest, request: Request):
    return set_workspace(body, request)
