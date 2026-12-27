"""DAG workflow planning and task creation."""

from __future__ import annotations

from backend.db import repositories as repo
from .state_machine import STEP_ORDER


def plan_steps(profile: dict | None) -> list[str]:
    """Return enabled steps in execution order for a profile."""
    profile = profile or {}
    steps = ["align", "emote_fetch", "make_ass", "burn"]
    split = profile.get("split") or {}
    if split.get("enabled"):
        steps.append("split")
    steps.append("upload")
    post = profile.get("post") or {}
    backup = post.get("backup") or {}
    if backup.get("enabled"):
        steps.append("backup")
    cleanup = post.get("cleanup") or {}
    mode = str(cleanup.get("mode") or "keep").strip().lower()
    if mode in ("move_done", "delete"):
        steps.append("cleanup")
    # keep canonical order even if a profile is malformed
    order = {s: i for i, s in enumerate(STEP_ORDER)}
    return sorted(dict.fromkeys(steps), key=lambda s: order.get(s, 999))


def create_workflow(db, session_id: int, profile: dict, *,
                    payload: dict | None = None,
                    max_attempts: int = 3,
                    status: str = "PENDING") -> list[dict]:
    """Create the per-step tasks for one session/profile."""
    base = dict(payload or {})
    if profile.get("id") is not None:
        base.setdefault("profile_id", profile["id"])
    tasks: list[dict] = []
    for step in plan_steps(profile):
        task_payload = dict(base)
        task_payload["step"] = step
        tasks.append(repo.create_task(
            db, session_id, step, status=status, payload=task_payload,
            max_attempts=max_attempts))
    return tasks
