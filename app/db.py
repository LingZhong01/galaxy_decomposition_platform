from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


APP_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_ROOT = Path(os.getenv("PLATFORM_RUNTIME_ROOT", APP_ROOT / "runtime")).resolve()
DB_PATH = Path(os.getenv("PLATFORM_DB_PATH", RUNTIME_ROOT / "platform.sqlite3")).resolve()
STORAGE_ROOT = Path(os.getenv("PLATFORM_STORAGE_ROOT", RUNTIME_ROOT / "storage")).resolve()


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',
    is_active INTEGER NOT NULL DEFAULT 1,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT,
    last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(user_id)
);

CREATE TABLE IF NOT EXISTS login_attempts (
    username TEXT NOT NULL,
    client_ip TEXT NOT NULL,
    failed_count INTEGER NOT NULL DEFAULT 0,
    last_failed_at TEXT NOT NULL,
    locked_until TEXT,
    PRIMARY KEY(username, client_ip)
);

CREATE TABLE IF NOT EXISTS password_reset_requests (
    request_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Pending',
    requested_at TEXT NOT NULL,
    requested_ip TEXT NOT NULL,
    resolved_at TEXT,
    resolved_by TEXT,
    FOREIGN KEY(user_id) REFERENCES users(user_id),
    FOREIGN KEY(resolved_by) REFERENCES users(user_id),
    CHECK(status IN ('Pending','Resolved','Cancelled'))
);

CREATE INDEX IF NOT EXISTS idx_password_reset_pending
ON password_reset_requests(status, requested_at, user_id);

CREATE UNIQUE INDEX IF NOT EXISTS idx_password_reset_one_pending
ON password_reset_requests(user_id) WHERE status='Pending';

CREATE TABLE IF NOT EXISTS user_model_settings (
    user_id TEXT NOT NULL,
    purpose TEXT NOT NULL,
    api_format TEXT NOT NULL DEFAULT '',
    base_url TEXT NOT NULL,
    api_key_encrypted TEXT NOT NULL,
    model_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    tested_at TEXT,
    test_status TEXT,
    test_message TEXT,
    PRIMARY KEY(user_id, purpose),
    FOREIGN KEY(user_id) REFERENCES users(user_id)
);

CREATE TABLE IF NOT EXISTS projects (
    project_id TEXT PRIMARY KEY,
    project_name TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(owner_id, project_name),
    FOREIGN KEY(owner_id) REFERENCES users(user_id)
);

