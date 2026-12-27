"""Repository helpers for the SQLite schema."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .db import Database


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _dumps(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value if value is not None else {}, ensure_ascii=False)


def _loads(text: Any, default):
    if isinstance(text, (dict, list)):
        return text
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------
# workspaces
# --------------------------------------------------------------------------

def upsert_workspace(db: Database, path: str | Path, *,
                     recordings_dir: str = "recordings",
                     outputs_dir: str = "outputs",
                     emotes_dir: str = "emotes") -> dict:
    p = str(Path(path).expanduser().resolve())
    now = now_iso()
    existing = db.query_one("SELECT * FROM workspaces WHERE path = ?", (p,))
    if existing:
        db.execute(
            "UPDATE workspaces SET recordings_dir=?, outputs_dir=?, emotes_dir=?, "
            "last_opened_at=? WHERE id=?",
            (recordings_dir, outputs_dir, emotes_dir, now, existing["id"]))
        wid = existing["id"]
    else:
        wid = db.execute(
            "INSERT INTO workspaces(path, recordings_dir, outputs_dir, emotes_dir, "
            "is_current, last_opened_at, created_at) VALUES (?,?,?,?,0,?,?)",
            (p, recordings_dir, outputs_dir, emotes_dir, now, now))
    return db.query_one("SELECT * FROM workspaces WHERE id = ?", (wid,)) or {}


def set_current_workspace(db: Database, path: str | Path) -> dict:
    p = str(Path(path).expanduser().resolve())
    ws = upsert_workspace(db, p)
    with db.transaction() as conn:
        conn.execute("UPDATE workspaces SET is_current = 0")
        conn.execute(
            "UPDATE workspaces SET is_current = 1, last_opened_at = ? WHERE id = ?",
            (now_iso(), ws["id"]))
    return db.query_one("SELECT * FROM workspaces WHERE id = ?", (ws["id"],)) or {}


def get_current_workspace(db: Database) -> dict | None:
    return db.query_one(
        "SELECT * FROM workspaces WHERE is_current = 1 ORDER BY id DESC LIMIT 1")


def list_workspaces(db: Database) -> list[dict]:
    return db.query("SELECT * FROM workspaces ORDER BY last_opened_at DESC, id DESC")


def get_workspace(db: Database, workspace_id: int) -> dict | None:
    return db.query_one("SELECT * FROM workspaces WHERE id = ?", (workspace_id,))


# --------------------------------------------------------------------------
# profiles
# --------------------------------------------------------------------------

_PROFILE_SECTIONS = ("danmaku", "emote", "encode", "split", "upload", "post")


def _profile_row(row: dict | None) -> dict | None:
    if not row:
        return None
    out = dict(row)
    for sec in _PROFILE_SECTIONS:
        raw = out.get(f"{sec}_json")
        out[sec] = _loads(raw, {})
    return out


def create_profile(db: Database, name: str, *,
                   danmaku: dict | None = None, emote: dict | None = None,
                   encode: dict | None = None, split: dict | None = None,
                   upload: dict | None = None, post: dict | None = None,
                   schema_version: int = 2) -> dict:
    now = now_iso()
    pid = db.execute(
        "INSERT INTO profiles(name, danmaku_json, emote_json, encode_json, "
        "split_json, upload_json, post_json, schema_version, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (name, _dumps(danmaku or {}), _dumps(emote or {}),
         _dumps(encode or {}), _dumps(split or {}), _dumps(upload or {}),
         _dumps(post or {}), int(schema_version), now, now))
    return get_profile(db, pid) or {}


def get_profile(db: Database, profile_id: int) -> dict | None:
    row = db.query_one("SELECT * FROM profiles WHERE id = ?", (profile_id,))
    return _profile_row(row)


def list_profiles(db: Database) -> list[dict]:
    rows = db.query("SELECT * FROM profiles ORDER BY id")
    return [_profile_row(r) for r in rows]


def update_profile(db: Database, profile_id: int, **fields) -> dict | None:
    current = db.query_one("SELECT * FROM profiles WHERE id = ?", (profile_id,))
    if not current:
        return None
    updates: list[str] = []
    params: list[Any] = []
    if "name" in fields and fields["name"] is not None:
        updates.append("name = ?")
        params.append(str(fields["name"]))
    for sec in _PROFILE_SECTIONS:
        if sec in fields and fields[sec] is not None:
            updates.append(f"{sec}_json = ?")
            params.append(_dumps(fields[sec]))
    if "schema_version" in fields and fields["schema_version"] is not None:
        updates.append("schema_version = ?")
        params.append(int(fields["schema_version"]))
    if updates:
        updates.append("updated_at = ?")
        params.append(now_iso())
        params.append(profile_id)
        db.execute(
            f"UPDATE profiles SET {', '.join(updates)} WHERE id = ?", params)
    return get_profile(db, profile_id)


def delete_profile(db: Database, profile_id: int) -> bool:
    existing = db.query_one("SELECT id FROM profiles WHERE id = ?", (profile_id,))
    if not existing:
        return False
    db.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))
    return True


def ensure_default_profile(db: Database, data: dict | None = None) -> dict:
    existing = db.query_one("SELECT id FROM profiles ORDER BY id LIMIT 1")
    if existing:
        return get_profile(db, existing["id"]) or {}
    data = data or {}
    return create_profile(
        db, data.get("name") or "默认预设",
        danmaku=data.get("danmaku") or {},
        emote=data.get("emote") or {},
        encode=data.get("encode") or {},
        split=data.get("split") or {},
        upload=data.get("upload") or {},
        post=data.get("post") or {"backup": {"enabled": False},
                                  "cleanup": {"mode": "keep"}},
        schema_version=int(data.get("schema_version") or 2))


# --------------------------------------------------------------------------
# rooms
# --------------------------------------------------------------------------

def upsert_room(db: Database, room_id: int, *, name: str | None = None,
                profile_id: int | None = None,
                auto_record: bool | None = None,
                auto_pipeline: bool | None = None,
                last_qn: int | None = None,
                last_host: str | None = None,
                last_status: str | None = None) -> dict:
    rid = int(room_id)
    current = db.query_one("SELECT * FROM rooms WHERE room_id = ?", (rid,))
    now = now_iso()
    if current is None:
        db.execute(
            "INSERT INTO rooms(room_id, name, profile_id, auto_record, "
            "auto_pipeline, last_qn, last_host, last_status, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (rid, name or "", profile_id, int(bool(auto_record)),
             int(bool(auto_pipeline)), last_qn, last_host or "",
             last_status or "", now))
    else:
        merged = dict(current)
        if name is not None:
            merged["name"] = name
        if profile_id is not None:
            merged["profile_id"] = profile_id
        if auto_record is not None:
            merged["auto_record"] = int(bool(auto_record))
        if auto_pipeline is not None:
            merged["auto_pipeline"] = int(bool(auto_pipeline))
        if last_qn is not None:
            merged["last_qn"] = last_qn
        if last_host is not None:
            merged["last_host"] = last_host
        if last_status is not None:
            merged["last_status"] = last_status
        db.execute(
            "UPDATE rooms SET name=?, profile_id=?, auto_record=?, auto_pipeline=?, "
            "last_qn=?, last_host=?, last_status=?, updated_at=? WHERE room_id=?",
            (merged["name"], merged["profile_id"], merged["auto_record"],
             merged["auto_pipeline"], merged["last_qn"], merged["last_host"],
             merged["last_status"], now, rid))
    return get_room(db, rid) or {}


def get_room(db: Database, room_id: int) -> dict | None:
    return db.query_one("SELECT * FROM rooms WHERE room_id = ?", (int(room_id),))


def list_rooms(db: Database) -> list[dict]:
    return db.query("SELECT * FROM rooms ORDER BY room_id")


def delete_room(db: Database, room_id: int) -> bool:
    if not get_room(db, room_id):
        return False
    db.execute("DELETE FROM rooms WHERE room_id = ?", (int(room_id),))
    return True


# --------------------------------------------------------------------------
# sessions
# --------------------------------------------------------------------------

def _session_row(row: dict | None) -> dict | None:
    if not row:
        return None
    out = dict(row)
    out["raw_files"] = _loads(out.get("raw_files_json"), [])
    return out


def upsert_session(db: Database, room_id: int, session_key: str, *,
                   record_date: str = "", live_title: str = "",
                   state: str = "recording",
                   raw_files: list | None = None,
                   ended_at: str | None = None) -> dict:
    current = db.query_one(
        "SELECT * FROM sessions WHERE session_key = ?", (session_key,))
    now = now_iso()
    if current is None:
        sid = db.execute(
            "INSERT INTO sessions(room_id, session_key, record_date, live_title, "
            "raw_files_json, state, created_at, ended_at) VALUES (?,?,?,?,?,?,?,?)",
            (int(room_id), session_key, record_date, live_title,
             _dumps(raw_files or []), state, now, ended_at))
    else:
        sid = current["id"]
        files = raw_files if raw_files is not None else _loads(
            current.get("raw_files_json"), [])
        db.execute(
            "UPDATE sessions SET room_id=?, record_date=?, live_title=?, "
            "raw_files_json=?, state=?, ended_at=? WHERE id=?",
            (int(room_id), record_date or current["record_date"],
             live_title or current["live_title"], _dumps(files), state,
             ended_at if ended_at is not None else current["ended_at"], sid))
    return get_session(db, sid) or {}


def get_session(db: Database, session_id: int) -> dict | None:
    row = db.query_one("SELECT * FROM sessions WHERE id = ?", (int(session_id),))
    return _session_row(row)


def get_session_by_key(db: Database, session_key: str) -> dict | None:
    row = db.query_one(
        "SELECT * FROM sessions WHERE session_key = ?", (session_key,))
    return _session_row(row)


def list_sessions(db: Database, *, room_id: int | None = None,
                  state: str | None = None) -> list[dict]:
    sql = "SELECT * FROM sessions"
    where: list[str] = []
    params: list[Any] = []
    if room_id is not None:
        where.append("room_id = ?")
        params.append(int(room_id))
    if state:
        where.append("state = ?")
        params.append(state)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC"
    return [_session_row(r) for r in db.query(sql, params)]


def update_session(db: Database, session_id: int, **fields) -> dict | None:
    current = db.query_one("SELECT * FROM sessions WHERE id = ?", (int(session_id),))
    if not current:
        return None
    merged = dict(current)
    if "state" in fields and fields["state"] is not None:
        merged["state"] = fields["state"]
    if "live_title" in fields and fields["live_title"] is not None:
        merged["live_title"] = fields["live_title"]
    if "record_date" in fields and fields["record_date"] is not None:
        merged["record_date"] = fields["record_date"]
    if "raw_files" in fields and fields["raw_files"] is not None:
        merged["raw_files_json"] = _dumps(fields["raw_files"])
    if "ended_at" in fields:
        merged["ended_at"] = fields["ended_at"]
    db.execute(
        "UPDATE sessions SET state=?, live_title=?, record_date=?, "
        "raw_files_json=?, ended_at=? WHERE id=?",
        (merged["state"], merged["live_title"], merged["record_date"],
         merged["raw_files_json"], merged["ended_at"], int(session_id)))
    return get_session(db, session_id)


def add_session_file(db: Database, session_id: int, path: str | Path) -> dict | None:
    session = get_session(db, session_id)
    if not session:
        return None
    files = list(session.get("raw_files") or [])
    text = str(path)
    if text not in files:
        files.append(text)
    return update_session(db, session_id, raw_files=files)


# --------------------------------------------------------------------------
# tasks
# --------------------------------------------------------------------------

def _task_row(row: dict | None) -> dict | None:
    if not row:
        return None
    out = dict(row)
    out["output"] = _loads(out.get("output_json"), {})
    out["payload"] = _loads(out.get("payload_json"), {})
    return out


def create_task(db: Database, session_id: int | None, step: str, *,
                status: str = "PENDING", payload: dict | None = None,
                max_attempts: int = 3, log_path: str | None = None,
                external_id: str | None = None) -> dict:
    now = now_iso()
    tid = db.execute(
        "INSERT INTO tasks(session_id, step, status, payload_json, max_attempts, "
        "log_path, external_id, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (session_id, step, status, _dumps(payload or {}), int(max_attempts),
         log_path, external_id, now, now))
    return get_task(db, tid) or {}


def get_task(db: Database, task_id: int) -> dict | None:
    row = db.query_one("SELECT * FROM tasks WHERE id = ?", (int(task_id),))
    return _task_row(row)


def list_tasks(db: Database, *, session_id: int | None = None,
               status: str | None = None, step: str | None = None,
               limit: int = 200) -> list[dict]:
    sql = "SELECT * FROM tasks"
    where: list[str] = []
    params: list[Any] = []
    if session_id is not None:
        where.append("session_id = ?")
        params.append(int(session_id))
    if status:
        where.append("status = ?")
        params.append(status)
    if step:
        where.append("step = ?")
        params.append(step)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id ASC LIMIT ?"
    params.append(int(limit))
    return [_task_row(r) for r in db.query(sql, params)]


def update_task(db: Database, task_id: int, **fields) -> dict | None:
    current = db.query_one("SELECT * FROM tasks WHERE id = ?", (int(task_id),))
    if not current:
        return None
    allowed = {
        "status", "progress_float", "speed_text", "eta_sec", "attempt",
        "max_attempts", "error_code", "error_msg", "external_id", "log_path",
        "started_at", "finished_at",
    }
    updates: list[str] = []
    params: list[Any] = []
    for key in allowed:
        if key in fields:
            updates.append(f"{key} = ?")
            params.append(fields[key])
    if "output" in fields:
        updates.append("output_json = ?")
        params.append(_dumps(fields["output"]))
    if "output_json" in fields:
        updates.append("output_json = ?")
        params.append(_dumps(fields["output_json"]))
    if "payload" in fields:
        updates.append("payload_json = ?")
        params.append(_dumps(fields["payload"]))
    if "payload_json" in fields:
        updates.append("payload_json = ?")
        params.append(_dumps(fields["payload_json"]))
    if updates:
        updates.append("updated_at = ?")
        params.append(now_iso())
        params.append(int(task_id))
        db.execute(f"UPDATE tasks SET {', '.join(updates)} WHERE id = ?", params)
    return get_task(db, task_id)


def reset_running_tasks(db: Database, status: str = "PENDING") -> int:
    """Crash recovery: RUNNING tasks go back to PENDING/RETRY_WAIT."""
    rows = db.query("SELECT id FROM tasks WHERE status = 'RUNNING'")
    if not rows:
        return 0
    with db.transaction() as conn:
        conn.execute(
            "UPDATE tasks SET status = ?, updated_at = ?, error_code = ?, "
            "error_msg = ? WHERE status = 'RUNNING'",
            (status, now_iso(), "restarted",
             "服务重启，任务已恢复到待执行队列"))
    return len(rows)


def next_pending_task(db: Database) -> dict | None:
    row = db.query_one(
        "SELECT * FROM tasks WHERE status IN ('PENDING','RETRY_WAIT') "
        "ORDER BY id ASC LIMIT 1")
    return _task_row(row)


# --------------------------------------------------------------------------
# upload chunks
# --------------------------------------------------------------------------

def upsert_upload_chunk(db: Database, task_id: int | None, file_path: str,
                        file_size: int, file_mtime: int, *,
                        upload_id: str = "", upos_uri: str = "",
                        endpoint: str = "", auth: str = "",
                        chunk_size: int = 0,
                        done_parts: list[int] | None = None) -> dict:
    now = now_iso()
    existing = db.query_one(
        "SELECT * FROM upload_chunks WHERE task_id IS ? AND file_path = ? "
        "AND file_size = ? AND file_mtime = ?",
        (task_id, file_path, int(file_size), int(file_mtime)))
    if existing:
        db.execute(
            "UPDATE upload_chunks SET upload_id=?, upos_uri=?, endpoint=?, "
            "auth=?, chunk_size=?, done_parts_json=?, updated_at=? WHERE id=?",
            (upload_id, upos_uri, endpoint, auth, int(chunk_size),
             _dumps(done_parts or []), now, existing["id"]))
        cid = existing["id"]
    else:
        cid = db.execute(
            "INSERT INTO upload_chunks(task_id, file_path, file_size, file_mtime, "
            "upload_id, upos_uri, endpoint, auth, chunk_size, done_parts_json, "
            "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (task_id, file_path, int(file_size), int(file_mtime), upload_id,
             upos_uri, endpoint, auth, int(chunk_size),
             _dumps(done_parts or []), now))
    row = db.query_one("SELECT * FROM upload_chunks WHERE id = ?", (cid,))
    return _chunk_row(row) if row else {}


def _chunk_row(row: dict | None) -> dict | None:
    if not row:
        return None
    out = dict(row)
    out["done_parts"] = _loads(out.get("done_parts_json"), [])
    return out


def get_upload_chunk(db: Database, task_id: int, file_path: str,
                     file_size: int, file_mtime: int) -> dict | None:
    row = db.query_one(
        "SELECT * FROM upload_chunks WHERE task_id = ? AND file_path = ? "
        "AND file_size = ? AND file_mtime = ?",
        (int(task_id), file_path, int(file_size), int(file_mtime)))
    return _chunk_row(row)


def list_upload_chunks(db: Database, task_id: int | None = None) -> list[dict]:
    if task_id is None:
        rows = db.query("SELECT * FROM upload_chunks ORDER BY id")
    else:
        rows = db.query(
            "SELECT * FROM upload_chunks WHERE task_id = ? ORDER BY id",
            (int(task_id),))
    return [_chunk_row(r) for r in rows]


def delete_upload_chunks(db: Database, task_id: int) -> None:
    db.execute("DELETE FROM upload_chunks WHERE task_id = ?", (int(task_id),))


# --------------------------------------------------------------------------
# accounts
# --------------------------------------------------------------------------

def upsert_account(db: Database, role: str, *, mid: str = "", uname: str = "",
                   secret_ref: str = "", last_check_ok: bool = False,
                   last_check_msg: str = "") -> dict:
    role = str(role)
    existing = db.query_one(
        "SELECT * FROM accounts WHERE role = ? AND mid = ?", (role, str(mid)))
    now = now_iso()
    if existing:
        db.execute(
            "UPDATE accounts SET uname=?, secret_ref=?, last_check_ok=?, "
            "last_check_msg=?, updated_at=? WHERE id=?",
            (uname or existing["uname"], secret_ref or existing["secret_ref"],
             int(bool(last_check_ok)), last_check_msg, now, existing["id"]))
        aid = existing["id"]
    else:
        aid = db.execute(
            "INSERT INTO accounts(role, mid, uname, secret_ref, last_check_ok, "
            "last_check_msg, updated_at) VALUES (?,?,?,?,?,?,?)",
            (role, str(mid), uname, secret_ref, int(bool(last_check_ok)),
             last_check_msg, now))
    return get_account(db, aid) or {}


def get_account(db: Database, account_id: int) -> dict | None:
    return db.query_one("SELECT * FROM accounts WHERE id = ?", (int(account_id),))


def list_accounts(db: Database, role: str | None = None) -> list[dict]:
    if role:
        return db.query(
            "SELECT * FROM accounts WHERE role = ? ORDER BY id", (role,))
    return db.query("SELECT * FROM accounts ORDER BY id")


def delete_account(db: Database, account_id: int) -> bool:
    if not get_account(db, account_id):
        return False
    db.execute("DELETE FROM accounts WHERE id = ?", (int(account_id),))
    return True


def update_account_verify(db: Database, account_id: int, ok: bool,
                          message: str = "") -> dict | None:
    if not get_account(db, account_id):
        return None
    db.execute(
        "UPDATE accounts SET last_check_ok=?, last_check_msg=?, updated_at=? "
        "WHERE id=?",
        (int(bool(ok)), message, now_iso(), int(account_id)))
    return get_account(db, account_id)


# --------------------------------------------------------------------------
# emote package cache
# --------------------------------------------------------------------------

def get_emote_package_map(db: Database) -> dict[str, int]:
    rows = db.query("SELECT token_key, package_id FROM emote_package_cache")
    return {r["token_key"]: int(r["package_id"]) for r in rows}


def set_emote_package_map(db: Database, token_key: str, package_id: int,
                          package_name: str = "") -> None:
    now = now_iso()
    existing = db.query_one(
        "SELECT token_key FROM emote_package_cache WHERE token_key = ?",
        (token_key,))
    if existing:
        db.execute(
            "UPDATE emote_package_cache SET package_id=?, package_name=?, "
            "updated_at=? WHERE token_key=?",
            (int(package_id), package_name, now, token_key))
    else:
        db.execute(
            "INSERT INTO emote_package_cache(token_key, package_id, package_name, "
            "updated_at) VALUES (?,?,?,?)",
            (token_key, int(package_id), package_name, now))


def get_meta(db: Database, key: str, default: str = "") -> str:
    row = db.query_one("SELECT value FROM app_meta WHERE key = ?", (key,))
    return row["value"] if row else default


def set_meta(db: Database, key: str, value: str) -> None:
    db.execute(
        "INSERT INTO app_meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)))
