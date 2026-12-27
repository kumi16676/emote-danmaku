-- emote-danmaku workspace schema (SQLite, WAL mode)

CREATE TABLE IF NOT EXISTS workspaces (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    recordings_dir TEXT NOT NULL DEFAULT 'recordings',
    outputs_dir TEXT NOT NULL DEFAULT 'outputs',
    emotes_dir TEXT NOT NULL DEFAULT 'emotes',
    is_current INTEGER NOT NULL DEFAULT 0,
    last_opened_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    danmaku_json TEXT NOT NULL DEFAULT '{}',
    emote_json TEXT NOT NULL DEFAULT '{}',
    encode_json TEXT NOT NULL DEFAULT '{}',
    split_json TEXT NOT NULL DEFAULT '{}',
    upload_json TEXT NOT NULL DEFAULT '{}',
    post_json TEXT NOT NULL DEFAULT '{}',
    schema_version INTEGER NOT NULL DEFAULT 2,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rooms (
    room_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    profile_id INTEGER REFERENCES profiles(id) ON DELETE SET NULL,
    auto_record INTEGER NOT NULL DEFAULT 0,
    auto_pipeline INTEGER NOT NULL DEFAULT 0,
    last_qn INTEGER,
    last_host TEXT NOT NULL DEFAULT '',
    last_status TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER,
    session_key TEXT NOT NULL UNIQUE,
    record_date TEXT NOT NULL DEFAULT '',
    live_title TEXT NOT NULL DEFAULT '',
    raw_files_json TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL DEFAULT 'recording',
    created_at TEXT NOT NULL,
    ended_at TEXT
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER REFERENCES sessions(id) ON DELETE CASCADE,
    step TEXT NOT NULL CHECK (step IN (
        'align','emote_fetch','make_ass','burn','split','upload','backup','cleanup'
    )),
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN (
        'PENDING','RUNNING','RETRY_WAIT','SUCCEEDED','FAILED','CANCELLED','SKIPPED'
    )),
    progress_float REAL NOT NULL DEFAULT 0,
    speed_text TEXT NOT NULL DEFAULT '',
    eta_sec REAL,
    attempt INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    error_code TEXT,
    error_msg TEXT,
    output_json TEXT NOT NULL DEFAULT '{}',
    external_id TEXT,
    log_path TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    started_at TEXT,
    finished_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS upload_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER REFERENCES tasks(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    file_size INTEGER NOT NULL DEFAULT 0,
    file_mtime INTEGER NOT NULL DEFAULT 0,
    upload_id TEXT NOT NULL DEFAULT '',
    upos_uri TEXT NOT NULL DEFAULT '',
    endpoint TEXT NOT NULL DEFAULT '',
    auth TEXT NOT NULL DEFAULT '',
    chunk_size INTEGER NOT NULL DEFAULT 0,
    done_parts_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL,
    UNIQUE(task_id, file_path, file_size, file_mtime)
);

CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL CHECK (role IN ('record','upload','emote')),
    mid TEXT NOT NULL DEFAULT '',
    uname TEXT NOT NULL DEFAULT '',
    secret_ref TEXT NOT NULL DEFAULT '',
    last_check_ok INTEGER NOT NULL DEFAULT 0,
    last_check_msg TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS emote_package_cache (
    token_key TEXT PRIMARY KEY,
    package_id INTEGER NOT NULL,
    package_name TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_tasks_session ON tasks(session_id);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_sessions_room ON sessions(room_id);
CREATE INDEX IF NOT EXISTS idx_upload_chunks_task ON upload_chunks(task_id);