CREATE TABLE IF NOT EXISTS project_members (
    project_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'viewer',
    added_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(project_id, user_id),
    FOREIGN KEY(project_id) REFERENCES projects(project_id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES users(user_id),
    FOREIGN KEY(added_by) REFERENCES users(user_id),
    CHECK(role IN ('viewer'))
);

CREATE INDEX IF NOT EXISTS idx_project_members_user ON project_members(user_id, project_id);

CREATE TABLE IF NOT EXISTS galaxy_targets (
    project_id TEXT NOT NULL,
    galaxy_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    data_type TEXT NOT NULL DEFAULT 'single_band',
    current_source_version_id TEXT,
    accepted_node_id TEXT,
    accepted_from_fit_task_id TEXT,
    accepted_by TEXT,
    accepted_at TEXT,
    initial_fit_instruction TEXT NOT NULL DEFAULT '',
    is_deleted INTEGER NOT NULL DEFAULT 0,
    deleted_at TEXT,
    deleted_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(project_id, galaxy_id),
    FOREIGN KEY(project_id) REFERENCES projects(project_id)
);

CREATE TABLE IF NOT EXISTS source_versions (
    source_version_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    galaxy_id TEXT NOT NULL,
    version_index INTEGER NOT NULL,
    band TEXT,
    storage_dir TEXT NOT NULL,
    files_json TEXT NOT NULL DEFAULT '[]',
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    thumbnail_path TEXT,
    thumbnail_status TEXT NOT NULL DEFAULT 'pending',
    thumbnail_error TEXT,
    FOREIGN KEY(project_id, galaxy_id) REFERENCES galaxy_targets(project_id, galaxy_id),
    UNIQUE(project_id, galaxy_id, version_index)
);

CREATE TABLE IF NOT EXISTS fit_tasks (
    fit_task_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    task_name TEXT NOT NULL,
    task_type TEXT NOT NULL,
    entry_source TEXT NOT NULL,
    source_fit_task_id TEXT,
    note TEXT NOT NULL DEFAULT '',
    common_instruction TEXT NOT NULL DEFAULT '',
    fitting_mode TEXT NOT NULL DEFAULT 'Image Fitting',
    data_type TEXT NOT NULL DEFAULT 'single_band',
    fit_max_round INTEGER NOT NULL DEFAULT 3,
    task_status TEXT NOT NULL,
    target_count INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    submitted_at TEXT,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(project_id) REFERENCES projects(project_id)
);

-- HTTP-level idempotency for task creation. Kept separate from fit_tasks so
-- existing positional INSERT statements and historical databases stay
-- compatible.
CREATE TABLE IF NOT EXISTS fit_task_requests (
    owner_id TEXT NOT NULL,
    request_key TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    fit_task_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(owner_id, request_key)
);

CREATE TABLE IF NOT EXISTS deleted_fit_tasks (
    fit_task_id TEXT PRIMARY KEY REFERENCES fit_tasks(fit_task_id),
    deleted_by TEXT NOT NULL,
    deleted_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fit_task_targets (
    fit_task_target_id TEXT PRIMARY KEY,
    fit_task_id TEXT NOT NULL,
    galaxy_id TEXT NOT NULL,
    base_node_id TEXT,
    source_version_id TEXT NOT NULL,
    target_instruction TEXT,
    effective_instruction TEXT NOT NULL,
    instruction_mode TEXT NOT NULL DEFAULT 'append',
    fitting_status TEXT NOT NULL DEFAULT 'Pending',
    ai_selected_node_id TEXT,
    communication_task_id TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(fit_task_id, galaxy_id),
    FOREIGN KEY(fit_task_id) REFERENCES fit_tasks(fit_task_id)
);

CREATE INDEX IF NOT EXISTS idx_target_tasks_by_galaxy ON fit_task_targets(galaxy_id, fit_task_id);

CREATE TABLE IF NOT EXISTS result_nodes (
    node_id TEXT PRIMARY KEY,
    parent_node_id TEXT,
    project_id TEXT NOT NULL,
    galaxy_id TEXT NOT NULL,
    source_version_id TEXT NOT NULL,
    fit_task_id TEXT NOT NULL,
    fit_task_target_id TEXT NOT NULL,
    fit_run_id TEXT NOT NULL,
    round_id TEXT NOT NULL,
    round_index INTEGER NOT NULL,
    child_index INTEGER NOT NULL DEFAULT 1,
    display_name TEXT NOT NULL,
    data_type TEXT NOT NULL,
    fitting_mode TEXT NOT NULL,
    fit_type TEXT NOT NULL DEFAULT 'AI',
    fitting_status TEXT NOT NULL,
    validation_status TEXT NOT NULL DEFAULT 'Unverified',
    is_final_selected INTEGER NOT NULL DEFAULT 0,
    is_deleted INTEGER NOT NULL DEFAULT 0,
    input_dir TEXT NOT NULL,
    output_dir TEXT NOT NULL,
    input_dir_file_list TEXT NOT NULL DEFAULT '[]',
    output_dir_file_list TEXT NOT NULL DEFAULT '[]',
    model_response TEXT,
    result_summary TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(parent_node_id) REFERENCES result_nodes(node_id),
    FOREIGN KEY(fit_task_id) REFERENCES fit_tasks(fit_task_id),
    FOREIGN KEY(fit_task_target_id) REFERENCES fit_task_targets(fit_task_target_id)
);

CREATE INDEX IF NOT EXISTS idx_nodes_target ON result_nodes(project_id, galaxy_id, round_index);
CREATE INDEX IF NOT EXISTS idx_nodes_task_target ON result_nodes(fit_task_target_id);

CREATE TABLE IF NOT EXISTS fit_runs (
    fit_run_id TEXT PRIMARY KEY,
    node_id TEXT NOT NULL,
    fit_task_id TEXT NOT NULL,
    fit_task_target_id TEXT NOT NULL,
    attempt_index INTEGER NOT NULL DEFAULT 1,
    algorithm TEXT NOT NULL DEFAULT 'galfit-agent',
    run_status TEXT NOT NULL,
    external_task_id TEXT,
    command TEXT,
    started_at TEXT,
    completed_at TEXT,
    exit_code INTEGER,
    error_message TEXT,
    FOREIGN KEY(node_id) REFERENCES result_nodes(node_id)
);

CREATE TABLE IF NOT EXISTS fit_task_reviews (
    fit_task_id TEXT NOT NULL,
    galaxy_id TEXT NOT NULL,
    ai_selected_node_id TEXT,
    review_result_node_id TEXT,
    selection_source TEXT NOT NULL DEFAULT 'ai_default',
    review_status TEXT NOT NULL DEFAULT 'Unreviewed',
    accepted_node_id TEXT,
    refine_from_node_id TEXT,
    refine_instruction TEXT NOT NULL DEFAULT '',
    conversation_id TEXT,
    reviewed_by TEXT,
    reviewed_at TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(fit_task_id, galaxy_id),
    FOREIGN KEY(fit_task_id) REFERENCES fit_tasks(fit_task_id)
);

CREATE TABLE IF NOT EXISTS review_conversations (
    conversation_id TEXT PRIMARY KEY,
    fit_task_id TEXT NOT NULL,
    galaxy_id TEXT NOT NULL DEFAULT '*',
    initial_node_id TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    prepared_at TEXT,
    context_digest TEXT
);

CREATE TABLE IF NOT EXISTS review_messages (
    message_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    context_node_id TEXT,
    proposal_json TEXT,
    created_at TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'task',
    galaxy_id TEXT,
    FOREIGN KEY(conversation_id) REFERENCES review_conversations(conversation_id)
);

CREATE TABLE IF NOT EXISTS review_events (
    event_id TEXT PRIMARY KEY,
    fit_task_id TEXT NOT NULL,
    galaxy_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    operator_id TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS export_jobs (
    export_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    galaxy_ids_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Pending',
    file_path TEXT,
    file_name TEXT,
    file_size INTEGER,
    sha256 TEXT,
    snapshot_fingerprint TEXT,
    snapshot_json TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    expires_at TEXT NOT NULL,
    FOREIGN KEY(owner_id) REFERENCES users(user_id),
    FOREIGN KEY(project_id) REFERENCES projects(project_id)
);

CREATE INDEX IF NOT EXISTS idx_export_jobs_owner ON export_jobs(owner_id, created_at);

CREATE TABLE IF NOT EXISTS export_tokens (
    token_hash TEXT PRIMARY KEY,
    export_id TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    last_used_at TEXT,
    FOREIGN KEY(export_id) REFERENCES export_jobs(export_id),
    FOREIGN KEY(created_by) REFERENCES users(user_id)
);

CREATE INDEX IF NOT EXISTS idx_export_tokens_job ON export_tokens(export_id, expires_at);
"""


def _password_hash(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000)
    return f"pbkdf2_sha256${salt}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        _, salt, _ = encoded.split("$", 2)
    except ValueError:
        return False
    return secrets.compare_digest(_password_hash(password, salt), encoded)


def hash_password(password: str) -> str:
    return _password_hash(password)


def _ensure_user_columns(conn: sqlite3.Connection) -> None:
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
    additions = {
        "role": "TEXT NOT NULL DEFAULT 'user'",
        "is_active": "INTEGER NOT NULL DEFAULT 1",
        "must_change_password": "INTEGER NOT NULL DEFAULT 0",
        "updated_at": "TEXT",
        "last_login_at": "TEXT",
    }
    for name, definition in additions.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE users ADD COLUMN {name} {definition}")


def _ensure_column(conn: sqlite3.Connection, table: str, name: str, definition: str) -> None:
    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if name not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def _task_root_id(conn: sqlite3.Connection, fit_task_id: str) -> str:
    current = fit_task_id
    seen: set[str] = set()
    while current and current not in seen:
        seen.add(current)
        row = conn.execute("SELECT source_fit_task_id FROM fit_tasks WHERE fit_task_id=?", (current,)).fetchone()
        if not row or not row["source_fit_task_id"]:
            return current
        current = row["source_fit_task_id"]
    return fit_task_id


def _migrate_task_conversations(conn: sqlite3.Connection) -> None:
    """Merge legacy per-target conversations into one conversation per root task."""
    _ensure_column(conn, "review_conversations", "prepared_at", "TEXT")
    _ensure_column(conn, "review_conversations", "context_digest", "TEXT")
    _ensure_column(conn, "review_messages", "scope", "TEXT NOT NULL DEFAULT 'task'")
    _ensure_column(conn, "review_messages", "galaxy_id", "TEXT")

    conversations = [dict(row) for row in conn.execute(
        "SELECT * FROM review_conversations ORDER BY created_at,conversation_id"
    ).fetchall()]
    grouped: dict[str, list[dict[str, Any]]] = {}
    for conversation in conversations:
        root_id = _task_root_id(conn, conversation["fit_task_id"])
        grouped.setdefault(root_id, []).append(conversation)

    for root_id, rows in grouped.items():
        canonical = rows[0]
        canonical_id = canonical["conversation_id"]
        for legacy in rows[1:]:
            legacy_id = legacy["conversation_id"]
            conn.execute("UPDATE review_messages SET conversation_id=? WHERE conversation_id=?", (canonical_id, legacy_id))
            conn.execute("UPDATE fit_task_reviews SET conversation_id=? WHERE conversation_id=?", (canonical_id, legacy_id))
            conn.execute("DELETE FROM review_conversations WHERE conversation_id=?", (legacy_id,))
        conn.execute(
            """UPDATE review_conversations
               SET fit_task_id=?,galaxy_id='*',initial_node_id=NULL,updated_at=?
               WHERE conversation_id=?""",
            (root_id, now(), canonical_id),
        )
        conn.execute("UPDATE fit_task_reviews SET conversation_id=? WHERE fit_task_id=?", (canonical_id, root_id))

    # A review may exist without a conversation after importing older data.
    task_ids = [row["fit_task_id"] for row in conn.execute("SELECT DISTINCT fit_task_id FROM fit_task_reviews").fetchall()]
    for task_id in task_ids:
        root_id = _task_root_id(conn, task_id)
        existing = conn.execute("SELECT conversation_id FROM review_conversations WHERE fit_task_id=?", (root_id,)).fetchone()
        if existing:
            conversation_id = existing["conversation_id"]
        else:
            conversation_id = f"CONV-{secrets.token_hex(6).upper()}"
            task = conn.execute("SELECT owner_id FROM fit_tasks WHERE fit_task_id=?", (root_id,)).fetchone()
            stamp = now()
            conn.execute(
                """INSERT INTO review_conversations(
                       conversation_id,fit_task_id,galaxy_id,initial_node_id,status,created_by,created_at,updated_at
                   ) VALUES(?,?,'*',NULL,'active',?,?,?)""",
                (conversation_id, root_id, task["owner_id"] if task else "system", stamp, stamp),
            )
        conn.execute("UPDATE fit_task_reviews SET conversation_id=? WHERE fit_task_id=?", (conversation_id, root_id))
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_review_conversation_task ON review_conversations(fit_task_id)")


def init_database() -> None:
    STORAGE_ROOT.mkdir(parents=True, exist_ok=True)
    from .model_settings import ensure_key_file

    ensure_key_file(RUNTIME_ROOT)
    with connect() as conn:
        conn.executescript(SCHEMA)
        _ensure_user_columns(conn)
        _ensure_column(conn, "fit_task_targets", "expert_components", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "fit_tasks", "workflow_mode", "TEXT NOT NULL DEFAULT 'standard'")
        _ensure_column(conn, "fit_tasks", "expert_components", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "source_versions", "thumbnail_path", "TEXT")
        _ensure_column(conn, "source_versions", "thumbnail_status", "TEXT NOT NULL DEFAULT 'pending'")
        _ensure_column(conn, "source_versions", "thumbnail_error", "TEXT")
        _ensure_column(conn, "source_versions", "source_generation", "INTEGER NOT NULL DEFAULT 1")
        _ensure_column(conn, "galaxy_targets", "source_generation", "INTEGER NOT NULL DEFAULT 1")
        _ensure_column(conn, "galaxy_targets", "is_deleted", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "galaxy_targets", "initial_fit_instruction", "TEXT NOT NULL DEFAULT ''")
        # Legacy requirements were executed with standard prompts, even if they named components.
        _ensure_column(conn, "galaxy_targets", "expert_components", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "galaxy_targets", "deleted_at", "TEXT")
        _ensure_column(conn, "galaxy_targets", "deleted_by", "TEXT")
        _ensure_column(conn, "user_model_settings", "api_format", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "export_jobs", "snapshot_fingerprint", "TEXT")
        _ensure_column(conn, "export_jobs", "snapshot_json", "TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_export_jobs_snapshot "
            "ON export_jobs(owner_id,project_id,snapshot_fingerprint,status,expires_at)"
        )
        conn.execute("UPDATE user_model_settings SET api_format='anthropic' WHERE api_format='' AND purpose IN ('fit_agent','review_chat')")
        conn.execute("UPDATE user_model_settings SET api_format='openai' WHERE api_format='' AND purpose='mcp_analysis'")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_galaxy_targets_visible ON galaxy_targets(project_id,is_deleted,updated_at)"
        )
        _ensure_column(conn, "fit_task_reviews", "refine_instruction", "TEXT NOT NULL DEFAULT ''")
        _migrate_task_conversations(conn)
        bootstrap_enabled = os.getenv("BOOTSTRAP_ADMIN_ENABLED", "true").strip().lower() in {
            "1", "true", "yes", "on",
        }
        if bootstrap_enabled:
            bootstrap_username = os.getenv("BOOTSTRAP_ADMIN_USERNAME", "ZL").strip() or "ZL"
            bootstrap_display_name = os.getenv("BOOTSTRAP_ADMIN_DISPLAY_NAME", bootstrap_username).strip() or bootstrap_username
            bootstrap_password = os.getenv("BOOTSTRAP_ADMIN_PASSWORD", "galaxy123")
            stamp = now()
            conn.execute(
                """INSERT OR IGNORE INTO users(
                       user_id,username,display_name,password_hash,created_at,role,is_active,
                       must_change_password,updated_at,last_login_at
                   ) VALUES(?,?,?,?,?,'admin',1,1,?,NULL)""",
                ("USR-ZL-001", bootstrap_username, bootstrap_display_name, _password_hash(bootstrap_password), stamp, stamp),
            )
            if not conn.execute("SELECT 1 FROM users WHERE role='admin' AND is_active=1 LIMIT 1").fetchone():
                conn.execute(
                    "UPDATE users SET role='admin',is_active=1,updated_at=? WHERE username=?",
                    (stamp, bootstrap_username),
                )
            conn.execute(
                "INSERT OR IGNORE INTO projects VALUES (?, ?, ?, ?, ?, ?)",
                ("PRJ-KILOGAS-001", "KILOGAS", "USR-ZL-001", "本地单波段拟合项目", stamp, stamp),
            )


def row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def json_value(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def parse_json(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default
