from __future__ import annotations

import asyncio
import json
import hashlib
import io
from functools import lru_cache
from PIL import Image
from starlette.middleware.gzip import GZipMiddleware
import mimetypes
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request as UrlRequest, urlopen
from uuid import uuid4

from fastapi import BackgroundTasks, Cookie, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from .db import RUNTIME_ROOT, STORAGE_ROOT, connect, hash_password, init_database, json_value, now, parse_json, row_dict, verify_password
from .model_settings import (
    PURPOSES,
    PURPOSE_META,
    decrypt_secret,
    encrypt_profile,
    encrypt_secret,
    profile_fingerprint,
    public_setting,
)
from .source_preview import render_source_preview
from .multiband_preview import render_multiband_preview
from .google_service_account import (
    service_account_access_token,
    vertex_model_name,
    vertex_openai_base_url,
)


APP_DIR = Path(__file__).resolve().parent
COMMUNICATION_SERVICE_URL = os.getenv("COMMUNICATION_SERVICE_URL", "http://127.0.0.1:8010").rstrip("/")
PLATFORM_PUBLIC_URL = os.getenv("PLATFORM_PUBLIC_URL", "http://127.0.0.1:4173").rstrip("/")
EXPORT_PUBLIC_URL = os.getenv("EXPORT_PUBLIC_URL", "").rstrip("/")
FIT_EXECUTION_MODE = os.getenv("FIT_EXECUTION_MODE", "mock").strip().lower()
CHAT_SERVICE_URL = os.getenv("CHAT_SERVICE_URL", "http://127.0.0.1:8030").rstrip("/")
SINGLE_BAND_ONLY = os.getenv("SINGLE_BAND_ONLY", "false").strip().lower() in {"1", "true", "yes", "on"}
SESSION_HOURS = int(os.getenv("SESSION_HOURS", "24"))
SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "false").strip().lower() in {"1", "true", "yes", "on"}
LOGIN_MAX_ATTEMPTS = max(3, int(os.getenv("LOGIN_MAX_ATTEMPTS", "5")))
LOGIN_LOCK_MINUTES = max(1, int(os.getenv("LOGIN_LOCK_MINUTES", "15")))
FITS_FILE_SUFFIXES = {".fit", ".fits"}
GALAXY_STRUCTURE_FILENAME = "galaxy_structure.txt"
MAX_GALAXY_STRUCTURE_BYTES = 64 * 1024
MAX_TARGET_INSTRUCTION_CHARS = 8000

class ListCompression(GZipMiddleware):
    """Compress only lists and static text. Never buffer SSE, ZIP or image streams."""
    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope.get("method") == "GET" and (
            path in {"/api/projects", "/api/targets", "/api/fit-tasks"}
            or re.fullmatch(r"/api/fit-tasks/[^/]+", path)
            or (path.startswith("/static/") and path.endswith((".js", ".css")))
        ):
            return await super().__call__(scope, receive, send)
        return await self.app(scope, receive, send)


app = FastAPI(title="Astro Workbench 4.0 Local MVP", version="0.1.0")
app.add_middleware(ListCompression, minimum_size=1024, compresslevel=4)
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")
templates = Jinja2Templates(directory=APP_DIR / "templates")


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "single_band_only": SINGLE_BAND_ONLY}


@app.on_event("startup")
def startup() -> None:
    init_database()
    reconcile_terminal_fit_state()


def uid(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:12].upper()}"


def current_user(session_token: str | None = Cookie(default=None)) -> dict[str, Any]:
    if not session_token:
        raise HTTPException(status_code=401, detail="请先登录")
    with connect() as conn:
        row = conn.execute(
            """SELECT u.* FROM sessions s JOIN users u ON u.user_id=s.user_id
               WHERE s.token=? AND s.expires_at>? AND u.is_active=1""",
            (session_token, now()),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=401, detail="登录已过期")
    return dict(row)


def owned_project(project_id: str, user_id: str) -> dict[str, Any]:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM projects WHERE project_id=? AND owner_id=?", (project_id, user_id)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="项目不存在")
    result = dict(row)
    result["access_role"] = "owner"
    return result


def accessible_project(project_id: str, user_id: str) -> dict[str, Any]:
    """Return a project visible to the user and the user's project role."""
    with connect() as conn:
        row = conn.execute(
            """SELECT p.*,
                      CASE WHEN p.owner_id=? THEN 'owner' ELSE pm.role END AS access_role
               FROM projects p
               LEFT JOIN project_members pm
                 ON pm.project_id=p.project_id AND pm.user_id=?
               WHERE p.project_id=? AND (p.owner_id=? OR pm.user_id=?)""",
            (user_id, user_id, project_id, user_id, user_id),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="项目不存在或未向你共享")
    return dict(row)


def ensure_project_file_access(path: Path, user_id: str) -> str:
    """Resolve an artifact path back to its project and enforce project access."""
    def is_within(candidate: Path, root_value: str | None) -> bool:
        if not root_value:
            return False
        try:
            candidate.relative_to(Path(root_value).resolve())
            return True
        except ValueError:
            return False

    def manifest_contains(candidate: Path, raw_manifest: str | None) -> bool:
        for item in parse_json(raw_manifest, []):
            item_path = item.get("path") if isinstance(item, dict) else None
            if item_path and Path(item_path).resolve() == candidate:
                return True
        return False

    project_id: str | None = None
    with connect() as conn:
        for row in conn.execute(
            "SELECT project_id,storage_dir,files_json FROM source_versions"
        ).fetchall():
            if is_within(path, row["storage_dir"]) or manifest_contains(path, row["files_json"]):
                project_id = row["project_id"]
                break
        if project_id is None:
            for row in conn.execute(
                """SELECT project_id,input_dir,output_dir,input_dir_file_list,output_dir_file_list
                   FROM result_nodes"""
            ).fetchall():
                if (
                    is_within(path, row["input_dir"])
                    or is_within(path, row["output_dir"])
                    or manifest_contains(path, row["input_dir_file_list"])
                    or manifest_contains(path, row["output_dir_file_list"])
                ):
                    project_id = row["project_id"]
                    break
    if project_id is None:
        raise HTTPException(status_code=403, detail="文件没有关联到可访问的项目")
    accessible_project(project_id, user_id)
    return project_id


def workspace_user(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    if user.get("must_change_password"):
        raise HTTPException(status_code=403, detail="首次登录需要先修改密码")
    return user


def admin_user(user: dict[str, Any] = Depends(workspace_user)) -> dict[str, Any]:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可以执行此操作")
    return user


USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,31}$")


def validate_new_password(password: str) -> None:
    if len(password) < 8 or len(password) > 128:
        raise HTTPException(status_code=422, detail="密码长度应为 8～128 个字符")
    if password.isspace():
        raise HTTPException(status_code=422, detail="密码不能全部为空白字符")


def safe_name(name: str) -> str:
    cleaned = Path(name).name.replace("\x00", "").strip()
    if not cleaned or cleaned in {".", ".."}:
        raise HTTPException(status_code=422, detail="文件名无效")
    return cleaned


def storage_path(value: str) -> Path:
    path = Path(value).resolve()
    allowed_roots = {STORAGE_ROOT, (APP_DIR.parent / "runtime" / "storage").resolve()}
    for root in allowed_roots:
        try:
            path.relative_to(root)
            break
        except ValueError:
            continue
    else:
        raise HTTPException(status_code=403, detail="文件不在平台存储目录中")
    return path


def target_root(project: dict[str, Any], user: dict[str, Any], galaxy_id: str) -> Path:
    return STORAGE_ROOT / user["username"] / project["project_name"] / galaxy_id


GALAXY_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def safe_zip_members(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    members: list[zipfile.ZipInfo] = []
    file_paths: set[Path] = set()
    for member in archive.infolist():
        path = Path(member.filename.replace("\\", "/"))
        if path.is_absolute() or ".." in path.parts:
            raise HTTPException(status_code=422, detail="ZIP 包包含不安全的文件路径")
        if not path.parts or path.parts[0] == "__MACOSX" or any(part.startswith(".") for part in path.parts):
            continue
        # Unix symlinks are not accepted; uploaded entries must be regular files/directories.
        if (member.external_attr >> 16) & 0o170000 == 0o120000:
            raise HTTPException(status_code=422, detail="ZIP 包中不能包含符号链接")
        if not member.is_dir():
            if path in file_paths:
                raise HTTPException(status_code=422, detail=f"ZIP 包中有重复文件路径：{path}")
            file_paths.add(path)
        members.append(member)
    return members


def zip_galaxy_layout(file_members: list[zipfile.ZipInfo]) -> tuple[int, list[str]]:
    """Discover GalaxyID folders from actual ``raw/*.fit(s)`` paths."""
    fits_paths: list[Path] = []
    matches: list[tuple[int, str]] = []
    for member in file_members:
        path = Path(member.filename.replace("\\", "/"))
        if path.suffix.lower() not in FITS_FILE_SUFFIXES:
            continue
        fits_paths.append(path)
        for raw_index, part in enumerate(path.parts[:-1]):
            if raw_index >= 1 and part.lower() == "raw":
                matches.append((raw_index - 1, path.parts[raw_index - 1]))
                break
    if not fits_paths:
        raise HTTPException(status_code=422, detail="ZIP 包中未找到 .fit 或 .fits 文件")
    if not matches:
        detected = ", ".join(str(path) for path in fits_paths[:3])
        raise HTTPException(
            status_code=422,
            detail=f"检测到 FITS 文件，但它们不在 GalaxyID/raw/ 目录下：{detected}",
        )
    offsets = {offset for offset, _ in matches}
    if len(offsets) != 1:
        raise HTTPException(status_code=422, detail="ZIP 中的 GalaxyID/raw/ 目录层级不一致")
    root_offset = offsets.pop()
    galaxy_ids = sorted({galaxy_id for _, galaxy_id in matches})
    return root_offset, galaxy_ids


def multiband_fits_name(name: str) -> bool:
    return bool(re.search(r"\.(fits?|fts)(\.gz)?$", name, re.IGNORECASE))


def multiband_zip_layout(file_members: list[zipfile.ZipInfo]) -> tuple[int, list[str]]:
    """Find the galaxy directory that holds each uploaded .lyric file."""
    paths = [Path(member.filename.replace("\\", "/")) for member in file_members]
    lyrics = [path for path in paths if path.suffix.lower() == ".lyric" and len(path.parts) >= 2]
    offsets = {len(path.parts) - 2 for path in lyrics}
    if len(offsets) != 1:
        raise HTTPException(status_code=422, detail="多波段 ZIP 中每个 GalaxyID 目录需要一份 .lyric，目录层级须一致")
    root_offset = offsets.pop()
    galaxy_ids = {path.parts[root_offset] for path in lyrics}
    for path in paths:
        if multiband_fits_name(path.name) and (
            len(path.parts) <= root_offset + 1 or path.parts[root_offset] not in galaxy_ids
        ):
            raise HTTPException(status_code=422, detail=f"{path} 所在的 GalaxyID 目录缺少 .lyric")
    return root_offset, sorted(galaxy_ids)


def read_galaxy_structure(galaxy_dir: Path, galaxy_id: str) -> str:
    """Read optional per-galaxy component constraints from an upload."""
    structure_path = galaxy_dir / GALAXY_STRUCTURE_FILENAME
    if not structure_path.exists():
        return ""
    if not structure_path.is_file():
        raise HTTPException(
            status_code=422,
            detail=f"{galaxy_id}/{GALAXY_STRUCTURE_FILENAME} 必须是普通文本文件",
        )
    if structure_path.stat().st_size > MAX_GALAXY_STRUCTURE_BYTES:
        raise HTTPException(
            status_code=422,
            detail=f"{galaxy_id}/{GALAXY_STRUCTURE_FILENAME} 不能超过 64 KB",
        )
    try:
        content = structure_path.read_text(encoding="utf-8-sig").strip()
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"{galaxy_id}/{GALAXY_STRUCTURE_FILENAME} 必须使用 UTF-8 编码",
        ) from exc
    if "\x00" in content:
        raise HTTPException(
            status_code=422,
            detail=f"{galaxy_id}/{GALAXY_STRUCTURE_FILENAME} 不是有效的纯文本文件",
        )
    if len(content) > MAX_TARGET_INSTRUCTION_CHARS:
        raise HTTPException(
            status_code=422,
            detail=f"{galaxy_id}/{GALAXY_STRUCTURE_FILENAME} 内容不能超过 {MAX_TARGET_INSTRUCTION_CHARS} 个字符",
        )
    return content


MULTIBAND_RESUME_FILENAME = "initial_parameters.gssummary"


def validate_multiband_source(galaxy_dir: Path, galaxy_id: str) -> None:
    """Validate the inputs that will be resolved by basename in the worker."""
    files = sorted(path for path in galaxy_dir.rglob("*") if path.is_file())
    lyrics = [path for path in files if path.suffix.lower() == ".lyric"]
    if len(lyrics) != 1:
        raise HTTPException(status_code=422, detail=f"{galaxy_id} 必须包含且仅包含一份 .lyric")
    try:
        lines = lyrics[0].read_text(encoding="utf-8-sig").splitlines()
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=422, detail=f"{galaxy_id} 的 .lyric 必须使用 UTF-8 编码") from exc
    counts: dict[str, int] = {}
    for path in files:
        counts[path.name] = counts.get(path.name, 0) + 1
    bands: dict[str, str] = {}
    inputs: dict[str, set[str]] = {}
    for line in lines:
        field = re.match(r"^\s*I([A-Za-z]+)([12346])\)\s*(.*)", line)
        if not field:
            continue
        slot, number, value = field.groups()
        if number == "2":
            band = value.split("#", 1)[0].strip().strip("\"'")
            if not re.fullmatch(r"[A-Za-z0-9_]+", band):
                raise HTTPException(status_code=422, detail=f"{galaxy_id} 的 I{slot}2 波段名称无效")
            bands[slot] = band
            continue
        entry = re.match(r"\[\s*([^,\]]*)\s*,\s*\d+\s*(?:,\s*[^\],]+)?\]", value)
        if not entry:
            raise HTTPException(status_code=422, detail=f"{galaxy_id} 的 I{slot}{number} 必须使用 [文件, HDU] 格式")
        raw_path = entry[1].strip().strip("\"'")
        if raw_path.casefold() in {"", "none", "null", "nil", "0"} and number in {"3", "6"}:
            continue
        name = raw_path.replace("\\", "/").rsplit("/", 1)[-1]
        if counts.get(name) != 1 or not multiband_fits_name(name):
            reason = "文件名重复" if counts.get(name, 0) > 1 else "缺少 FITS 文件"
            raise HTTPException(status_code=422, detail=f"{galaxy_id} 的 I{slot}{number} {reason}（{name}）")
        inputs.setdefault(slot, set()).add(number)
    if len({band for band in bands.values() if band}) < 2:
        raise HTTPException(status_code=422, detail=f"{galaxy_id} 的 .lyric 至少需要两个波段")
    if set(inputs) != set(bands) or any(not {"1", "4"} <= fields for fields in inputs.values()):
        raise HTTPException(status_code=422, detail=f"{galaxy_id} 的每个波段都需要图像和 PSF")


def normalize_fit_summary(value: Any) -> dict[str, Any]:
    """Normalize metric names emitted by old and new MCP callbacks."""
    summary = dict(value) if isinstance(value, dict) else {}
    nested = summary.get("fit_statistics") or summary.get("metrics") or {}
    if isinstance(nested, dict):
        summary = {**nested, **summary}
    aliases = {
        "reduced_chisq": ("reduced_chisq", "chi2_nu", "reduced_chi_square", "reduced_chi2"),
        "bic_eff": ("bic_eff", "effective_bic"),
        "bic": ("bic", "BIC"),
    }
    for canonical, keys in aliases.items():
        if summary.get(canonical) is not None:
            continue
        for key in keys:
            if summary.get(key) is not None:
                summary[canonical] = summary[key]
                break
    convergence = summary.get("convergence")
    if not summary.get("convergence_status") and isinstance(convergence, dict):
        summary["convergence_status"] = convergence.get("flag")
    summary.pop("fit_statistics", None)
    summary.pop("metrics", None)
    return summary


def node_payload(row: dict[str, Any]) -> dict[str, Any]:
    result = dict(row)
    for key in ("input_dir_file_list", "output_dir_file_list", "result_summary"):
        result[key] = parse_json(result.get(key), [] if key.endswith("list") else {})
    result["result_summary"] = normalize_fit_summary(result.get("result_summary"))
    result["is_final_selected"] = bool(result.get("is_final_selected"))
    result["is_deleted"] = bool(result.get("is_deleted"))
    return result


def artifact_id(scope_id: str, path_value: str) -> str:
    digest = hashlib.sha256(f"{scope_id}\0{Path(path_value).resolve()}".encode()).hexdigest()[:20].upper()
    return f"ART-{digest}"


def node_artifact_url(node: dict[str, Any], item: dict[str, Any], item_id: str | None = None) -> str:
    item_id = item_id or artifact_id(node["node_id"], str(item["path"]))
    return (
        f"/api/projects/{quote(str(node['project_id']))}/targets/{quote(str(node['galaxy_id']))}"
        f"/nodes/{quote(str(node['node_id']))}/artifacts/{item_id}"
    )


def public_node_payload(row: dict[str, Any]) -> dict[str, Any]:
    node = node_payload(row)
    for key in ("input_dir_file_list", "output_dir_file_list"):
        public_files = []
        for item in node.get(key, []):
            if not isinstance(item, dict) or not item.get("path"):
                continue
            item_id = artifact_id(node["node_id"], str(item["path"]))
            public_files.append(
                {
                    **{name: value for name, value in item.items() if name != "path"},
                    "artifact_id": item_id,
                    "url": node_artifact_url(node, item, item_id),
                }
            )
        node[key] = public_files
    node.pop("input_dir", None)
    node.pop("output_dir", None)
    node["preview_url"] = node_preview(node)
    if node.get("data_type") == "multi_band":
        node["result_images"] = multiband_images(node["output_dir_file_list"])
        kinds = {image["kind"] for image in node["result_images"]}
        if kinds and not node["result_summary"].get("galfits_stage"):
            if "total" in kinds:
                node["result_summary"]["galfits_stage"] = "Image-SED"
            elif "component" in kinds:
                node["result_summary"]["galfits_stage"] = "SED"
            elif kinds & {"comparison", "native"}:
                node["result_summary"]["galfits_stage"] = "Image"
    return node


def node_instruction_snapshot(conn: sqlite3.Connection, node: dict[str, Any]) -> dict[str, Any]:
    """Return the immutable fitting request that produced a result node.

    Instructions belong to a fit-task execution/target, not to the galaxy and
    not to the mutable review state. Joining through fit_task_target_id keeps
    old rounds auditable after later Refine executions add new requests.
    """

    row = conn.execute(
        """SELECT ft.fit_task_id,ft.task_name,ft.common_instruction,ft.fit_max_round,
                  ft.entry_source,ftt.target_instruction,ftt.effective_instruction,
                  ftt.instruction_mode,ftt.base_node_id
           FROM fit_task_targets ftt
           JOIN fit_tasks ft ON ft.fit_task_id=ftt.fit_task_id
           WHERE ftt.fit_task_target_id=?""",
        (node.get("fit_task_target_id"),),
    ).fetchone()
    if not row:
        return {}
    result = dict(row)
    result["round_limit_mode"] = "agent" if int(result.get("fit_max_round") or 0) == 0 else "strict"
    return result


def public_node_with_instruction(conn: sqlite3.Connection, row: dict[str, Any]) -> dict[str, Any]:
    node = public_node_payload(row)
    node["instruction_snapshot"] = node_instruction_snapshot(conn, node)
    return node


def _branch_label(index: int) -> str:
    """Return spreadsheet-style branch labels: A..Z, AA..AZ, ..."""
    value = index + 1
    result = ""
    while value:
        value, remainder = divmod(value - 1, 26)
        result = chr(65 + remainder) + result
    return result


def node_display_map(conn: sqlite3.Connection, project_id: str, galaxy_id: str) -> dict[str, dict[str, Any]]:
    """Build stable human labels without replacing authoritative node IDs.

    A fitting execution is a distinct fit_task_id for this target, ordered by
    the task creation ledger.  round_index remains the logical round supplied
    by the platform, and parallel nodes in one execution/round receive A/B/...
    suffixes.
    """
    rows = [dict(row) for row in conn.execute(
        """SELECT node_id,parent_node_id,fit_task_id,round_index,child_index,created_at
           FROM result_nodes
           WHERE project_id=? AND galaxy_id=? AND is_deleted=0
           ORDER BY created_at,node_id""",
        (project_id, galaxy_id),
    ).fetchall()]
    # Use immutable task membership as the execution ledger.  This keeps
    # display numbers stable when a failed provisional node is later reclaimed.
    task_first: dict[str, tuple[str, str]] = {
        str(row["fit_task_id"]): (str(row["created_at"] or ""), str(row["fit_task_id"]))
        for row in conn.execute(
            """SELECT ft.fit_task_id,ft.created_at
               FROM fit_task_targets ftt
               JOIN fit_tasks ft ON ft.fit_task_id=ftt.fit_task_id
               WHERE ft.project_id=? AND ftt.galaxy_id=?
               ORDER BY ft.created_at,ft.fit_task_id""",
            (project_id, galaxy_id),
        ).fetchall()
    }
    for row in rows:
        task_id = str(row.get("fit_task_id") or "")
        task_first.setdefault(task_id, (str(row.get("created_at") or ""), task_id))
    execution_by_task = {
        task_id: index + 1
        for index, (task_id, _value) in enumerate(sorted(task_first.items(), key=lambda item: item[1]))
    }
    groups: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for row in rows:
        key = (str(row.get("fit_task_id") or ""), int(row.get("round_index") or 0))
        groups.setdefault(key, []).append(row)
    result: dict[str, dict[str, Any]] = {}
    for key, group in groups.items():
        group.sort(key=lambda item: (
            int(item.get("child_index") or 0), str(item.get("created_at") or ""), str(item["node_id"])
        ))
        execution = execution_by_task[key[0]]
        round_index = key[1]
        for branch_index, row in enumerate(group):
            branch = _branch_label(branch_index) if len(group) > 1 else ""
            display_id = f"{execution}-{round_index}{branch}"
            label = f"第 {execution} 次拟合 · 第 {round_index} 轮"
            if branch:
                label += f" · 分支 {branch}"
            result[str(row["node_id"])] = {
                "display_id": display_id,
                "display_label": label,
                "fit_execution": execution,
                "round_branch": branch or None,
                "export_fit_dir": f"fit-{execution:02d}",
                "export_round_dir": f"round-{round_index:02d}{('-' + branch) if branch else ''}",
            }
    for node_id, metadata in result.items():
        row = next((item for item in rows if str(item["node_id"]) == node_id), None)
        parent_id = str(row.get("parent_node_id") or "") if row else ""
        metadata["parent_display_id"] = result.get(parent_id, {}).get("display_id")
    return result


def decorate_node_display_ids(
    conn: sqlite3.Connection,
    project_id: str,
    galaxy_id: str,
    nodes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    mapping = node_display_map(conn, project_id, galaxy_id)
    for node in nodes:
        node.update(mapping.get(str(node.get("node_id")), {}))
    return nodes


def multiband_images(files: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Classify public output URLs only. Preserve group IDs for repeated components."""
    images = []
    order = {"comparison": 0, "native": 1, "total": 2, "component": 3, "other": 4}
    for item in files:
        name = item.get("name", "")
        lower = name.lower()
        if not lower.endswith((".png", ".jpg", ".jpeg", ".webp", ".svg")):
            continue
        component = re.fullmatch(r"sed_([^_]+)_(.+?)_result_.*sed_?model.*[.]png", name, re.I)
        if lower in {"all_bands_comparison.png", "all_bands_comparisonimage_fit.png"}:
            kind, label = "comparison", "多波段综合对比图"
        elif component:
            group, part = component.groups()
            kind, label = "component", f"{part} · {group}"
        elif re.search(r"sed_?model.*[.]png$", lower):
            kind, label = "total", "整体 SED 图"
        elif lower.endswith("image_fit.png") or "imagefit" in lower:
            kind, label = "native", "GalfitS 原生拟合图"
        else:
            kind, label = "other", name
        images.append({"kind": kind, "label": label, "name": name, "url": item["url"]})
    return sorted(images, key=lambda image: (order[image["kind"]], image["name"].lower()))


def node_preview(node: dict[str, Any]) -> str | None:
    files = node.get("output_dir_file_list", [])
    if node.get("data_type") == "multi_band":
        preview = next((item for item in files if item.get("name") in {
            "all_bands_comparison.png", "all_bands_comparisonimage_fit.png",
        }), None)
        if preview:
            return preview.get("url") or (node_artifact_url(node, preview) if preview.get("path") else None)
    for item in files:
        if item.get("type") == "fit_image" or str(item.get("name", "")).lower().endswith((".png", ".jpg", ".jpeg", ".svg")):
            return item.get("url") or (node_artifact_url(node, item) if item.get("path") else None)
    return None


def target_payload(row: Any, access_role: str | None = None) -> dict[str, Any]:
    result = dict(row)
    if access_role is not None:
        result["access_role"] = access_role
    thumbnail_path = result.get("thumbnail_path")
    source_version_id = result.get("current_source_version_id")
    result["thumbnail_url"] = None
    if source_version_id:
        source_url = (
            f"/api/projects/{quote(str(result['project_id']), safe='')}"
            f"/targets/{quote(str(result['galaxy_id']), safe='')}"
            f"/sources/{quote(str(source_version_id), safe='')}"
        )
        if result.get("data_type") == "multi_band":
            result["thumbnail_url"] = f"{source_url}/galfits-preview"
        elif thumbnail_path and Path(thumbnail_path).is_file():
            result["thumbnail_url"] = f"{source_url}/artifacts/{artifact_id(str(source_version_id), str(thumbnail_path))}"
    result.pop("thumbnail_path", None)
    return result


def artifact_record(path_value: str) -> dict[str, str]:
    path = Path(path_value)
    name = path.name
    lowered = name.lower()
    suffix = path.suffix.lower()
    if lowered == "round_status.json":
        artifact_type = "round_status"
    elif lowered in {"fit.log", "console.log"}:
        artifact_type = "fit_log"
    elif "working_note" in lowered:
        artifact_type = "working_note"
    elif "analysis" in lowered and suffix in {".md", ".txt", ".json"}:
        artifact_type = "agent_analysis"
    elif lowered == MULTIBAND_RESUME_FILENAME:
        artifact_type = "config"
    elif suffix == ".gssummary" or ("summary" in lowered and suffix in {".md", ".txt", ".json"}):
        artifact_type = "summary"
    elif lowered == GALAXY_STRUCTURE_FILENAME:
        artifact_type = "fit_instruction"
    elif suffix in {".feedme", ".lyric"}:
        artifact_type = "config"
    elif suffix in {".con", ".cons", ".constrain", ".prior"}:
        artifact_type = "constraint"
    elif suffix in {".png", ".jpg", ".jpeg", ".svg", ".webp"}:
        artifact_type = "fit_image"
    else:
        artifact_type = "artifact"
    return {"name": name, "type": artifact_type, "path": str(path)}


def merge_artifacts(existing_json: str | None, additions: list[dict[str, str]]) -> list[dict[str, Any]]:
    merged = parse_json(existing_json, [])
    by_path = {str(item.get("path")): item for item in merged if item.get("path")}
    for item in additions:
        by_path[item["path"]] = item
    return list(by_path.values())


def sync_node_manifest(conn, node_id: str) -> None:
    row = conn.execute("SELECT * FROM result_nodes WHERE node_id=?", (node_id,)).fetchone()
    if not row:
        return
    payload = node_payload(dict(row))
    node_dir = Path(payload["input_dir"]).parent
    node_dir.mkdir(parents=True, exist_ok=True)
    (node_dir / "node.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )


def compact_successful_node_feedmes(conn, node_id: str) -> Path | None:
    """Keep only the feedme that produced this successful result node.

    MCP workspaces may contain every internal ``_iterN.feedme`` attempt. Those
    files remain useful while the workflow is running, but a platform result
    node is a per-round archive and should expose only the configuration that
    actually produced that round. Compact only after success so failed jobs
    retain all of their diagnostic material.
    """
    row = conn.execute(
        "SELECT input_dir,round_index,fitting_status FROM result_nodes WHERE node_id=?",
        (node_id,),
    ).fetchone()
    if not row or row["fitting_status"] != "Success":
        return None
    input_dir = Path(str(row["input_dir"] or ""))
    if not input_dir.is_dir():
        return None
    feedmes = [path for path in input_dir.iterdir() if path.is_file() and path.suffix.lower() == ".feedme"]
    if not feedmes:
        return None

    round_index = int(row["round_index"] or 0)

    def iteration_number(path: Path) -> int | None:
        match = re.search(r"(?:^|_)iter(\d+)\.feedme$", path.name, re.I)
        return int(match.group(1)) if match else None

    exact = [path for path in feedmes if iteration_number(path) == round_index]
    if exact:
        selected = max(exact, key=lambda path: path.stat().st_mtime_ns)
    else:
        numbered = [path for path in feedmes if iteration_number(path) is not None]
        selected = (
            max(numbered, key=lambda path: (iteration_number(path) or -1, path.stat().st_mtime_ns))
            if numbered
            else max(feedmes, key=lambda path: path.stat().st_mtime_ns)
        )

    for path in feedmes:
        if path != selected:
            path.unlink(missing_ok=True)

    # GALFIT's G) line identifies the constraint file used by this feedme.
    # Keep that file only; iter1.cons, iter2.cons, ... from earlier internal
    # attempts do not belong to the final per-round archive.
    constraint_match = None
    try:
        for line in selected.read_text(encoding="utf-8", errors="replace").splitlines():
            match = re.match(r"^\s*G\)\s+([^\s#]+)", line, re.I)
            if match:
                value = match.group(1).strip()
                if value.lower() not in {"none", "null", "-"}:
                    constraint_match = Path(value).name
                break
    except OSError:
        constraint_match = None
    constraint_suffixes = {".con", ".cons", ".constrain"}
    constraints = [
        path for path in input_dir.iterdir()
        if path.is_file() and path.suffix.lower() in constraint_suffixes
    ]
    if constraint_match and any(path.name == constraint_match for path in constraints):
        for path in constraints:
            if path.name != constraint_match:
                path.unlink(missing_ok=True)

    # Rebuild the input index from disk so removed intermediate configurations
    # disappear from node.json, the history viewer and conversation context.
    input_files = [
        artifact_record(str(path))
        for path in sorted(input_dir.iterdir())
        if path.is_file()
    ]
    conn.execute(
        "UPDATE result_nodes SET input_dir_file_list=?,updated_at=? WHERE node_id=?",
        (json_value(input_files), now(), node_id),
    )
    sync_node_manifest(conn, node_id)
    return selected


def recover_node_output_metadata(conn, node_id: str, stamp: str | None = None) -> None:
    """Rebuild a node's artifact index when a round callback was missed.

    The communication service copies files before sending callbacks.  A final
    workflow callback can therefore safely recover the file list from the
    node output directory after a temporary platform outage.
    """
    row = conn.execute("SELECT * FROM result_nodes WHERE node_id=?", (node_id,)).fetchone()
    if not row:
        return
    node = dict(row)
    output_dir = Path(node.get("output_dir") or "")
    disk_records: list[dict[str, str]] = []
    if output_dir.is_dir():
        disk_records = [
            artifact_record(str(path))
            for path in sorted(output_dir.rglob("*"))
            if path.is_file()
        ]
    output_files = merge_artifacts(node.get("output_dir_file_list"), disk_records)
    summary = parse_json(node.get("result_summary"), {})
    round_status = next(
        (Path(item["path"]) for item in output_files if item.get("type") == "round_status"),
        None,
    )
    if round_status and round_status.is_file():
        try:
            status_payload = json.loads(round_status.read_text(encoding="utf-8"))
            fit_statistics = status_payload.get("fit_statistics") or status_payload.get("metrics") or {}
            if isinstance(fit_statistics, dict):
                summary = normalize_fit_summary({**fit_statistics, **summary})
        except (OSError, ValueError, TypeError):
            pass
    if (output_files == parse_json(node.get("output_dir_file_list"), [])
            and summary == parse_json(node.get("result_summary"), {})):
        return
    conn.execute(
        """UPDATE result_nodes
           SET output_dir_file_list=?,result_summary=?,updated_at=?
           WHERE node_id=?""",
        (json_value(output_files), json_value(summary), stamp or now(), node_id),
    )
    sync_node_manifest(conn, node_id)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, session_token: str | None = Cookie(default=None)) -> HTMLResponse:
    if session_token:
        try:
            user = current_user(session_token)
            return RedirectResponse("/change-password" if user.get("must_change_password") else "/", status_code=302)
        except HTTPException:
            pass
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={},
    )


@app.get("/change-password", response_class=HTMLResponse)
def change_password_page(request: Request, session_token: str | None = Cookie(default=None)) -> HTMLResponse:
    try:
        user = current_user(session_token)
    except HTTPException:
        return RedirectResponse("/login", status_code=302)
    return templates.TemplateResponse(
        request=request,
        name="change_password.html",
        context={"forced": bool(user.get("must_change_password"))},
    )


@app.get("/", response_class=HTMLResponse)
def home(request: Request, session_token: str | None = Cookie(default=None)) -> HTMLResponse:
    try:
        user = current_user(session_token)
    except HTTPException:
        return RedirectResponse("/login", status_code=302)
    if user.get("must_change_password"):
        return RedirectResponse("/change-password", status_code=302)
    return templates.TemplateResponse(
        request=request,
        name="app.html",
        context={"single_band_only": SINGLE_BAND_ONLY, "viewer": me(user)},
        headers={"Cache-Control": "private, no-store"},
    )


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=128)


class RegisterIn(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=8, max_length=128)


class ForgotPasswordIn(BaseModel):
    username: str = Field(min_length=1, max_length=32)


class ModelSettingIn(BaseModel):
    # Keep older clients compatible: when this field is absent the endpoint
    # falls back to the default format declared for the selected purpose.
    api_format: str = Field(default="", max_length=30)
    base_url: str = Field(min_length=1, max_length=1000)
    api_key: str = Field(default="", max_length=20000)
    model_name: str = Field(min_length=1, max_length=300)


def normalize_model_base_url(value: str, api_format: str) -> str:
    value = value.strip().rstrip("/")
    if not value.startswith(("http://", "https://")):
        raise HTTPException(status_code=422, detail="模型 URL 必须以 http:// 或 https:// 开头")
    suffix = "/v1/messages" if api_format == "anthropic" else "/chat/completions" if api_format == "openai" else ""
    if suffix and value.endswith(suffix):
        value = value[: -len(suffix)].rstrip("/")
    if api_format == "openai" and value == "https://api.openai.com":
        value += "/v1"
    if api_format == "gemini":
        # Store the Gemini API root consistently. Both the native REST test
        # adapter and the MCP OpenAI-compatibility adapter derive their own
        # paths from this value.
        for gemini_suffix in ("/v1beta/openai", "/v1beta"):
            if value.endswith(gemini_suffix):
                value = value[: -len(gemini_suffix)].rstrip("/")
                break
    return value


def model_profile_for_user(user_id: str, purpose: str, *, allow_missing: bool = True) -> dict[str, str] | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM user_model_settings WHERE user_id=? AND purpose=?",
            (user_id, purpose),
        ).fetchone()
    if not row:
        if allow_missing:
            return None
        raise HTTPException(status_code=422, detail=f"请先配置{PURPOSE_META[purpose]['label']}")
    item = dict(row)
    # A saved per-user profile is the user's persistent default.  Connection
    # testing is diagnostic only: requiring a successful test here caused a
    # previously saved profile to silently fall back to the platform model on
    # later Fit Tasks (for example after editing and saving it again).
    api_key = decrypt_secret(item["api_key_encrypted"], RUNTIME_ROOT)
    api_format = item.get("api_format") or PURPOSE_META[purpose]["default_format"]
    return {
        "purpose": purpose,
        "api_format": api_format,
        "base_url": item["base_url"],
        "api_key": api_key,
        "model_name": item["model_name"],
        "fingerprint": profile_fingerprint(
            {"api_format": api_format, "base_url": item["base_url"], "api_key": api_key, "model_name": item["model_name"]}
        ),
    }


def test_model_profile(purpose: str, profile: dict[str, str]) -> dict[str, Any]:
    api_format = profile.get("api_format") or PURPOSE_META[purpose]["default_format"]
    base_url = normalize_model_base_url(profile["base_url"], api_format)
    check_tool = purpose == "fit_agent" and api_format == "anthropic"
    if api_format == "anthropic":
        endpoint = f"{base_url}/v1/messages"
        headers = {
            "content-type": "application/json",
            "x-api-key": profile["api_key"],
            "authorization": f"Bearer {profile['api_key']}",
            "anthropic-version": "2023-06-01",
        }
        body = {
            "model": profile["model_name"],
            "max_tokens": 8,
            "messages": [{"role": "user", "content": "Reply OK"}],
        }
        if check_tool:
            body["max_tokens"] = 256
            body["messages"] = [{"role": "user", "content": "Call check_connection with no arguments."}]
            body["tools"] = [{
                "name": "check_connection",
                "description": "Check whether the model can issue a tool call.",
                "input_schema": {"type": "object", "properties": {}},
            }]
    elif api_format == "openai":
        endpoint = f"{base_url}/chat/completions"
        headers = {"content-type": "application/json", "authorization": f"Bearer {profile['api_key']}"}
        token_field = "max_completion_tokens" if purpose == "fit_agent" and (
            base_url.startswith("https://api.openai.com/") or profile["model_name"].lower().startswith(("gpt-5", "o1", "o3", "o4"))
        ) else "max_tokens"
        body = {
            "model": profile["model_name"],
            token_field: 64 if token_field == "max_completion_tokens" else 8,
            "messages": [{"role": "user", "content": "Reply OK"}],
        }
    elif api_format == "gemini":
        endpoint = f"{base_url}/v1beta/models/{quote(profile['model_name'], safe='')}:generateContent?key={quote(profile['api_key'], safe='')}"
        headers = {"content-type": "application/json", "x-goog-api-key": profile["api_key"]}
        body = {
            "contents": [{"role": "user", "parts": [{"text": "Reply OK"}]}],
            "generationConfig": {"maxOutputTokens": 8},
        }
    else:
        try:
            access_token, credential = service_account_access_token(profile["api_key"])
            endpoint = f"{vertex_openai_base_url(base_url, credential['project_id'])}/chat/completions"
        except (ValueError, RuntimeError, HTTPError, URLError, TimeoutError, OSError) as exc:
            raise HTTPException(status_code=502, detail=f"Service Account 认证失败：{exc}") from exc
        headers = {"content-type": "application/json", "authorization": f"Bearer {access_token}"}
        body = {
            "model": vertex_model_name(profile["model_name"]),
            "max_tokens": 8,
            "messages": [{"role": "user", "content": "Reply OK"}],
        }
    started = time.monotonic()
    request = UrlRequest(endpoint, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with urlopen(request, timeout=45) as response:
            raw = response.read(64 * 1024).decode("utf-8", errors="replace")
            if response.status < 200 or response.status >= 300:
                raise RuntimeError(f"HTTP {response.status}: {raw[-1000:]}")
    except HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"模型测试失败：HTTP {exc.code}: {exc.read().decode(errors='replace')[-1200:]}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise HTTPException(status_code=502, detail=f"模型测试失败：{exc}") from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=502, detail="模型接口已连接，但返回内容不是有效 JSON") from exc
    if payload.get("error"):
        raise HTTPException(status_code=502, detail=f"模型测试失败：{payload['error']}")
    if check_tool and not any(
        isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "check_connection"
        for block in payload.get("content") or []
    ):
        raise HTTPException(status_code=502, detail="模型接口已连接，但未返回拟合 Agent 所需的工具调用")
    if api_format == "gemini" and not payload.get("candidates"):
        raise HTTPException(status_code=502, detail="Gemini 接口已连接，但没有返回 candidates")
    if api_format in {"openai", "vertex"} and not payload.get("choices"):
        raise HTTPException(status_code=502, detail="模型接口已连接，但没有返回 choices")
    return {
        "status": "success",
        "latency_ms": round((time.monotonic() - started) * 1000),
        "model": profile["model_name"],
        "tool_call_verified": check_tool,
    }


def authenticated_response(user: dict[str, Any], token: str):
    from fastapi.responses import JSONResponse

    result = JSONResponse({
        "status": "success",
        "display_name": user["display_name"],
        "must_change_password": bool(user["must_change_password"]),
    })
    result.set_cookie(
        "session_token", token, httponly=True, samesite="lax", secure=SESSION_COOKIE_SECURE,
        max_age=SESSION_HOURS * 3600, path="/",
    )
    return result


@app.post("/api/login")
def login(body: LoginIn, request: Request):
    username = body.username.strip()
    client_ip = request.client.host if request.client else "unknown"
    with connect() as conn:
        attempt = conn.execute(
            "SELECT * FROM login_attempts WHERE username=? AND client_ip=?",
            (username, client_ip),
        ).fetchone()
        if attempt and attempt["locked_until"] and attempt["locked_until"] > now():
            raise HTTPException(status_code=429, detail=f"登录失败次数过多，请 {LOGIN_LOCK_MINUTES} 分钟后重试")
        if attempt and attempt["locked_until"]:
            conn.execute("DELETE FROM login_attempts WHERE username=? AND client_ip=?", (username, client_ip))
            attempt = None
        row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if not row or not verify_password(body.password, row["password_hash"]):
            failed_count = int(attempt["failed_count"] if attempt else 0) + 1
            locked_until = None
            if failed_count >= LOGIN_MAX_ATTEMPTS:
                locked_until = (datetime.now(timezone.utc) + timedelta(minutes=LOGIN_LOCK_MINUTES)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            conn.execute(
                """INSERT INTO login_attempts(username,client_ip,failed_count,last_failed_at,locked_until)
                   VALUES(?,?,?,?,?) ON CONFLICT(username,client_ip) DO UPDATE SET
                   failed_count=excluded.failed_count,last_failed_at=excluded.last_failed_at,locked_until=excluded.locked_until""",
                (username, client_ip, failed_count, now(), locked_until),
            )
            # Persist the failed attempt before returning an HTTP error; the
            # connection context otherwise rolls back when an exception exits it.
            conn.commit()
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        if not row["is_active"]:
            raise HTTPException(status_code=403, detail="账号已停用，请联系管理员")
        conn.execute("DELETE FROM login_attempts WHERE username=? AND client_ip=?", (username, client_ip))
        conn.execute(
            """UPDATE password_reset_requests
               SET status='Cancelled',resolved_at=?,resolved_by=?
               WHERE user_id=? AND status='Pending'""",
            (now(), row["user_id"], row["user_id"]),
        )
        conn.execute("DELETE FROM sessions WHERE expires_at<=?", (now(),))
        token = secrets.token_urlsafe(32)
        expires = datetime.now(timezone.utc) + timedelta(hours=SESSION_HOURS)
        conn.execute(
            "INSERT INTO sessions VALUES (?, ?, ?, ?)",
            (token, row["user_id"], now(), expires.replace(microsecond=0).isoformat().replace("+00:00", "Z")),
        )
        conn.execute("UPDATE users SET last_login_at=?,updated_at=? WHERE user_id=?", (now(), now(), row["user_id"]))
    return authenticated_response(dict(row), token)


@app.post("/api/register")
def register(body: RegisterIn):
    username = body.username.strip()
    if not USERNAME_PATTERN.fullmatch(username):
        raise HTTPException(
            status_code=422,
            detail="用户名需为 3～32 位，必须以字母或数字开头，仅可包含字母、数字、下划线、点和连字符",
        )
    validate_new_password(body.password)
    user_id = uid("USR")
    stamp = now()
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(hours=SESSION_HOURS)
    with connect() as conn:
        # Serialize the case-insensitive existence check and insert so two
        # simultaneous registrations cannot claim the same visible username.
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM users WHERE username=? COLLATE NOCASE", (username,)).fetchone():
            raise HTTPException(status_code=409, detail="该用户名已被注册")
        try:
            conn.execute(
                """INSERT INTO users(
                       user_id,username,display_name,password_hash,created_at,role,is_active,
                       must_change_password,updated_at,last_login_at
                   ) VALUES(?,?,?,?,?,'user',1,0,?,?)""",
                (user_id, username, username, hash_password(body.password), stamp, stamp, stamp),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="该用户名已被注册") from exc
        conn.execute("DELETE FROM sessions WHERE expires_at<=?", (stamp,))
        conn.execute(
            "INSERT INTO sessions VALUES (?, ?, ?, ?)",
            (token, user_id, stamp, expires.replace(microsecond=0).isoformat().replace("+00:00", "Z")),
        )
    return authenticated_response(
        {"display_name": username, "must_change_password": 0}, token
    )


@app.post("/api/forgot-password")
def forgot_password(body: ForgotPasswordIn, request: Request) -> dict[str, Any]:
    """Record a reset request without revealing whether the account exists."""
    username = body.username.strip()
    client_ip = request.client.host if request.client else "unknown"
    stamp = now()
    with connect() as conn:
        user = conn.execute(
            "SELECT user_id FROM users WHERE username=? COLLATE NOCASE AND is_active=1",
            (username,),
        ).fetchone()
        if user:
            pending = conn.execute(
                "SELECT request_id FROM password_reset_requests WHERE user_id=? AND status='Pending'",
                (user["user_id"],),
            ).fetchone()
            if pending:
                conn.execute(
                    "UPDATE password_reset_requests SET requested_at=?,requested_ip=? WHERE request_id=?",
                    (stamp, client_ip, pending["request_id"]),
                )
            else:
                conn.execute(
                    """INSERT INTO password_reset_requests(
                           request_id,user_id,status,requested_at,requested_ip,resolved_at,resolved_by
                       ) VALUES(?,?,'Pending',?,?,NULL,NULL)""",
                    (uid("PWRESET"), user["user_id"], stamp, client_ip),
                )
    return {
        "status": "success",
        "message": "如果该账号存在，管理员将在账号管理中看到重置申请。请联系管理员获取临时密码。",
    }


@app.post("/api/logout")
def logout(session_token: str | None = Cookie(default=None)):
    if session_token:
        with connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token=?", (session_token,))
    result = RedirectResponse("/login", status_code=303)
    result.delete_cookie("session_token")
    return result


@app.get("/api/me")
def me(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    return {
        "user_id": user["user_id"], "username": user["username"], "display_name": user["display_name"],
        "role": user["role"], "must_change_password": bool(user["must_change_password"]),
    }


class ChangePasswordIn(BaseModel):
    current_password: str | None = Field(default=None, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)


@app.post("/api/change-password")
def change_password(
    body: ChangePasswordIn,
    session_token: str | None = Cookie(default=None),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    validate_new_password(body.new_password)
    if body.new_password != body.confirm_password:
        raise HTTPException(status_code=422, detail="两次输入的新密码不一致")
    if not user["must_change_password"] and not verify_password(body.current_password or "", user["password_hash"]):
        raise HTTPException(status_code=422, detail="当前密码不正确")
    if verify_password(body.new_password, user["password_hash"]):
        raise HTTPException(status_code=422, detail="新密码不能与当前密码相同")
    with connect() as conn:
        conn.execute(
            "UPDATE users SET password_hash=?,must_change_password=0,updated_at=? WHERE user_id=?",
            (hash_password(body.new_password), now(), user["user_id"]),
        )
        conn.execute("DELETE FROM sessions WHERE user_id=? AND token<>?", (user["user_id"], session_token or ""))
        conn.execute(
            """UPDATE password_reset_requests
               SET status='Resolved',resolved_at=?,resolved_by=?
               WHERE user_id=? AND status='Pending'""",
            (now(), user["user_id"], user["user_id"]),
        )
    return {"status": "success"}


@app.get("/api/model-settings")
def get_model_settings(user: dict[str, Any] = Depends(workspace_user)) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = {
            row["purpose"]: dict(row)
            for row in conn.execute(
                "SELECT * FROM user_model_settings WHERE user_id=?",
                (user["user_id"],),
            ).fetchall()
        }
    return [public_setting(rows.get(purpose), purpose) for purpose in PURPOSES]


@app.put("/api/model-settings/{purpose}")
def save_model_setting(
    purpose: str,
    body: ModelSettingIn,
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, Any]:
    if purpose not in PURPOSES:
        raise HTTPException(status_code=404, detail="未知的模型用途")
    api_format = body.api_format.strip().lower() or PURPOSE_META[purpose]["default_format"]
    if api_format not in PURPOSE_META[purpose]["supported_formats"]:
        supported = "、".join(PURPOSE_META[purpose]["supported_formats"])
        raise HTTPException(status_code=422, detail=f"该用途只支持以下 API 格式：{supported}")
    base_url = normalize_model_base_url(body.base_url, api_format)
    model_name = body.model_name.strip()
    with connect() as conn:
        existing = conn.execute(
            "SELECT * FROM user_model_settings WHERE user_id=? AND purpose=?",
            (user["user_id"], purpose),
        ).fetchone()
        encrypted = encrypt_secret(body.api_key.strip(), RUNTIME_ROOT) if body.api_key.strip() else (
            existing["api_key_encrypted"] if existing else ""
        )
        if not encrypted:
            raise HTTPException(status_code=422, detail="请填写 API Key")
        stamp = now()
        conn.execute(
            """INSERT INTO user_model_settings(
                   user_id,purpose,api_format,base_url,api_key_encrypted,model_name,created_at,updated_at,
                   tested_at,test_status,test_message
               ) VALUES(?,?,?,?,?,?,?,?,NULL,NULL,NULL)
               ON CONFLICT(user_id,purpose) DO UPDATE SET
                   api_format=excluded.api_format,base_url=excluded.base_url,api_key_encrypted=excluded.api_key_encrypted,
                   model_name=excluded.model_name,updated_at=excluded.updated_at,
                   tested_at=NULL,test_status=NULL,test_message=NULL""",
            (user["user_id"], purpose, api_format, base_url, encrypted, model_name, stamp, stamp),
        )
        saved = dict(conn.execute(
            "SELECT * FROM user_model_settings WHERE user_id=? AND purpose=?",
            (user["user_id"], purpose),
        ).fetchone())
    return public_setting(saved, purpose)


@app.delete("/api/model-settings/{purpose}")
def delete_model_setting(
    purpose: str,
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, Any]:
    """Remove one personal model profile and fall back to platform defaults."""
    if purpose not in PURPOSES:
        raise HTTPException(status_code=404, detail="未知的模型用途")
    with connect() as conn:
        conn.execute(
            "DELETE FROM user_model_settings WHERE user_id=? AND purpose=?",
            (user["user_id"], purpose),
        )
    return public_setting(None, purpose)


@app.post("/api/model-settings/{purpose}/test")
def test_model_setting(purpose: str, user: dict[str, Any] = Depends(workspace_user)) -> dict[str, Any]:
    if purpose not in PURPOSES:
        raise HTTPException(status_code=404, detail="未知的模型用途")
    profile = model_profile_for_user(user["user_id"], purpose, allow_missing=False)
    try:
        result = test_model_profile(purpose, profile or {})
    except HTTPException as exc:
        with connect() as conn:
            conn.execute(
                "UPDATE user_model_settings SET tested_at=?,test_status='failed',test_message=? WHERE user_id=? AND purpose=?",
                (now(), str(exc.detail)[:1500], user["user_id"], purpose),
            )
        raise
    with connect() as conn:
        test_label = "工具调用测试成功" if result.get("tool_call_verified") else "连接成功"
        conn.execute(
            "UPDATE user_model_settings SET tested_at=?,test_status='success',test_message=? WHERE user_id=? AND purpose=?",
            (now(), f"{test_label}，耗时 {result['latency_ms']} ms", user["user_id"], purpose),
        )
    return result


class CreateUserIn(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    display_name: str = Field(min_length=1, max_length=64)
    temporary_password: str = Field(min_length=8, max_length=128)


class UserStatusIn(BaseModel):
    is_active: bool


class ResetPasswordIn(BaseModel):
    temporary_password: str = Field(min_length=8, max_length=128)


@app.get("/api/admin/users")
def list_users(_: dict[str, Any] = Depends(admin_user)) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT user_id,username,display_name,role,is_active,must_change_password,
                      created_at,updated_at,last_login_at
               FROM users ORDER BY created_at,user_id"""
        ).fetchall()
        pending = {
            row["user_id"]: row["requested_at"]
            for row in conn.execute(
                """SELECT user_id,MAX(requested_at) AS requested_at
                   FROM password_reset_requests WHERE status='Pending' GROUP BY user_id"""
            ).fetchall()
        }
    return [
        {
            **dict(row),
            "is_active": bool(row["is_active"]),
            "must_change_password": bool(row["must_change_password"]),
            "password_reset_requested_at": pending.get(row["user_id"]),
        }
        for row in rows
    ]


@app.post("/api/admin/users")
def create_user(body: CreateUserIn, _: dict[str, Any] = Depends(admin_user)) -> dict[str, Any]:
    username = body.username.strip()
    display_name = body.display_name.strip()
    if not USERNAME_PATTERN.fullmatch(username):
        raise HTTPException(status_code=422, detail="用户名需为 3～32 位字母、数字、点、下划线或连字符")
    if not display_name:
        raise HTTPException(status_code=422, detail="显示名称不能为空")
    validate_new_password(body.temporary_password)
    stamp = now()
    user_id = uid("USR")
    try:
        with connect() as conn:
            conn.execute(
                """INSERT INTO users(user_id,username,display_name,password_hash,created_at,role,is_active,
                                      must_change_password,updated_at,last_login_at)
                   VALUES(?,?,?,?,?,'user',1,1,?,NULL)""",
                (user_id, username, display_name, hash_password(body.temporary_password), stamp, stamp),
            )
    except Exception as exc:
        if "UNIQUE constraint failed" in str(exc):
            raise HTTPException(status_code=409, detail="用户名已存在") from exc
        raise
    return {"status": "success", "user_id": user_id, "username": username}


@app.patch("/api/admin/users/{user_id}")
def update_user_status(user_id: str, body: UserStatusIn, admin: dict[str, Any] = Depends(admin_user)) -> dict[str, Any]:
    if user_id == admin["user_id"] and not body.is_active:
        raise HTTPException(status_code=422, detail="不能停用当前登录的管理员账号")
    with connect() as conn:
        row = conn.execute("SELECT user_id FROM users WHERE user_id=?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="用户不存在")
        conn.execute("UPDATE users SET is_active=?,updated_at=? WHERE user_id=?", (int(body.is_active), now(), user_id))
        if not body.is_active:
            conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    return {"status": "success", "is_active": body.is_active}


@app.post("/api/admin/users/{user_id}/reset-password")
def reset_user_password(user_id: str, body: ResetPasswordIn, admin: dict[str, Any] = Depends(admin_user)) -> dict[str, Any]:
    if user_id == admin["user_id"]:
        raise HTTPException(status_code=422, detail="请通过“修改密码”修改当前管理员密码")
    validate_new_password(body.temporary_password)
    with connect() as conn:
        row = conn.execute("SELECT user_id FROM users WHERE user_id=?", (user_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="用户不存在")
        conn.execute(
            "UPDATE users SET password_hash=?,must_change_password=1,updated_at=? WHERE user_id=?",
            (hash_password(body.temporary_password), now(), user_id),
        )
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        conn.execute(
            """UPDATE password_reset_requests
               SET status='Resolved',resolved_at=?,resolved_by=?
               WHERE user_id=? AND status='Pending'""",
            (now(), admin["user_id"], user_id),
        )
    return {"status": "success"}


@app.get("/api/projects")
def projects(
    scope: str = "owned",
    user: dict[str, Any] = Depends(workspace_user),
) -> list[dict[str, Any]]:
    if scope not in {"owned", "shared"}:
        raise HTTPException(status_code=422, detail="scope 必须是 owned 或 shared")
    with connect() as conn:
        if scope == "owned":
            rows = conn.execute(
                """SELECT p.*, 'owner' AS access_role, u.username AS owner_username,
                          COUNT(DISTINCT t.galaxy_id) AS target_count,
                          COUNT(DISTINCT pm.user_id) AS member_count
                   FROM projects p
                   JOIN users u ON u.user_id=p.owner_id
                   LEFT JOIN galaxy_targets t ON t.project_id=p.project_id AND t.is_deleted=0
                   LEFT JOIN project_members pm ON pm.project_id=p.project_id
                   WHERE p.owner_id=? GROUP BY p.project_id
                   ORDER BY p.updated_at DESC""",
                (user["user_id"],),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT p.*, pm.role AS access_role, u.username AS owner_username,
                          COUNT(DISTINCT t.galaxy_id) AS target_count,
                          0 AS member_count
                   FROM project_members pm
                   JOIN projects p ON p.project_id=pm.project_id
                   JOIN users u ON u.user_id=p.owner_id
                   LEFT JOIN galaxy_targets t ON t.project_id=p.project_id AND t.is_deleted=0
                   WHERE pm.user_id=? AND p.owner_id!=?
                   GROUP BY p.project_id ORDER BY p.updated_at DESC""",
                (user["user_id"], user["user_id"]),
            ).fetchall()
    return [dict(row) for row in rows]


class ProjectMemberIn(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    role: str = "viewer"


class TargetInstructionIn(BaseModel):
    instruction: str | None = Field(default=None, max_length=MAX_TARGET_INSTRUCTION_CHARS)
    expert_components: str | None = Field(default=None, max_length=MAX_TARGET_INSTRUCTION_CHARS)


class ExportTargetsIn(BaseModel):
    project_id: str
    galaxy_ids: list[str] = Field(min_length=1, max_length=500)


@app.get("/api/projects/{project_id}/members")
def project_members(project_id: str, user: dict[str, Any] = Depends(workspace_user)) -> list[dict[str, Any]]:
    owned_project(project_id, user["user_id"])
    with connect() as conn:
        rows = conn.execute(
            """SELECT pm.user_id,pm.role,pm.created_at,u.username,u.display_name,u.is_active
               FROM project_members pm JOIN users u ON u.user_id=pm.user_id
               WHERE pm.project_id=? ORDER BY u.username COLLATE NOCASE""",
            (project_id,),
        ).fetchall()
    return [dict(row) for row in rows]


@app.post("/api/projects/{project_id}/members")
def add_project_member(
    project_id: str,
    body: ProjectMemberIn,
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, Any]:
    project = owned_project(project_id, user["user_id"])
    if body.role != "viewer":
        raise HTTPException(status_code=422, detail="当前版本只支持 viewer 成员")
    username = body.username.strip()
    with connect() as conn:
        member = conn.execute(
            "SELECT user_id,username,display_name,is_active FROM users WHERE username=? COLLATE NOCASE",
            (username,),
        ).fetchone()
        if not member or not member["is_active"]:
            raise HTTPException(status_code=404, detail="用户不存在或账号未启用")
        if member["user_id"] == project["owner_id"]:
            raise HTTPException(status_code=409, detail="项目所有者不需要重复添加为成员")
        try:
            conn.execute(
                "INSERT INTO project_members(project_id,user_id,role,added_by,created_at) VALUES(?,?,?,?,?)",
                (project_id, member["user_id"], "viewer", user["user_id"], now()),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="该用户已经是项目成员") from exc
        conn.execute("UPDATE projects SET updated_at=? WHERE project_id=?", (now(), project_id))
    return {
        "status": "success",
        "project_id": project_id,
        "user_id": member["user_id"],
        "username": member["username"],
        "display_name": member["display_name"],
        "role": "viewer",
    }


@app.delete("/api/projects/{project_id}/members/{member_user_id}")
def remove_project_member(
    project_id: str,
    member_user_id: str,
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, str]:
    owned_project(project_id, user["user_id"])
    with connect() as conn:
        deleted = conn.execute(
            "DELETE FROM project_members WHERE project_id=? AND user_id=?",
            (project_id, member_user_id),
        ).rowcount
        if not deleted:
            raise HTTPException(status_code=404, detail="项目成员不存在")
        conn.execute("UPDATE projects SET updated_at=? WHERE project_id=?", (now(), project_id))
    return {"status": "success"}


@app.get("/api/projects/{project_id}/targets")
def targets(project_id: str, user: dict[str, Any] = Depends(workspace_user)) -> list[dict[str, Any]]:
    project = accessible_project(project_id, user["user_id"])
    with connect() as conn:
        rows = conn.execute(
            """SELECT t.*, p.project_name,
                 sv.thumbnail_path,sv.thumbnail_status,sv.thumbnail_error,
                 (SELECT COUNT(*) FROM result_nodes n
                  WHERE n.project_id=t.project_id AND n.galaxy_id=t.galaxy_id AND n.is_deleted=0 AND n.fitting_status='Success'
                    AND COALESCE((SELECT source_generation FROM source_versions WHERE source_version_id=n.source_version_id),1)=t.source_generation) AS result_count,
                 (SELECT ftt.fitting_status FROM fit_tasks ft JOIN fit_task_targets ftt ON ftt.fit_task_id=ft.fit_task_id
                  WHERE ft.project_id=t.project_id AND ftt.galaxy_id=t.galaxy_id
                    AND COALESCE((SELECT source_generation FROM source_versions WHERE source_version_id=ftt.source_version_id),1)=t.source_generation
                    AND NOT EXISTS (SELECT 1 FROM deleted_fit_tasks d WHERE d.fit_task_id=ft.fit_task_id)
                  ORDER BY ft.created_at DESC,ftt.updated_at DESC LIMIT 1) AS latest_task_status,
                 (SELECT ftt.updated_at FROM fit_tasks ft JOIN fit_task_targets ftt ON ftt.fit_task_id=ft.fit_task_id
                  WHERE ft.project_id=t.project_id AND ftt.galaxy_id=t.galaxy_id
                    AND COALESCE((SELECT source_generation FROM source_versions WHERE source_version_id=ftt.source_version_id),1)=t.source_generation
                    AND NOT EXISTS (SELECT 1 FROM deleted_fit_tasks d WHERE d.fit_task_id=ft.fit_task_id)
                  ORDER BY ft.created_at DESC,ftt.updated_at DESC LIMIT 1) AS latest_task_updated_at
                 ,(SELECT ft.fit_task_id FROM fit_tasks ft JOIN fit_task_targets ftt ON ftt.fit_task_id=ft.fit_task_id
                  WHERE ft.project_id=t.project_id AND ftt.galaxy_id=t.galaxy_id
                    AND COALESCE((SELECT source_generation FROM source_versions WHERE source_version_id=ftt.source_version_id),1)=t.source_generation
                    AND NOT EXISTS (SELECT 1 FROM deleted_fit_tasks d WHERE d.fit_task_id=ft.fit_task_id)
                  ORDER BY ft.created_at DESC,ftt.updated_at DESC LIMIT 1) AS latest_fit_task_id
               FROM galaxy_targets t JOIN projects p ON p.project_id=t.project_id
               LEFT JOIN source_versions sv ON sv.source_version_id=t.current_source_version_id
               WHERE t.project_id=? AND t.is_deleted=0 ORDER BY t.updated_at DESC""",
            (project_id,),
        ).fetchall()
    return [target_payload(row, project["access_role"]) for row in rows]


@app.put("/api/projects/{project_id}/targets/{galaxy_id}/initial-instruction")
def update_target_initial_instruction(
    project_id: str,
    galaxy_id: str,
    body: TargetInstructionIn,
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, Any]:
    """Persist the editable initial per-target fitting instruction."""
    owned_project(project_id, user["user_id"])
    stamp = now()
    with connect() as conn:
        updated = conn.execute(
            """UPDATE galaxy_targets SET initial_fit_instruction=COALESCE(?,initial_fit_instruction),
               expert_components=COALESCE(?,expert_components),updated_at=?
               WHERE project_id=? AND galaxy_id=? AND is_deleted=0""",
            (body.instruction.strip() if body.instruction is not None else None,
             body.expert_components.strip() if body.expert_components is not None else None,
             stamp, project_id, galaxy_id),
        ).rowcount
        if not updated:
            raise HTTPException(status_code=404, detail="星系记录不存在")
        saved = conn.execute("SELECT initial_fit_instruction,expert_components FROM galaxy_targets WHERE project_id=? AND galaxy_id=?",
                             (project_id, galaxy_id)).fetchone()
    return {
        "status": "success",
        "project_id": project_id,
        "galaxy_id": galaxy_id,
        **dict(saved),
        "updated_at": stamp,
    }


@app.get("/api/targets")
def all_targets(
    project_id: str | None = None,
    scope: str = "owned",
    user: dict[str, Any] = Depends(workspace_user),
) -> list[dict[str, Any]]:
    if scope not in {"owned", "shared"}:
        raise HTTPException(status_code=422, detail="scope 必须是 owned 或 shared")
    params: list[Any] = [user["user_id"]]
    project_filter = ""
    if project_id:
        project = accessible_project(project_id, user["user_id"])
        if project["access_role"] != ("owner" if scope == "owned" else "viewer"):
            raise HTTPException(status_code=404, detail="项目不在当前数据范围中")
        project_filter = " AND t.project_id=?"
        params.append(project_id)
    access_join = "" if scope == "owned" else " JOIN project_members pm ON pm.project_id=p.project_id AND pm.user_id=?"
    access_where = "p.owner_id=?" if scope == "owned" else "p.owner_id!=?"
    access_role_sql = "'owner'" if scope == "owned" else "pm.role"
    if scope == "shared":
        params = [user["user_id"], user["user_id"], *params[1:]]
    with connect() as conn:
        rows = conn.execute(
            f"""SELECT t.*, p.project_name,u.username AS owner_username,
                 sv.thumbnail_path,sv.thumbnail_status,sv.thumbnail_error,
                 {access_role_sql} AS access_role,
                 (SELECT COUNT(*) FROM result_nodes n
                  WHERE n.project_id=t.project_id AND n.galaxy_id=t.galaxy_id AND n.is_deleted=0 AND n.fitting_status='Success'
                    AND COALESCE((SELECT source_generation FROM source_versions WHERE source_version_id=n.source_version_id),1)=t.source_generation) AS result_count,
                 (SELECT ftt.fitting_status FROM fit_tasks ft JOIN fit_task_targets ftt ON ftt.fit_task_id=ft.fit_task_id
                  WHERE ft.project_id=t.project_id AND ftt.galaxy_id=t.galaxy_id
                    AND COALESCE((SELECT source_generation FROM source_versions WHERE source_version_id=ftt.source_version_id),1)=t.source_generation
                    AND NOT EXISTS (SELECT 1 FROM deleted_fit_tasks d WHERE d.fit_task_id=ft.fit_task_id)
                  ORDER BY ft.created_at DESC,ftt.updated_at DESC LIMIT 1) AS latest_task_status,
                 (SELECT ftt.updated_at FROM fit_tasks ft JOIN fit_task_targets ftt ON ftt.fit_task_id=ft.fit_task_id
                  WHERE ft.project_id=t.project_id AND ftt.galaxy_id=t.galaxy_id
                    AND COALESCE((SELECT source_generation FROM source_versions WHERE source_version_id=ftt.source_version_id),1)=t.source_generation
                    AND NOT EXISTS (SELECT 1 FROM deleted_fit_tasks d WHERE d.fit_task_id=ft.fit_task_id)
                  ORDER BY ft.created_at DESC,ftt.updated_at DESC LIMIT 1) AS latest_task_updated_at
                 ,(SELECT ft.fit_task_id FROM fit_tasks ft JOIN fit_task_targets ftt ON ftt.fit_task_id=ft.fit_task_id
                  WHERE ft.project_id=t.project_id AND ftt.galaxy_id=t.galaxy_id
                    AND COALESCE((SELECT source_generation FROM source_versions WHERE source_version_id=ftt.source_version_id),1)=t.source_generation
                    AND NOT EXISTS (SELECT 1 FROM deleted_fit_tasks d WHERE d.fit_task_id=ft.fit_task_id)
                  ORDER BY ft.created_at DESC,ftt.updated_at DESC LIMIT 1) AS latest_fit_task_id
               FROM galaxy_targets t JOIN projects p ON p.project_id=t.project_id
               JOIN users u ON u.user_id=p.owner_id
               LEFT JOIN source_versions sv ON sv.source_version_id=t.current_source_version_id{access_join}
               WHERE {access_where}{project_filter} AND t.is_deleted=0 ORDER BY t.updated_at DESC""",
            params,
        ).fetchall()
    return [target_payload(row) for row in rows]


def store_source_version(
    conn: sqlite3.Connection, cleanup: ExitStack, project: dict[str, Any],
    user: dict[str, Any], galaxy_id: str, staged_dir: Path, *,
    display_name: str, data_type: str, band: str | None, expert_components: str = "",
    allow_new_version: bool = False,
) -> tuple[str, list[dict[str, Any]]]:
    project_id = project["project_id"]
    target = conn.execute(
        "SELECT * FROM galaxy_targets WHERE project_id=? AND galaxy_id=?", (project_id, galaxy_id),
    ).fetchone()
    if target and not target["is_deleted"] and not allow_new_version:
        raise HTTPException(status_code=409, detail=f"同一项目内 GalaxyID 不可重复：{galaxy_id}")
    replacement = bool(target and target["is_deleted"])
    generation = (target["source_generation"] if target else 1) + int(replacement)
    version_index = conn.execute(
        "SELECT COALESCE(MAX(version_index),0)+1 FROM source_versions WHERE project_id=? AND galaxy_id=?",
        (project_id, galaxy_id),
    ).fetchone()[0]
    version_name = f"SOURCE-V{version_index:03d}"
    source_id = f"{version_name}-{project_id}-{galaxy_id}"
    source_root = target_root(project, user, galaxy_id) / "source_versions"
    source_root.mkdir(parents=True, exist_ok=True)
    # An independent directory also avoids collisions with orphan files left by interrupted uploads.
    source_dir = Path(tempfile.mkdtemp(prefix=f"{version_name}-", dir=source_root))
    cleanup.callback(shutil.rmtree, source_dir)
    shutil.copytree(staged_dir, source_dir, dirs_exist_ok=True)
    if data_type == "multi_band":
        preview = render_multiband_preview(source_dir, reuse=False)
    else:
        preview = render_source_preview(source_dir)
    saved = [
        {"name": path.relative_to(source_dir).as_posix(), "size": path.stat().st_size, "path": str(path)}
        for path in sorted(source_dir.rglob("*")) if path.is_file()
    ]
    stamp = now()
    if replacement:
        conn.execute(
            """UPDATE galaxy_targets SET display_name=?,data_type=?,source_generation=?,
               initial_fit_instruction='',expert_components=?,is_deleted=0,deleted_at=NULL,deleted_by=NULL,
               accepted_node_id=NULL,accepted_from_fit_task_id=NULL,accepted_by=NULL,accepted_at=NULL,
               created_at=?,updated_at=? WHERE project_id=? AND galaxy_id=?""",
            (display_name, data_type, generation, expert_components, stamp, stamp, project_id, galaxy_id),
        )
    else:
        conn.execute(
            """INSERT INTO galaxy_targets(project_id,galaxy_id,display_name,data_type,expert_components,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?) ON CONFLICT(project_id,galaxy_id) DO UPDATE SET
               display_name=excluded.display_name,updated_at=excluded.updated_at,
               expert_components=COALESCE(NULLIF(excluded.expert_components,''),galaxy_targets.expert_components)""",
            (project_id, galaxy_id, display_name, data_type, expert_components, stamp, stamp),
        )
    conn.execute(
        """INSERT INTO source_versions(
               source_version_id,project_id,galaxy_id,version_index,band,storage_dir,files_json,
               created_by,created_at,thumbnail_path,thumbnail_status,thumbnail_error,source_generation
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (source_id, project_id, galaxy_id, version_index, band, str(source_dir), json_value(saved),
         user["user_id"], stamp, preview["path"] or None, preview["status"], preview["error"] or None, generation),
    )
    conn.execute(
        "UPDATE galaxy_targets SET current_source_version_id=?,updated_at=? WHERE project_id=? AND galaxy_id=?",
        (source_id, stamp, project_id, galaxy_id),
    )
    return source_id, saved


@app.post("/api/projects/import")
async def import_project_archive(
    project_name: str = Form(...),
    data_type: str = Form(...),
    archive: UploadFile = File(...),
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, Any]:
    """Create/update a project from a ZIP whose first-level folders are galaxy IDs."""
    project_name = project_name.strip()
    if not project_name or len(project_name) > 64 or project_name in {".", ".."} or any(char in project_name for char in "/\\"):
        raise HTTPException(status_code=422, detail="项目名称无效，长度应为 1～64 个字符且不能包含路径分隔符")
    if data_type not in {"single_band", "multi_band"}:
        raise HTTPException(status_code=422, detail="请选择单波段或多波段")
    if SINGLE_BAND_ONLY and data_type != "single_band":
        raise HTTPException(status_code=422, detail="当前部署仅支持单波段数据")
    if not (archive.filename or "").lower().endswith(".zip"):
        raise HTTPException(status_code=422, detail="请上传一个 .zip 压缩包")

    with tempfile.TemporaryDirectory(prefix="galaxy-upload-") as temp_name:
        temp_root = Path(temp_name)
        archive_path = temp_root / "upload.zip"
        with archive_path.open("wb") as handle:
            while chunk := await archive.read(1024 * 1024):
                handle.write(chunk)
        try:
            with zipfile.ZipFile(archive_path) as zipped:
                members = safe_zip_members(zipped)
                file_members = [member for member in members if not member.is_dir()]
                if not file_members:
                    raise HTTPException(status_code=422, detail="ZIP 包中没有可导入的文件")
                discover_layout = multiband_zip_layout if data_type == "multi_band" else zip_galaxy_layout
                root_offset, galaxy_ids = discover_layout(file_members)
                invalid_ids = [galaxy_id for galaxy_id in galaxy_ids if not GALAXY_ID_PATTERN.fullmatch(galaxy_id)]
                if invalid_ids:
                    raise HTTPException(status_code=422, detail=f"GalaxyID 命名无效：{', '.join(invalid_ids[:5])}")
                extract_root = temp_root / "extracted"
                extract_root.mkdir()
                for member in members:
                    member_path = Path(member.filename.replace("\\", "/"))
                    if len(member_path.parts) <= root_offset or member_path.parts[root_offset] not in galaxy_ids:
                        continue
                    relative = Path(*member_path.parts[root_offset:])
                    if data_type == "multi_band" and not member.is_dir() and multiband_fits_name(relative.name):
                        raw = Path(relative.parts[0], "raw")
                        if any(part.upper() == "PSF" for part in relative.parts[1:-1]):
                            raw /= "PSF"
                        relative = raw / relative.name
                    destination = extract_root.joinpath(*relative.parts)
                    if data_type == "multi_band" and not member.is_dir() and destination.exists():
                        raise HTTPException(status_code=422, detail=f"多波段 ZIP 有重复文件：{relative}")
                    if member.is_dir():
                        destination.mkdir(parents=True, exist_ok=True)
                        continue
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with zipped.open(member) as source, destination.open("wb") as output:
                        shutil.copyfileobj(source, output)
                if data_type == "multi_band":
                    for galaxy_id in galaxy_ids:
                        validate_multiband_source(extract_root / galaxy_id, galaxy_id)
                galaxy_components = {
                    galaxy_id: read_galaxy_structure(extract_root / galaxy_id, galaxy_id)
                    for galaxy_id in galaxy_ids
                }
        except zipfile.BadZipFile as exc:
            raise HTTPException(status_code=422, detail="ZIP 文件已损坏或格式不正确") from exc

        stamp = now()
        with ExitStack() as cleanup, connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project_row = conn.execute(
                "SELECT * FROM projects WHERE owner_id=? AND project_name=?", (user["user_id"], project_name)
            ).fetchone()
            if project_row:
                project = dict(project_row)
                project_id = project["project_id"]
            else:
                project_id = uid("PRJ")
                conn.execute(
                    "INSERT INTO projects(project_id,project_name,owner_id,description,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                    (project_id, project_name, user["user_id"], "", stamp, stamp),
                )
                project = {"project_id": project_id, "project_name": project_name}

            placeholders = ",".join("?" for _ in galaxy_ids)
            duplicate_rows = conn.execute(
                f"SELECT galaxy_id FROM galaxy_targets WHERE project_id=? AND is_deleted=0 AND galaxy_id IN ({placeholders})",
                (project_id, *galaxy_ids),
            ).fetchall()
            if duplicate_rows:
                duplicates = ", ".join(row["galaxy_id"] for row in duplicate_rows[:5])
                raise HTTPException(status_code=409, detail=f"同一项目内 GalaxyID 不可重复：{duplicates}")

            imported: list[dict[str, Any]] = []
            for galaxy_id in galaxy_ids:
                source_id, saved = store_source_version(
                    conn, cleanup, project, user, galaxy_id, extract_root / galaxy_id,
                    display_name=galaxy_id, data_type=data_type,
                    band="r" if data_type == "single_band" else None,
                    expert_components=galaxy_components[galaxy_id],
                )
                imported.append({
                    "galaxy_id": galaxy_id,
                    "source_version_id": source_id,
                    "file_count": len(saved),
                    "has_initial_fit_instruction": False,
                    "has_expert_components": bool(galaxy_components[galaxy_id]),
                })
            conn.execute("UPDATE projects SET updated_at=? WHERE project_id=?", (stamp, project_id))
            conn.commit()
            cleanup.pop_all()

    return {
        "status": "success",
        "project_id": project_id,
        "project_name": project_name,
        "data_type": data_type,
        "target_count": len(imported),
        "component_count": sum(1 for target in imported if target["has_expert_components"]),
        "targets": imported,
    }


@app.post("/api/projects/{project_id}/targets/upload")
async def upload_target(
    project_id: str,
    galaxy_id: str = Form(...),
    display_name: str = Form(""),
    band: str = Form("r"),
    files: list[UploadFile] = File(...),
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, Any]:
    project = owned_project(project_id, user["user_id"])
    galaxy_id = galaxy_id.strip()
    if not galaxy_id or galaxy_id in {".", ".."} or any(char in galaxy_id for char in "/\\"):
        raise HTTPException(status_code=422, detail="星系 ID 无效")
    with tempfile.TemporaryDirectory(prefix="galaxy-upload-") as staged, ExitStack() as cleanup:
        staged_dir = Path(staged)
        for upload in files:
            name = safe_name(upload.filename or "")
            destination = staged_dir / name
            if destination.exists():
                raise HTTPException(status_code=409, detail=f"本次上传的文件名重复：{name}")
            with destination.open("wb") as handle:
                while chunk := await upload.read(1024 * 1024):
                    handle.write(chunk)
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            full_source_id, saved = store_source_version(
                conn, cleanup, project, user, galaxy_id, staged_dir,
                display_name=display_name.strip() or galaxy_id, data_type="single_band",
                band=band, allow_new_version=True,
                expert_components=read_galaxy_structure(staged_dir, galaxy_id),
            )
            conn.execute("UPDATE projects SET updated_at=? WHERE project_id=?", (now(), project_id))
        cleanup.pop_all()
    return {
        "status": "success",
        "galaxy_id": galaxy_id,
        "source_version_id": full_source_id,
        "files": [{"name": item["name"], "size": item["size"]} for item in saved],
    }


def source_generation(conn: sqlite3.Connection, source_id: str | None) -> int:
    row = conn.execute(
        "SELECT source_generation FROM source_versions WHERE source_version_id=?", (source_id,),
    ).fetchone()
    return row["source_generation"] if row else 1


def require_current_source(conn: sqlite3.Connection, project_id: str, galaxy_id: str, source_id: str | None) -> None:
    target = conn.execute(
        "SELECT source_generation FROM galaxy_targets WHERE project_id=? AND galaxy_id=? AND is_deleted=0",
        (project_id, galaxy_id),
    ).fetchone()
    if not target or not source_id or target["source_generation"] != source_generation(conn, source_id):
        raise HTTPException(status_code=409, detail=f"{galaxy_id} 的源数据已删除或替换，历史拟合仅供查看")


@app.get("/api/projects/{project_id}/targets/{galaxy_id}/history")
def history(
    project_id: str, galaxy_id: str, user: dict[str, Any] = Depends(workspace_user),
    source_version_id: str | None = None,
) -> dict[str, Any]:
    project = accessible_project(project_id, user["user_id"])
    with connect() as conn:
        target = conn.execute("SELECT * FROM galaxy_targets WHERE project_id=? AND galaxy_id=?", (project_id, galaxy_id)).fetchone()
        if not target or (target["is_deleted"] and project["access_role"] != "owner"):
            raise HTTPException(status_code=404, detail="目标不存在")
        target = dict(target)
        generation = target["source_generation"]
        if source_version_id:
            source = conn.execute(
                """SELECT source_generation FROM source_versions
                   WHERE source_version_id=? AND project_id=? AND galaxy_id=?""",
                (source_version_id, project_id, galaxy_id),
            ).fetchone()
            if not source or (source["source_generation"] != generation and project["access_role"] != "owner"):
                raise HTTPException(status_code=404, detail="源数据不存在")
            if source["source_generation"] != generation:
                target["accepted_node_id"] = None
            generation = source["source_generation"]
            target["current_source_version_id"] = source_version_id
        node_query = """SELECT n.* FROM result_nodes n LEFT JOIN source_versions s
                        ON s.source_version_id=n.source_version_id
                        WHERE n.project_id=? AND n.galaxy_id=? AND n.is_deleted=0
                        AND COALESCE(s.source_generation,1)=? ORDER BY n.round_index,n.created_at"""
        node_params = (project_id, galaxy_id, generation)
        rows = conn.execute(node_query, node_params).fetchall()
        ai_recommended_node_ids = {
            str(row["ai_selected_node_id"])
            for row in conn.execute(
                """SELECT ftt.ai_selected_node_id
                   FROM fit_task_targets ftt JOIN fit_tasks ft ON ft.fit_task_id=ftt.fit_task_id
                   WHERE ft.project_id=? AND ftt.galaxy_id=? AND ftt.ai_selected_node_id IS NOT NULL""",
                (project_id, galaxy_id),
            ).fetchall()
        }
        human_review_by_node: dict[str, str] = {}
        for review in conn.execute(
            """SELECT r.review_result_node_id,r.review_status,r.reviewed_at
               FROM fit_task_reviews r JOIN fit_tasks ft ON ft.fit_task_id=r.fit_task_id
               WHERE ft.project_id=? AND r.galaxy_id=? AND r.review_result_node_id IS NOT NULL
                 AND r.reviewed_at IS NOT NULL AND r.review_status IN ('Accept','Refine')""",
            (project_id, galaxy_id),
        ).fetchall():
            human_review_by_node[str(review["review_result_node_id"])] = str(review["review_status"])
        for row in rows:
            if row["fitting_status"] != "Success":
                continue
            summary = normalize_fit_summary(parse_json(row["result_summary"], {}))
            if summary.get("reduced_chisq") is None or (
                summary.get("bic_eff") is None and summary.get("bic") is None
            ):
                recover_node_output_metadata(conn, row["node_id"])
        rows = conn.execute(node_query, node_params).fetchall()
    with connect() as conn:
        nodes = [public_node_with_instruction(conn, dict(row)) for row in rows]
        decorate_node_display_ids(conn, project_id, galaxy_id, nodes)
    for node in nodes:
        node_id = str(node["node_id"])
        node["is_ai_recommended"] = node_id in ai_recommended_node_ids
        node["is_human_reviewed"] = node_id in human_review_by_node
        node["human_review_status"] = human_review_by_node.get(node_id)
    return {
        "target": {**dict(target), "access_role": project["access_role"]},
        "nodes": nodes,
        "access_role": project["access_role"],
    }


@app.delete("/api/projects/{project_id}/targets/{galaxy_id}")
def delete_target(
    project_id: str,
    galaxy_id: str,
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, Any]:
    """Soft-delete a target while retaining sources, tasks, nodes and reviews."""

    owned_project(project_id, user["user_id"])
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        target = conn.execute(
            "SELECT * FROM galaxy_targets WHERE project_id=? AND galaxy_id=?",
            (project_id, galaxy_id),
        ).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="目标不存在")
        if target["is_deleted"]:
            return {"status": "success", "galaxy_id": galaxy_id, "state": "Deleted"}
        active = conn.execute(
            """SELECT ftt.fit_task_id,ftt.fitting_status
               FROM fit_task_targets ftt
               JOIN fit_tasks ft ON ft.fit_task_id=ftt.fit_task_id
               WHERE ft.project_id=? AND ftt.galaxy_id=?
                 AND ftt.fitting_status IN ('Pending','Running','CancelRequested')
               LIMIT 1""",
            (project_id, galaxy_id),
        ).fetchone()
        if active:
            raise HTTPException(
                status_code=409,
                detail="该星系仍有正在运行、等待或正在停止的拟合，请先停止任务并等待状态变为“已停止”",
            )
        stamp = now()
        conn.execute(
            """UPDATE galaxy_targets
               SET is_deleted=1,deleted_at=?,deleted_by=?,updated_at=?
               WHERE project_id=? AND galaxy_id=?""",
            (stamp, user["user_id"], stamp, project_id, galaxy_id),
        )
        conn.execute("UPDATE projects SET updated_at=? WHERE project_id=?", (stamp, project_id))
    return {
        "status": "success",
        "galaxy_id": galaxy_id,
        "state": "Deleted",
        "files_removed": False,
        "history_retained": True,
    }


INSERT_FIT_TARGET = """INSERT INTO fit_task_targets(
    fit_task_target_id,fit_task_id,galaxy_id,base_node_id,source_version_id,
    target_instruction,effective_instruction,instruction_mode,fitting_status,ai_selected_node_id,
    communication_task_id,error_message,created_at,updated_at,expert_components
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""


INSERT_FIT_TASK = """INSERT INTO fit_tasks(
    fit_task_id,project_id,owner_id,task_name,task_type,entry_source,source_fit_task_id,
    note,common_instruction,fitting_mode,data_type,fit_max_round,task_status,target_count,
    created_at,submitted_at,updated_at,workflow_mode,expert_components
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""


class FitTaskIn(BaseModel):
    target_components: dict[str, str] = Field(default_factory=dict)
    fitting_mode: Literal["All Stages", "Image Fitting", "Image then SED"] | None = None
    project_id: str
    task_name: str | None = Field(default=None, min_length=1, max_length=120)
    target_ids: list[str] = Field(min_length=1)
    common_instruction: str = Field(default="", max_length=8000)
    target_instructions: dict[str, str] = {}
    note: str = Field(default="", max_length=2000)
    # 0 means that the platform does not impose a fitting-round limit. The
    # Agent/MCP workflow decides when to stop; cancellation and the service
    # process timeout remain available as operational safeguards.
    fit_max_round: int | None = Field(default=None, ge=0, le=30)
    entry_source: str = "data_selection"
    source_fit_task_id: str | None = None
    request_id: str | None = Field(default=None, max_length=100)


def summarize_components(values) -> tuple[str, str]:
    unique = set(values)
    if any(len(value) > MAX_TARGET_INSTRUCTION_CHARS for value in unique):
        raise HTTPException(422, "限定成分组合不能超过 8000 个字符")
    if not unique or unique == {""}:
        return "standard", ""
    return ("mixed" if "" in unique else "expert"), next(iter(unique)) if len(unique) == 1 else ""


def fit_task_request_fingerprint(body: FitTaskIn, target_ids: list[str]) -> str:
    payload = {
        "project_id": body.project_id,
        "task_name": body.task_name.strip() if body.task_name is not None else None,
        "target_ids": sorted(target_ids),
        "common_instruction": body.common_instruction.strip(),
        "target_instructions": {
            key: str(value).strip()
            for key, value in sorted(body.target_instructions.items())
            if str(value).strip()
        },
        "note": body.note.strip(),
        "fit_max_round": body.fit_max_round,
        **({"target_components": body.target_components} if body.target_components else {}),
        **({"fitting_mode": body.fitting_mode} if body.fitting_mode else {}),
        "entry_source": body.entry_source,
        "source_fit_task_id": body.source_fit_task_id,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def default_fit_task_name(conn, project_id: str, galaxy_id: str | None, stamp: str) -> str:
    local_time = datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(timezone(timedelta(hours=8)))
    day = local_time.strftime("%Y-%m-%d")
    if galaxy_id is None:
        base_name = f"{day}_{local_time:%H-%M-%S}_批量拟合"
        name_pattern = rf"{day}_\d{{2}}-\d{{2}}-\d{{2}}_批量拟合(?:-(\d+))?"
    else:
        base_name = f"{day}_{galaxy_id}"
        name_pattern = re.escape(base_name) + r"(?:-(\d+))?"
    rows = conn.execute(
        """SELECT ft.task_name, ft.task_type, EXISTS(
               SELECT 1 FROM fit_task_targets t WHERE t.fit_task_id=ft.fit_task_id AND t.galaxy_id=?
           ) AS same_galaxy
           FROM fit_tasks ft WHERE ft.project_id=? AND ft.task_name LIKE ?""",
        (galaxy_id, project_id, f"{day}%"),
    ).fetchall()
    used_names = {row["task_name"] for row in rows}
    highest = -1
    for row in rows:
        same_sequence = row["task_type"] == "batch" if galaxy_id is None else row["same_galaxy"]
        if not same_sequence:
            continue
        match = re.fullmatch(name_pattern, row["task_name"])
        if match:
            highest = max(highest, int(match[1] or 0))
    number = highest + 1
    while (name := base_name if number == 0 else f"{base_name}-{number}") in used_names:
        number += 1
    return name


@app.get("/api/fit-tasks/default-name")
def suggest_fit_task_name(
    project_id: str, galaxy_id: str | None = None, user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, str]:
    owned_project(project_id, user["user_id"])
    with connect() as conn:
        if galaxy_id is not None and not conn.execute(
            "SELECT 1 FROM galaxy_targets WHERE project_id=? AND galaxy_id=? AND is_deleted=0", (project_id, galaxy_id),
        ).fetchone():
            raise HTTPException(status_code=404, detail="星系目标不存在")
        return {"task_name": default_fit_task_name(conn, project_id, galaxy_id, now())}


def next_round(conn, project_id: str, galaxy_id: str, parent_node_id: str | None) -> int:
    if parent_node_id:
        parent = conn.execute("SELECT round_index FROM result_nodes WHERE node_id=?", (parent_node_id,)).fetchone()
        if parent:
            return int(parent["round_index"]) + 1
    # A node created directly from source data is always a first-round node.
    # Parallel attempts from the source share round 1; parent_node_id defines
    # depth, while child_index remains an internal branch ordering field.
    return 1


def create_node(
    conn, *, task: dict[str, Any], task_target: dict[str, Any], project: dict[str, Any],
    user: dict[str, Any], parent_node_id: str | None, fit_type: str = "AI",
    seed_from_result: bool = False,
) -> dict[str, Any]:
    multi_band = task["data_type"] == "multi_band"
    resume_summary = None
    if parent_node_id and multi_band and (seed_from_result or fit_type == "human"):
        parent = conn.execute("SELECT output_dir_file_list FROM result_nodes WHERE node_id=?", (parent_node_id,)).fetchone()
        paths = [
            Path(item["path"]) for item in parse_json(parent["output_dir_file_list"], [])
            if item.get("path") and Path(item["path"]).suffix.lower() == ".gssummary"
        ] if parent else []
        if len(paths) == 1 and paths[0].is_file():
            resume_summary = storage_path(str(paths[0]))
        elif fit_type == "human":
            raise HTTPException(status_code=422, detail="所选轮次缺少可用于续跑的 .gssummary")
    node_id = uid("NODE")
    fit_run_id = uid("RUN")
    round_index = next_round(conn, task["project_id"], task_target["galaxy_id"], parent_node_id)
    if parent_node_id is None:
        sibling_row = conn.execute(
            "SELECT COUNT(*) AS n FROM result_nodes WHERE project_id=? AND galaxy_id=? AND parent_node_id IS NULL AND is_deleted=0",
            (task["project_id"], task_target["galaxy_id"]),
        ).fetchone()
    else:
        sibling_row = conn.execute(
            "SELECT COUNT(*) AS n FROM result_nodes WHERE project_id=? AND galaxy_id=? AND parent_node_id=? AND is_deleted=0",
            (task["project_id"], task_target["galaxy_id"], parent_node_id),
        ).fetchone()
    child_index = int(sibling_row["n"] or 0) + 1
    galaxy_root = target_root(project, user, task_target["galaxy_id"])
    node_dir = galaxy_root / node_id
    input_dir = node_dir / "input"
    output_dir = node_dir / "output"
    input_dir.mkdir(parents=True, exist_ok=False)
    output_dir.mkdir(parents=True, exist_ok=True)
    config_suffixes = {".lyric", ".prior"} if multi_band else {
        ".feedme", ".con", ".cons", ".constrain", ".lyric", ".prior",
    }
    copied_names: set[str] = set()
    if parent_node_id:
        parent = conn.execute(
            "SELECT input_dir,round_index FROM result_nodes WHERE node_id=?",
            (parent_node_id,),
        ).fetchone()
        parent_input = Path(parent["input_dir"]) if parent and parent["input_dir"] else None
        if parent_input and parent_input.is_dir():
            parent_files = [src for src in sorted(parent_input.iterdir()) if src.is_file()]
            # MCP keeps intermediate _iterN.feedme files for audit.  A new
            # execution must receive exactly one entry feedme, so inherit the
            # selected parent's matching/latest iteration only.
            feedmes = [src for src in parent_files if src.suffix.lower() == ".feedme"]
            selected_feedme = None
            if feedmes:
                parent_round = int(parent["round_index"] or 0)
                exact = [src for src in feedmes if re.search(rf"(?:^|_)iter{parent_round}\.feedme$", src.name, re.I)]
                def feedme_rank(path: Path) -> tuple[int, int, str]:
                    match = re.search(r"(?:^|_)iter(\d+)\.feedme$", path.name, re.I)
                    return (1 if match else 0, int(match.group(1)) if match else -1, path.name)
                selected_feedme = exact[0] if exact else max(feedmes, key=feedme_rank)
            lyrics = [src for src in parent_files if src.suffix.lower() == ".lyric"]
            if multi_band:
                image_lyrics = [src for src in lyrics if not src.name.endswith("_for_image_sed_fitting.lyric")]
                lyrics = image_lyrics or lyrics
            selected_lyric = max(lyrics, key=lambda path: path.stat().st_mtime_ns) if lyrics else None
            for src in parent_files:
                if multi_band and src.suffix.lower() not in config_suffixes and src.name != GALAXY_STRUCTURE_FILENAME:
                    continue
                if src.suffix.lower() == ".feedme" and src != selected_feedme:
                    continue
                if src.suffix.lower() == ".lyric" and src != selected_lyric:
                    continue
                if src.is_file() and not is_fits_artifact(src) and src.name != MULTIBAND_RESUME_FILENAME:
                    shutil.copy2(src, input_dir / src.name)
                    copied_names.add(src.name)
    source = conn.execute("SELECT * FROM source_versions WHERE source_version_id=?", (task_target["source_version_id"],)).fetchone()
    source_files = parse_json(source["files_json"], []) if source else []
    for item in source_files:
        src = Path(item["path"])
        suffix = src.suffix.lower()
        inherited_primary = any(Path(name).suffix.lower() == suffix for name in copied_names)
        is_config = suffix in config_suffixes
        is_instruction = task["data_type"] == "multi_band" and src.name == GALAXY_STRUCTURE_FILENAME
        if src.name not in copied_names and (is_config or is_instruction) and not (suffix in {".feedme", ".lyric"} and inherited_primary):
            shutil.copy2(src, input_dir / src.name)
    if resume_summary:
        shutil.copy2(resume_summary, input_dir / MULTIBAND_RESUME_FILENAME)
    stamp = now()
    input_files = [{"name": p.name, "path": str(p)} for p in sorted(input_dir.iterdir()) if p.is_file()]
    conn.execute(
        """INSERT INTO result_nodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            node_id, parent_node_id, task["project_id"], task_target["galaxy_id"], task_target["source_version_id"],
            task["fit_task_id"], task_target["fit_task_target_id"], fit_run_id,
            f"ROUND-{round_index:03d}", round_index, child_index, str(round_index), task["data_type"], task["fitting_mode"],
            fit_type, "Pending", "Unverified", 0, 0, str(input_dir), str(output_dir), json_value(input_files), "[]", None, None, stamp, stamp,
        ),
    )
    conn.execute(
        "INSERT INTO fit_runs(fit_run_id,node_id,fit_task_id,fit_task_target_id,run_status) VALUES(?,?,?,?,?)",
        (fit_run_id, node_id, task["fit_task_id"], task_target["fit_task_target_id"], "Pending"),
    )
    sync_node_manifest(conn, node_id)
    return row_dict(conn.execute("SELECT * FROM result_nodes WHERE node_id=?", (node_id,)).fetchone()) or {}


@app.post("/api/fit-tasks")
def create_fit_task(body: FitTaskIn, background: BackgroundTasks, user: dict[str, Any] = Depends(workspace_user)) -> dict[str, Any]:
    project = owned_project(body.project_id, user["user_id"])
    fit_task_id = uid("TASK")
    stamp = now()
    unique_targets = list(dict.fromkeys(body.target_ids))
    fingerprint = fit_task_request_fingerprint(body, unique_targets)
    client_request_id = (body.request_id or "").strip()
    request_key = f"client:{client_request_id}" if client_request_id else f"auto:{fingerprint}"
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not client_request_id:
            source_ids = conn.execute(
                f"""SELECT current_source_version_id,expert_components,initial_fit_instruction FROM galaxy_targets
                    WHERE project_id=? AND is_deleted=0 AND galaxy_id IN ({','.join('?' for _ in unique_targets)})
                    ORDER BY galaxy_id""",
                (body.project_id, *unique_targets),
            )
            source_fingerprint = hashlib.sha256(json_value([tuple(row) for row in source_ids]).encode()).hexdigest()
            request_key = f"{request_key}:{source_fingerprint}"
        reserved = conn.execute(
            """INSERT OR IGNORE INTO fit_task_requests(
                   owner_id,request_key,request_fingerprint,fit_task_id,created_at
               ) VALUES(?,?,?,?,?)""",
            (user["user_id"], request_key, fingerprint, fit_task_id, stamp),
        ).rowcount
        if not reserved:
            previous = conn.execute(
                "SELECT * FROM fit_task_requests WHERE owner_id=? AND request_key=?",
                (user["user_id"], request_key),
            ).fetchone()
            if previous and previous["request_fingerprint"] != fingerprint:
                raise HTTPException(status_code=409, detail="该提交标识已用于另一组拟合参数，请重新打开创建窗口")
            if previous:
                recent_auto = False
                if request_key.startswith("auto:"):
                    created = datetime.fromisoformat(previous["created_at"].replace("Z", "+00:00"))
                    recent_auto = (datetime.now(timezone.utc) - created).total_seconds() <= 30
                if client_request_id or recent_auto:
                    return {
                        "status": "success",
                        "fit_task_id": previous["fit_task_id"],
                        "target_count": len(unique_targets),
                        "idempotent_replay": True,
                    }
                conn.execute(
                    """UPDATE fit_task_requests
                       SET request_fingerprint=?,fit_task_id=?,created_at=?
                       WHERE owner_id=? AND request_key=?""",
                    (fingerprint, fit_task_id, stamp, user["user_id"], request_key),
                )
        if body.source_fit_task_id:
            parent_task = conn.execute(
                "SELECT 1 FROM fit_tasks WHERE fit_task_id=? AND owner_id=? AND project_id=?",
                (body.source_fit_task_id, user["user_id"], body.project_id),
            ).fetchone()
            if not parent_task:
                raise HTTPException(status_code=404, detail="原拟合任务不存在")
            root_id, group_ids = fit_task_group_ids(conn, body.source_fit_task_id)
            require_visible_fit_group(conn, root_id)
            for parent_target in latest_group_targets(conn, group_ids):
                if parent_target["galaxy_id"] in unique_targets:
                    require_current_source(
                        conn, body.project_id, parent_target["galaxy_id"], parent_target["source_version_id"],
                    )
        rows = conn.execute(
            f"SELECT * FROM galaxy_targets WHERE project_id=? AND is_deleted=0 AND galaxy_id IN ({','.join('?' for _ in unique_targets)})",
            (body.project_id, *unique_targets),
        ).fetchall()
        found = {row["galaxy_id"]: dict(row) for row in rows}
        missing = [target_id for target_id in unique_targets if target_id not in found]
        if missing:
            raise HTTPException(status_code=422, detail=f"目标不存在：{', '.join(missing)}")
        data_types = {target["data_type"] for target in found.values()}
        if len(data_types) != 1:
            raise HTTPException(status_code=422, detail="同一拟合任务不能混合单波段和多波段目标")
        task_data_type = data_types.pop()
        if body.target_components.keys() - found.keys():
            raise HTTPException(422, "限定成分中包含未选中的星系")
        target_components = {
            key: body.target_components.get(key, source["expert_components"]).strip()
            for key, source in found.items()
        }
        workflow_mode, components = summarize_components(target_components.values())
        fitting_mode = body.fitting_mode or ("All Stages" if task_data_type == "multi_band" else "Image Fitting")
        if task_data_type != "multi_band" and fitting_mode != "Image Fitting":
            raise HTTPException(status_code=422, detail="单波段任务仅支持 Image 拟合")
        minimum = {"All Stages": 3, "Image then SED": 2, "Image Fitting": 1}[fitting_mode]
        if body.fit_max_round and body.fit_max_round < minimum:
            raise HTTPException(status_code=422, detail=f"所选拟合阶段至少需要 {minimum} 轮，请提高上限或选择 AI 自行决定")
        max_rounds = body.fit_max_round
        if max_rounds is None:
            max_rounds = 8 if task_data_type == "multi_band" else 3
        if SINGLE_BAND_ONLY and task_data_type != "single_band":
            raise HTTPException(status_code=422, detail="当前部署仅支持单波段拟合")
        task_name = body.task_name
        if task_name is None:
            galaxy_id = unique_targets[0] if len(unique_targets) == 1 else None
            task_name = default_fit_task_name(conn, body.project_id, galaxy_id, stamp)
        conn.execute(
            INSERT_FIT_TASK,
            (
                fit_task_id, body.project_id, user["user_id"], task_name, "batch" if len(unique_targets) > 1 else "single",
                body.entry_source, body.source_fit_task_id, body.note, body.common_instruction, fitting_mode, task_data_type,
                max_rounds,
                "Submitted", len(unique_targets), stamp, stamp, stamp, workflow_mode, components,
            ),
        )
        for galaxy_id in unique_targets:
            target = found[galaxy_id]
            if not target["current_source_version_id"]:
                raise HTTPException(status_code=422, detail=f"{galaxy_id} 没有源数据")
            # A task created from data management is an independent attempt.
            # Continuing from a result node is reserved for explicit Refine.
            base = None
            default_instruction = target.get("initial_fit_instruction", "")
            extra = body.target_instructions.get(galaxy_id, default_instruction).strip()
            effective = "\n".join(part for part in (body.common_instruction.strip(), extra) if part)
            target_record_id = uid("TASKTARGET")
            conn.execute(
                INSERT_FIT_TARGET,
                (target_record_id, fit_task_id, galaxy_id, base, target["current_source_version_id"], extra or None,
                 effective, "append", "Pending", None, None, None, stamp, stamp,
                 target_components.get(galaxy_id, "")),
            )
            task = row_dict(conn.execute("SELECT * FROM fit_tasks WHERE fit_task_id=?", (fit_task_id,)).fetchone()) or {}
            task_target = row_dict(conn.execute("SELECT * FROM fit_task_targets WHERE fit_task_target_id=?", (target_record_id,)).fetchone()) or {}
            create_node(
                conn, task=task, task_target=task_target, project=project, user=user, parent_node_id=base,
            )
    background.add_task(execute_fit_task, fit_task_id)
    return {
        "status": "success",
        "fit_task_id": fit_task_id,
        "task_name": task_name,
        "target_count": len(unique_targets),
        "idempotent_replay": False,
    }


def materialize_raw(conn, node: dict[str, Any]) -> None:
    source = conn.execute("SELECT * FROM source_versions WHERE source_version_id=?", (node["source_version_id"],)).fetchone()
    if not source:
        raise RuntimeError("source version missing")
    raw_dir = Path(node["input_dir"]).parent.parent / "raw"
    source_root = Path(source["storage_dir"])
    source_raw_dir = source_root / "raw"
    if source_raw_dir.is_dir():
        # The uploaded source version is immutable. Point the galaxy-level raw
        # directory at it instead of permanently duplicating every FITS file.
        if raw_dir.is_symlink() and raw_dir.resolve() == source_raw_dir.resolve():
            return
        if raw_dir.is_symlink() or raw_dir.is_file():
            raw_dir.unlink()
        elif raw_dir.exists():
            shutil.rmtree(raw_dir)
        raw_dir.parent.mkdir(parents=True, exist_ok=True)
        raw_dir.symlink_to(os.path.relpath(source_raw_dir, raw_dir.parent), target_is_directory=True)
        return

    # Compatibility path for source versions created by the old direct-file
    # uploader, where files were stored flat instead of under source/raw/.
    if raw_dir.is_symlink() or raw_dir.is_file():
        raw_dir.unlink()
    elif raw_dir.exists():
        shutil.rmtree(raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)
    for item in parse_json(source["files_json"], []):
        src = Path(item["path"])
        if src.suffix.lower() not in {".feedme", ".con", ".cons", ".constrain", ".lyric", ".prior"}:
            shutil.copy2(src, raw_dir / src.name)


def post_json(url: str, payload: dict[str, Any], timeout: int = 30) -> dict[str, Any]:
    request = UrlRequest(url, data=json.dumps(payload, ensure_ascii=False).encode(), headers={"content-type": "application/json"}, method="POST")
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode())
    except HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}: {exc.read().decode(errors='replace')}") from exc
    except URLError as exc:
        raise RuntimeError(str(exc.reason)) from exc


def get_json(url: str, timeout: int = 15) -> dict[str, Any]:
    request = UrlRequest(url, headers={"accept": "application/json"}, method="GET")
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode())
    except HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}: {exc.read().decode(errors='replace')}") from exc
    except URLError as exc:
        raise RuntimeError(str(exc.reason)) from exc


ACTIVE_FIT_STATES = {"Pending", "Running", "CancelRequested"}


def cancel_communication_task(external_task_id: str) -> dict[str, Any]:
    """Ask communication_service to stop one execution task."""

    return post_json(
        f"{COMMUNICATION_SERVICE_URL}/api/galfit-workflows/{external_task_id}/cancel",
        {},
        timeout=30,
    )


def reclaim_node_directories(nodes: list[dict[str, Any]]) -> None:
    """Remove exact, preallocated node directories after their DB rows are gone."""

    allowed_roots = [STORAGE_ROOT.resolve(), (RUNTIME_ROOT / "storage").resolve()]
    for node in nodes:
        input_dir = node.get("input_dir")
        node_id = node.get("node_id")
        if not input_dir or not node_id:
            continue
        node_dir = Path(input_dir).resolve().parent
        if node_dir.name != node_id:
            continue
        if not any(node_dir.is_relative_to(root) for root in allowed_roots):
            continue
        if node_dir.is_dir():
            shutil.rmtree(node_dir)


def finalize_cancelled_target(fit_task_target_id: str, reason: str = "用户停止拟合") -> list[dict[str, Any]]:
    """Mark a target cancelled and reclaim only its unfinished result nodes."""

    reclaimed: list[dict[str, Any]] = []
    with connect() as conn:
        target = conn.execute(
            "SELECT * FROM fit_task_targets WHERE fit_task_target_id=?",
            (fit_task_target_id,),
        ).fetchone()
        if not target:
            return reclaimed
        stamp = now()
        conn.execute(
            """UPDATE fit_task_targets
               SET fitting_status='Cancelled',error_message=?,updated_at=?
               WHERE fit_task_target_id=? AND fitting_status IN ('Pending','Running','CancelRequested')""",
            (reason, stamp, fit_task_target_id),
        )
        reclaimed = [
            dict(row)
            for row in conn.execute(
                """SELECT * FROM result_nodes
                   WHERE fit_task_target_id=? AND fitting_status!='Success'
                   ORDER BY round_index DESC,created_at DESC""",
                (fit_task_target_id,),
            ).fetchall()
        ]
        node_ids = [node["node_id"] for node in reclaimed]
        if node_ids:
            placeholders = ",".join("?" for _ in node_ids)
            conn.execute(f"DELETE FROM fit_runs WHERE node_id IN ({placeholders})", node_ids)
            conn.execute(f"DELETE FROM result_nodes WHERE node_id IN ({placeholders})", node_ids)
        ensure_terminal_target_review(conn, dict(target))
        refresh_task_status_conn(conn, target["fit_task_id"], stamp)
    reclaim_node_directories(reclaimed)
    return reclaimed


def stop_fit_target(fit_task_target_id: str) -> dict[str, Any]:
    """Stop one platform target, then reclaim its unused allocated node."""

    with connect() as conn:
        target = conn.execute(
            "SELECT * FROM fit_task_targets WHERE fit_task_target_id=?",
            (fit_task_target_id,),
        ).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="拟合目标不存在")
        previous_status = target["fitting_status"]
        if previous_status == "Cancelled":
            return {"status": "success", "state": "Cancelled", "reclaimed_node_count": 0}
        if previous_status not in ACTIVE_FIT_STATES:
            raise HTTPException(status_code=409, detail=f"当前状态 {previous_status} 无法停止")
        external_task_id = target["communication_task_id"]
        conn.execute(
            """UPDATE fit_task_targets SET fitting_status='CancelRequested',updated_at=?
               WHERE fit_task_target_id=?""",
            (now(), fit_task_target_id),
        )
        refresh_task_status_conn(conn, target["fit_task_id"])

    if external_task_id:
        try:
            remote = cancel_communication_task(external_task_id)
        except Exception as exc:
            with connect() as conn:
                conn.execute(
                    """UPDATE fit_task_targets SET fitting_status=?,error_message=?,updated_at=?
                       WHERE fit_task_target_id=? AND fitting_status='CancelRequested'""",
                    (previous_status, f"停止请求失败：{exc}", now(), fit_task_target_id),
                )
                refresh_task_status_conn(conn, target["fit_task_id"])
            raise HTTPException(status_code=502, detail=f"communication_service 停止失败：{exc}") from exc
        remote_state = str(remote.get("state", "")).lower()
        if remote_state in {"succeeded", "failed"}:
            with connect() as conn:
                conn.execute(
                    """UPDATE fit_task_targets SET fitting_status=?,updated_at=?
                       WHERE fit_task_target_id=? AND fitting_status='CancelRequested'""",
                    (previous_status, now(), fit_task_target_id),
                )
                refresh_task_status_conn(conn, target["fit_task_id"])
            raise HTTPException(status_code=409, detail="远程任务已经结束，请等待最终状态同步")

    reclaimed = finalize_cancelled_target(fit_task_target_id)
    return {
        "status": "success",
        "state": "Cancelled",
        "communication_task_id": external_task_id,
        "reclaimed_node_count": len(reclaimed),
    }


def mock_result_svg(galaxy_id: str, round_index: int) -> str:
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="620" viewBox="0 0 1080 620">
    <rect width="1080" height="620" fill="#18232f"/><text x="38" y="52" fill="#fff" font-size="24" font-family="sans-serif">{galaxy_id} · Round {round_index}</text>
    <g transform="translate(55 95)"><rect width="280" height="390" fill="#07111d"/><circle cx="140" cy="195" r="92" fill="#ee713f" opacity=".28"/><circle cx="140" cy="195" r="48" fill="#ffb36f" opacity=".66"/><circle cx="140" cy="195" r="12" fill="#fff"/><text x="16" y="370" fill="#8ba0b5" font-family="sans-serif">DATA</text></g>
    <g transform="translate(400 95)"><rect width="280" height="390" fill="#07111d"/><ellipse cx="140" cy="195" rx="90" ry="68" fill="#ff6d3d" opacity=".42"/><circle cx="140" cy="195" r="38" fill="#ffd29a"/><text x="16" y="370" fill="#8ba0b5" font-family="sans-serif">MODEL</text></g>
    <g transform="translate(745 95)"><rect width="280" height="390" fill="#07111d"/><circle cx="140" cy="195" r="96" fill="none" stroke="#2b7cff" stroke-width="18" opacity=".65"/><circle cx="140" cy="195" r="52" fill="none" stroke="#ff4d64" stroke-width="16" opacity=".7"/><text x="16" y="370" fill="#8ba0b5" font-family="sans-serif">RESIDUAL</text></g>
    <text x="55" y="555" fill="#b8c5d2" font-size="18" font-family="sans-serif">Local mock result · replace FIT_EXECUTION_MODE=remote to call communication_service</text></svg>'''


def complete_mock_target(task_target_id: str) -> None:
    time.sleep(0.15)
    with connect() as conn:
        task_target = conn.execute(
            "SELECT fitting_status FROM fit_task_targets WHERE fit_task_target_id=?",
            (task_target_id,),
        ).fetchone()
        if not task_target or task_target["fitting_status"] not in {"Pending", "Running"}:
            return
        node = row_dict(conn.execute("SELECT * FROM result_nodes WHERE fit_task_target_id=? ORDER BY created_at DESC LIMIT 1", (task_target_id,)).fetchone())
        if not node:
            return
        output_dir = Path(node["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)
        preview = output_dir / "fit_comparison.svg"
        preview.write_text(mock_result_svg(node["galaxy_id"], node["round_index"]), encoding="utf-8")
        summary = output_dir / "summary.md"
        summary.write_text(f"# {node['galaxy_id']}\n\n- Round: {node['round_index']}\n- Status: Success\n- Reduced chi-square: 1.08\n", encoding="utf-8")
        analysis = output_dir / "analysis.md"
        analysis.write_text("# Agent 分析\n\n本地模拟拟合已完成。结果可进入批量审核。\n", encoding="utf-8")
        artifacts = [
            {"name": preview.name, "type": "fit_image", "path": str(preview)},
            {"name": summary.name, "type": "summary", "path": str(summary)},
            {"name": analysis.name, "type": "agent_analysis", "path": str(analysis)},
        ]
        result_summary = {"model_components": ["Bulge", "Disk"], "reduced_chisq": 1.08, "convergence_status": "ok"}
        stamp = now()
        conn.execute(
            "UPDATE result_nodes SET fitting_status='Success',output_dir_file_list=?,result_summary=?,updated_at=? WHERE node_id=?",
            (json_value(artifacts), json_value(result_summary), stamp, node["node_id"]),
        )
        conn.execute("UPDATE fit_runs SET run_status='Success',started_at=?,completed_at=?,exit_code=0 WHERE node_id=?", (stamp, stamp, node["node_id"]))
        conn.execute(
            "UPDATE fit_task_targets SET fitting_status='Success',ai_selected_node_id=?,updated_at=? WHERE fit_task_target_id=?",
            (node["node_id"], stamp, task_target_id),
        )
        ensure_review(conn, node["fit_task_id"], node["galaxy_id"], node["node_id"])


def execute_remote_target(task: dict[str, Any], target: dict[str, Any], node: dict[str, Any]) -> None:
    with connect() as conn:
        current_target = conn.execute(
            "SELECT fitting_status FROM fit_task_targets WHERE fit_task_target_id=?",
            (target["fit_task_target_id"],),
        ).fetchone()
        if not current_target or current_target["fitting_status"] != "Pending":
            return
        materialize_raw(conn, node)
        owner = conn.execute("SELECT username FROM users WHERE user_id=?", (task["owner_id"],)).fetchone()
        project = conn.execute("SELECT project_name FROM projects WHERE project_id=?", (task["project_id"],)).fetchone()
        input_files = [str(p) for p in Path(node["input_dir"]).iterdir() if p.is_file()]
        if not any(Path(p).suffix.lower() in {".feedme", ".lyric"} for p in input_files):
            raise RuntimeError("远程拟合需要上传 .feedme（单波段）或 .lyric（多波段）配置文件")
    fit_type = node["fit_type"]
    # Manual one-round review always starts from an image configuration.
    mode = "Image Fitting" if fit_type == "human" else task["fitting_mode"]
    components = target.get("expert_components", "") if fit_type == "AI" else ""
    task_model_profiles = {
        purpose: profile
        for purpose in ("fit_agent", "mcp_analysis")
        if (profile := model_profile_for_user(task["owner_id"], purpose))
    } if fit_type == "AI" else {}
    payload = {
        "owner": owner["username"] if owner else task["owner_id"],
        "parent_metadata": None,
        "current_metadata": {
            "owner": owner["username"] if owner else task["owner_id"], "project_name": project["project_name"] if project else task["project_id"], "galaxy_id": target["galaxy_id"],
            "node_id": node["node_id"], "parent_node_id": node["parent_node_id"], "round_index": node["round_index"],
            "display_name": node["display_name"], "fitting_status": "Pending", "validation_status": "Unverified",
            "fitting_mode": mode, "data_type": task["data_type"], "input_dir": node["input_dir"],
            "output_dir": node["output_dir"], "input_dir_file_list": input_files, "output_dir_file_list": [],
        },
        "fit_type": fit_type,
        "workflow_mode": "expert" if components else "standard",
        "expert_components": components,
        "fit_max_round": 1 if fit_type == "human" else task["fit_max_round"],
        "data_type": task["data_type"],
        "fitting_mode": mode, "project_name": project["project_name"] if project else task["project_id"], "galaxy_id": target["galaxy_id"],
        "node_id": node["node_id"], "parent_node_id": node["parent_node_id"],
        "platform_callback_url": f"{PLATFORM_PUBLIC_URL}/api/fitting/callbacks",
        "idempotency_key": f"{task['fit_task_id']}:{target['galaxy_id']}:{node['node_id']}",
        "fit_instruction": target["effective_instruction"] if fit_type == "AI" else "",
        "bizInfo": {"fit_task_id": task["fit_task_id"], "fit_task_target_id": target["fit_task_target_id"]},
    }
    if task["data_type"] == "multi_band":
        payload["args"] = ["--fit_method", "ES"]
        resume = Path(node["input_dir"]) / MULTIBAND_RESUME_FILENAME
        if fit_type == "human" and resume.is_file():
            payload["args"].extend(["--readsummary", str(resume)])
    if task_model_profiles:
        payload["model_settings_token"] = encrypt_profile(task_model_profiles, RUNTIME_ROOT)
    response = post_json(f"{COMMUNICATION_SERVICE_URL}/api/local-fit-requests", payload)
    external_id = response.get("task_id")
    if not external_id:
        raise RuntimeError(f"communication_service 未返回 task_id：{response}")
    with connect() as conn:
        stamp = now()
        updated = conn.execute(
            """UPDATE fit_task_targets SET fitting_status='Running',communication_task_id=?,updated_at=?
               WHERE fit_task_target_id=? AND fitting_status='Pending'""",
            (external_id, stamp, target["fit_task_target_id"]),
        ).rowcount
        if updated:
            conn.execute("UPDATE result_nodes SET fitting_status='Running',updated_at=? WHERE node_id=?", (stamp, node["node_id"]))
            conn.execute("UPDATE fit_runs SET run_status='Running',external_task_id=?,started_at=? WHERE node_id=?", (external_id, stamp, node["node_id"]))
    if not updated:
        # The user stopped this target while the remote submission request was
        # in flight.  Cancel the newly returned task so it cannot run orphaned.
        try:
            cancel_communication_task(external_id)
        except Exception:
            pass


def execute_fit_task(fit_task_id: str) -> None:
    with connect() as conn:
        task = row_dict(conn.execute("SELECT * FROM fit_tasks WHERE fit_task_id=?", (fit_task_id,)).fetchone())
        targets = [dict(row) for row in conn.execute("SELECT * FROM fit_task_targets WHERE fit_task_id=?", (fit_task_id,)).fetchall()]
        conn.execute("UPDATE fit_tasks SET task_status='Running',updated_at=? WHERE fit_task_id=?", (now(), fit_task_id))
    if not task:
        return
    for target in targets:
        try:
            with connect() as conn:
                current = conn.execute(
                    "SELECT fitting_status FROM fit_task_targets WHERE fit_task_target_id=?",
                    (target["fit_task_target_id"],),
                ).fetchone()
                if not current or current["fitting_status"] != "Pending":
                    continue
                node = row_dict(conn.execute("SELECT * FROM result_nodes WHERE fit_task_target_id=? ORDER BY created_at DESC LIMIT 1", (target["fit_task_target_id"],)).fetchone())
            if not node:
                raise RuntimeError("未找到预分配结果节点")
            if FIT_EXECUTION_MODE == "remote":
                execute_remote_target(task, target, node)
            else:
                complete_mock_target(target["fit_task_target_id"])
        except Exception as exc:
            with connect() as conn:
                stamp = now()
                changed = conn.execute(
                    """UPDATE fit_task_targets SET fitting_status='Failed',error_message=?,updated_at=?
                       WHERE fit_task_target_id=? AND fitting_status IN ('Pending','Running')""",
                    (str(exc), stamp, target["fit_task_target_id"]),
                ).rowcount
                if changed:
                    conn.execute("UPDATE result_nodes SET fitting_status='Failed',is_deleted=1,updated_at=? WHERE fit_task_target_id=? AND fitting_status!='Success'", (stamp, target["fit_task_target_id"]))
    if FIT_EXECUTION_MODE != "remote":
        refresh_task_status(fit_task_id)


def ensure_review(conn, fit_task_id: str, galaxy_id: str, node_id: str) -> None:
    fit_task_id = fit_task_root_id(conn, fit_task_id)
    stamp = now()
    conversation = ensure_task_conversation(conn, fit_task_id)
    conversation_id = conversation["conversation_id"]
    conn.execute(
        """INSERT INTO fit_task_reviews(
               fit_task_id,galaxy_id,ai_selected_node_id,review_result_node_id,
               selection_source,review_status,accepted_node_id,refine_from_node_id,
               refine_instruction,conversation_id,reviewed_by,reviewed_at,updated_at
           ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(fit_task_id,galaxy_id) DO UPDATE SET ai_selected_node_id=excluded.ai_selected_node_id,
           review_result_node_id=excluded.review_result_node_id,
           selection_source='ai_default',review_status='Unreviewed',accepted_node_id=NULL,
           refine_from_node_id=NULL,refine_instruction='',reviewed_by=NULL,reviewed_at=NULL,
           updated_at=excluded.updated_at""",
        (fit_task_id, galaxy_id, node_id, node_id, "ai_default", "Unreviewed", None, None, "", conversation_id, None, None, stamp),
    )


def ensure_terminal_target_review(conn, target: dict[str, Any]) -> str | None:
    """Expose a successful intermediate round after stop/failure."""

    root_id = fit_task_root_id(conn, target["fit_task_id"])
    existing = conn.execute(
        "SELECT review_result_node_id FROM fit_task_reviews WHERE fit_task_id=? AND galaxy_id=?",
        (root_id, target["galaxy_id"]),
    ).fetchone()
    if existing and existing["review_result_node_id"]:
        return str(existing["review_result_node_id"])
    node = conn.execute(
        """SELECT node_id FROM result_nodes
           WHERE fit_task_target_id=? AND fitting_status='Success' AND is_deleted=0
           ORDER BY is_final_selected DESC,round_index DESC,updated_at DESC,node_id DESC
           LIMIT 1""",
        (target["fit_task_target_id"],),
    ).fetchone()
    if not node:
        return None
    ensure_review(conn, root_id, target["galaxy_id"], node["node_id"])
    return str(node["node_id"])


def ensure_task_conversation(conn, fit_task_id: str, created_by: str = "system") -> dict[str, Any]:
    root_id = fit_task_root_id(conn, fit_task_id)
    existing = conn.execute("SELECT * FROM review_conversations WHERE fit_task_id=?", (root_id,)).fetchone()
    if existing:
        return dict(existing)
    conversation_id = uid("CONV")
    stamp = now()
    conn.execute(
        """INSERT INTO review_conversations(
               conversation_id,fit_task_id,galaxy_id,initial_node_id,status,created_by,created_at,updated_at,
               prepared_at,context_digest
           ) VALUES(?,?,'*',NULL,'active',?,?,?,NULL,NULL)""",
        (conversation_id, root_id, created_by, stamp, stamp),
    )
    return dict(conn.execute("SELECT * FROM review_conversations WHERE conversation_id=?", (conversation_id,)).fetchone())


def refresh_task_status_conn(conn, fit_task_id: str, stamp: str | None = None) -> str | None:
    states = [row["fitting_status"] for row in conn.execute(
        "SELECT fitting_status FROM fit_task_targets WHERE fit_task_id=?", (fit_task_id,)
    ).fetchall()]
    if not states:
        return None
    if any(state in {"Pending", "Running", "CancelRequested"} for state in states):
        status = "Running"
    elif all(state == "Success" for state in states):
        status = "Completed"
    elif all(state == "Cancelled" for state in states):
        status = "Cancelled"
    elif all(state == "Failed" for state in states):
        status = "Failed"
    elif any(state == "Cancelled" for state in states) and not any(state == "Failed" for state in states):
        status = "PartialCancelled"
    else:
        status = "PartialFailed"
    conn.execute(
        "UPDATE fit_tasks SET task_status=?,updated_at=? WHERE fit_task_id=?",
        (status, stamp or now(), fit_task_id),
    )
    return status


def refresh_task_status(fit_task_id: str) -> None:
    with connect() as conn:
        refresh_task_status_conn(conn, fit_task_id)


def reconcile_terminal_fit_state() -> None:
    """Repair terminal records left inconsistent by an older callback path.

    This is intentionally idempotent, so every platform restart can safely
    reconcile imported databases as well as locally interrupted deployments.
    """
    with connect() as conn:
        stamp = now()
        # A workflow-level success is authoritative.  The communication
        # service can finish while an earlier per-round callback was missed
        # (for example while the platform was restarting).  In that case the
        # selected node may still be Running and must not be reclaimed.
        conn.execute(
            """UPDATE result_nodes
               SET fitting_status='Success',is_deleted=0,is_final_selected=1,updated_at=?
               WHERE node_id IN (
                 SELECT ai_selected_node_id FROM fit_task_targets
                 WHERE fitting_status='Success' AND ai_selected_node_id IS NOT NULL
               )""",
            (stamp,),
        )
        conn.execute(
            """UPDATE fit_runs
               SET run_status='Success',completed_at=COALESCE(completed_at,?),
                   exit_code=0,error_message=NULL
               WHERE node_id IN (
                 SELECT ai_selected_node_id FROM fit_task_targets
                 WHERE fitting_status='Success' AND ai_selected_node_id IS NOT NULL
               )""",
            (stamp,),
        )
        conn.execute(
            """UPDATE fit_runs
               SET run_status=CASE
                     WHEN EXISTS(SELECT 1 FROM result_nodes n WHERE n.node_id=fit_runs.node_id AND n.fitting_status='Success') THEN 'Success'
                     ELSE 'Failed' END,
                   completed_at=COALESCE(completed_at,(
                     SELECT ftt.updated_at FROM fit_task_targets ftt WHERE ftt.fit_task_target_id=fit_runs.fit_task_target_id
                   ),?),
                   exit_code=CASE
                     WHEN EXISTS(SELECT 1 FROM result_nodes n WHERE n.node_id=fit_runs.node_id AND n.fitting_status='Success') THEN 0
                     ELSE COALESCE(exit_code,1) END
               WHERE EXISTS(
                 SELECT 1 FROM fit_task_targets ftt
                 WHERE ftt.fit_task_target_id=fit_runs.fit_task_target_id
                   AND ftt.fitting_status IN ('Success','Failed','Cancelled')
               ) AND run_status IN ('Pending','Running','CancelRequested')""",
            (stamp,),
        )
        conn.execute(
            """UPDATE result_nodes
               SET is_final_selected=CASE WHEN node_id=(
                     SELECT ftt.ai_selected_node_id FROM fit_task_targets ftt
                     WHERE ftt.fit_task_target_id=result_nodes.fit_task_target_id
                   ) THEN 1 ELSE 0 END
               WHERE EXISTS(
                 SELECT 1 FROM fit_task_targets ftt
                 WHERE ftt.fit_task_target_id=result_nodes.fit_task_target_id
                   AND ftt.fitting_status IN ('Success','Failed','Cancelled')
               )"""
        )
        terminal_targets = conn.execute(
            "SELECT * FROM fit_task_targets WHERE fitting_status IN ('Success','Failed','Cancelled')"
        ).fetchall()
        for target in terminal_targets:
            ensure_terminal_target_review(conn, dict(target))
        task_ids = [row["fit_task_id"] for row in conn.execute("SELECT fit_task_id FROM fit_tasks").fetchall()]
        for fit_task_id in task_ids:
            refresh_task_status_conn(conn, fit_task_id, stamp)


def fit_task_root_id(conn, fit_task_id: str) -> str:
    """Resolve an execution task to the stable, user-visible task group root."""

    current = fit_task_id
    seen: set[str] = set()
    while current and current not in seen:
        seen.add(current)
        row = conn.execute(
            "SELECT source_fit_task_id FROM fit_tasks WHERE fit_task_id=?",
            (current,),
        ).fetchone()
        if not row or not row["source_fit_task_id"]:
            return current
        current = row["source_fit_task_id"]
    return fit_task_id


def fit_task_group_ids(conn, fit_task_id: str) -> tuple[str, list[str]]:
    root_id = fit_task_root_id(conn, fit_task_id)
    group_ids = [root_id]
    frontier = [root_id]
    while frontier:
        children = conn.execute(
            f"SELECT fit_task_id FROM fit_tasks WHERE source_fit_task_id IN ({','.join('?' for _ in frontier)})",
            frontier,
        ).fetchall()
        frontier = [row["fit_task_id"] for row in children if row["fit_task_id"] not in group_ids]
        group_ids.extend(frontier)
    return root_id, group_ids


def latest_group_targets(conn, group_ids: list[str]) -> list[dict[str, Any]]:
    rows = conn.execute(
        f"""SELECT ftt.*,ft.created_at AS task_created_at,ft.updated_at AS task_updated_at
            FROM fit_task_targets ftt
            JOIN fit_tasks ft ON ft.fit_task_id=ftt.fit_task_id
            WHERE ftt.fit_task_id IN ({','.join('?' for _ in group_ids)})
            ORDER BY ft.created_at,ft.rowid,ftt.updated_at""",
        group_ids,
    ).fetchall()
    latest: dict[str, dict[str, Any]] = {}
    for row in rows:
        latest[row["galaxy_id"]] = dict(row)
    return list(latest.values())


def require_visible_fit_group(conn: sqlite3.Connection, root_id: str) -> None:
    if conn.execute("SELECT 1 FROM deleted_fit_tasks WHERE fit_task_id=?", (root_id,)).fetchone():
        raise HTTPException(status_code=409, detail="该拟合任务已删除，历史结果仅供查看")


def unfinished_fit_count(conn: sqlite3.Connection, group_ids: list[str]) -> int:
    return conn.execute(
        f"""SELECT COUNT(*) FROM fit_task_targets WHERE fit_task_id IN ({','.join('?' for _ in group_ids)})
            AND fitting_status NOT IN ('Cancelled','Failed','Success')""",
        group_ids,
    ).fetchone()[0]


def can_delete_fit_group(states: list[str], unfinished: int) -> bool:
    return unfinished == 0 and ("Cancelled" in states or "Failed" in states)


@app.delete("/api/fit-tasks/{fit_task_id}")
def delete_fit_task(fit_task_id: str, user: dict[str, Any] = Depends(workspace_user)) -> dict[str, str]:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute(
            "SELECT 1 FROM fit_tasks WHERE fit_task_id=? AND owner_id=?", (fit_task_id, user["user_id"]),
        ).fetchone():
            raise HTTPException(status_code=404, detail="任务不存在")
        root_id, group_ids = fit_task_group_ids(conn, fit_task_id)
        latest = latest_group_targets(conn, group_ids)
        states = [target["fitting_status"] for target in latest]
        if not can_delete_fit_group(states, unfinished_fit_count(conn, group_ids)):
            raise HTTPException(status_code=409, detail="所有执行结束后，可以删除含有失败或已停止目标的任务")
        stamp = now()
        conn.executemany(
            "INSERT OR IGNORE INTO deleted_fit_tasks VALUES (?,?,?)",
            [(task_id, user["user_id"], stamp) for task_id in group_ids],
        )
    return {"status": "success", "fit_task_id": root_id}


@app.get("/api/fit-tasks")
def list_fit_tasks(project_id: str | None = None, user: dict[str, Any] = Depends(workspace_user)) -> list[dict[str, Any]]:
    params: list[Any] = [user["user_id"]]
    project_filter = ""
    if project_id:
        owned_project(project_id, user["user_id"])
        project_filter = " AND ft.project_id=?"
        params.append(project_id)
    with connect() as conn:
        rows = conn.execute(
            f"""SELECT ft.*,p.project_name
                FROM fit_tasks ft JOIN projects p ON p.project_id=ft.project_id
                WHERE ft.owner_id=?{project_filter}
                ORDER BY ft.created_at,ft.rowid""",
            params,
        ).fetchall()
        attempts = {row["fit_task_id"]: dict(row) for row in rows}
        deleted_groups = {row[0] for row in conn.execute("SELECT fit_task_id FROM deleted_fit_tasks")}
        grouped: dict[str, list[dict[str, Any]]] = {}
        for attempt in attempts.values():
            root_id = fit_task_root_id(conn, attempt["fit_task_id"])
            if root_id in deleted_groups:
                continue
            grouped.setdefault(root_id, []).append(attempt)

        tasks: list[dict[str, Any]] = []
        for root_id, group_attempts in grouped.items():
            root = dict(attempts.get(root_id) or group_attempts[0])
            group_ids = [item["fit_task_id"] for item in group_attempts]
            latest_targets = latest_group_targets(conn, group_ids)
            states = [target["fitting_status"] for target in latest_targets]
            unfinished = unfinished_fit_count(conn, group_ids)
            if unfinished:
                group_status = "Running"
            elif states and all(state == "Success" for state in states):
                group_status = "Completed"
            elif states and all(state == "Cancelled" for state in states):
                group_status = "Cancelled"
            elif states and all(state == "Failed" for state in states):
                group_status = "Failed"
            elif any(state == "Cancelled" for state in states) and not any(state == "Failed" for state in states):
                group_status = "PartialCancelled"
            else:
                group_status = "PartialFailed"
            # A successful GALFIT round is only an intermediate result.  The
            # Agent may continue surveying or create more candidate rounds, so
            # it must not be interpreted as workflow finalization.  Keep the
            # aggregate status Running until Communication sends a terminal
            # callback; the live activity stream conveys the precise phase.
            finalizing_count = 0
            display_status = group_status
            reviews = conn.execute(
                "SELECT review_status FROM fit_task_reviews WHERE fit_task_id=?",
                (root_id,),
            ).fetchall()
            review_counts = {"Accept": 0, "Refine": 0, "Unreviewed": 0}
            for review in reviews:
                status = review["review_status"] or "Unreviewed"
                review_counts[status] = review_counts.get(status, 0) + 1
            failures = [
                {
                    "fit_task_id": target["fit_task_id"],
                    "fit_task_target_id": target["fit_task_target_id"],
                    "galaxy_id": target["galaxy_id"],
                    "error_message": target["error_message"],
                    "communication_task_id": target["communication_task_id"],
                    "target_instruction": target["target_instruction"],
                    "effective_instruction": target["effective_instruction"],
                    "instruction_mode": target["instruction_mode"],
                    "base_node_id": target["base_node_id"],
                    "updated_at": target["updated_at"],
                }
                for target in latest_targets
                if target["fitting_status"] == "Failed"
            ]
            root["workflow_mode"], root["expert_components"] = summarize_components(t["expert_components"] for t in latest_targets)
            root.update(
                {
                    "fit_task_id": root_id,
                    "task_status": group_status,
                    "display_status": display_status,
                    "finalizing_count": finalizing_count,
                    "target_count": len(latest_targets),
                    "success_count": sum(target["fitting_status"] == "Success" for target in latest_targets),
                    "failed_count": len(failures),
                    "cancelled_count": sum(target["fitting_status"] == "Cancelled" for target in latest_targets),
                    "active_count": unfinished,
                    "can_delete": can_delete_fit_group(states, unfinished),
                    "can_restart": "Cancelled" in states and not unfinished,
                    "accept_count": review_counts.get("Accept", 0),
                    "refine_count": review_counts.get("Refine", 0),
                    "unreviewed_count": review_counts.get("Unreviewed", 0),
                    "failure_details": failures,
                    "attempt_count": len(group_attempts),
                    "task_ids": [
                        {
                            "fit_task_id": item["fit_task_id"],
                            "task_status": item["task_status"],
                            "target_count": item["target_count"],
                            "created_at": item["created_at"],
                            "task_name": item["task_name"],
                            "common_instruction": item["common_instruction"],
                            "fit_max_round": item["fit_max_round"],
                            "fitting_mode": item["fitting_mode"] if item["data_type"] == "multi_band" else None,
                            "entry_source": item["entry_source"],
                            "targets": [
                                dict(target_row)
                                for target_row in conn.execute(
                                    """SELECT galaxy_id,expert_components,target_instruction,effective_instruction,
                                              instruction_mode,base_node_id,fitting_status
                                       FROM fit_task_targets
                                       WHERE fit_task_id=? ORDER BY galaxy_id""",
                                    (item["fit_task_id"],),
                                ).fetchall()
                            ],
                        }
                        for item in group_attempts
                    ],
                    "latest_activity_at": max(item["updated_at"] for item in group_attempts),
                }
            )
            tasks.append(root)
    return sorted(tasks, key=lambda item: item["latest_activity_at"], reverse=True)


def fit_execution_progress(conn: sqlite3.Connection, targets: list[dict[str, Any]]) -> None:
    """Attach progress for each target's current execution, relative to its starting node."""
    if not targets:
        return
    placeholders = ",".join("?" for _ in targets)
    rows = conn.execute(
        f"""SELECT fit_task_target_id,
                   COUNT(DISTINCT CASE WHEN is_deleted=0 AND fitting_status='Success' THEN round_index END) AS completed,
                   MAX(CASE WHEN is_deleted=0 AND fitting_status IN ('Pending','Running') THEN round_index END)
                       - MIN(round_index) + 1 AS current_round
            FROM result_nodes WHERE fit_task_target_id IN ({placeholders})
            GROUP BY fit_task_target_id""",
        [target["fit_task_target_id"] for target in targets],
    )
    progress = {row["fit_task_target_id"]: row for row in rows}
    for target in targets:
        row = progress.get(target["fit_task_target_id"])
        target["execution_completed_rounds"] = row["completed"] if row else 0
        target["execution_current_round"] = row["current_round"] if row else None


@app.get("/api/fit-tasks/{fit_task_id}")
def fit_task_detail(fit_task_id: str, user: dict[str, Any] = Depends(workspace_user),
                    compact: bool = False, focus: str | None = None) -> dict[str, Any]:
    with connect() as conn:
        requested_task = conn.execute("SELECT * FROM fit_tasks WHERE fit_task_id=? AND owner_id=?", (fit_task_id, user["user_id"])).fetchone()
        if not requested_task:
            raise HTTPException(status_code=404, detail="任务不存在")
        root_id, group_ids = fit_task_group_ids(conn, fit_task_id)
        group_deleted = bool(conn.execute(
            "SELECT 1 FROM deleted_fit_tasks WHERE fit_task_id=?", (root_id,),
        ).fetchone())
        task = conn.execute("SELECT * FROM fit_tasks WHERE fit_task_id=?", (root_id,)).fetchone() or requested_task
        conversation = ensure_task_conversation(conn, root_id, user["user_id"])
        latest_targets = latest_group_targets(conn, group_ids)
        fit_execution_progress(conn, latest_targets)
        reviews = {
            row["galaxy_id"]: dict(row)
            for row in conn.execute("SELECT * FROM fit_task_reviews WHERE fit_task_id=?", (root_id,)).fetchall()
        }
        targets_out = []
        ordered = sorted(latest_targets, key=lambda value: value["galaxy_id"])
        if compact and ordered and not any(t["galaxy_id"] == focus for t in ordered):
            focus = next((t["galaxy_id"] for t in ordered
                          if reviews.get(t["galaxy_id"], {}).get("review_result_node_id")
                          or t.get("ai_selected_node_id")), ordered[0]["galaxy_id"])
        for item in ordered:
            target = conn.execute(
                "SELECT display_name,is_deleted,source_generation,expert_components FROM galaxy_targets WHERE project_id=? AND galaxy_id=?",
                (task["project_id"], item["galaxy_id"]),
            ).fetchone()
            generation = source_generation(conn, item["source_version_id"])
            replaced = not target or target["source_generation"] != generation
            item["display_name"] = item["galaxy_id"] if replaced else target["display_name"]
            item["read_only"] = group_deleted or replaced or bool(target["is_deleted"])
            review = reviews.get(item["galaxy_id"], {})
            for key in (
                "review_result_node_id", "selection_source", "review_status", "accepted_node_id",
                "refine_from_node_id", "refine_instruction",
            ):
                item[key] = review.get(key)
            item["saved_components"] = target["expert_components"] if target and not replaced else ""
            item["conversation_id"] = conversation["conversation_id"]
            node_id = item.get("review_result_node_id") or item.get("ai_selected_node_id")
            if compact and item["galaxy_id"] != focus:
                brief = conn.execute("SELECT node_id,display_name FROM result_nodes WHERE node_id=?",
                                     (node_id,)).fetchone() if node_id else None
                item["node"] = dict(brief) if brief else None
                item["detail_pending"] = True
                targets_out.append(item)
                continue
            node_row = conn.execute("SELECT * FROM result_nodes WHERE node_id=?", (node_id,)).fetchone() if node_id else None
            item["node"] = public_node_with_instruction(conn, dict(node_row)) if node_row else None

            # The review workspace can browse every successful node without
            # changing the selected review result.  Selection is committed by
            # the explicit "set best node" action.
            node_rows = conn.execute(
                """SELECT n.* FROM result_nodes n LEFT JOIN source_versions s ON s.source_version_id=n.source_version_id
                   WHERE n.project_id=? AND n.galaxy_id=? AND n.is_deleted=0
                     AND n.fitting_status='Success' AND COALESCE(s.source_generation,1)=?
                   ORDER BY n.round_index,n.child_index,n.created_at,n.node_id""",
                (task["project_id"], item["galaxy_id"], generation),
            ).fetchall()
            item["nodes"] = []
            for node_row_item in node_rows:
                node_data = dict(node_row_item)
                node_summary = normalize_fit_summary(parse_json(node_data.get("result_summary"), {}))
                if node_summary.get("reduced_chisq") is None or (
                    node_summary.get("bic_eff") is None and node_summary.get("bic") is None
                ):
                    recover_node_output_metadata(conn, node_data["node_id"])
                    refreshed = conn.execute(
                        "SELECT * FROM result_nodes WHERE node_id=?", (node_data["node_id"],)
                    ).fetchone()
                    if refreshed:
                        node_data = dict(refreshed)
                candidate = public_node_with_instruction(conn, node_data)
                item["nodes"].append(candidate)
            decorate_node_display_ids(conn, task["project_id"], item["galaxy_id"], item["nodes"])
            if item["node"]:
                decorate_node_display_ids(conn, task["project_id"], item["galaxy_id"], [item["node"]])

            # Agent reports describe the complete fitting chain for this target,
            # rather than only the node selected for review.  Keep the files on
            # their original terminal node, but expose that node separately so
            # every reviewable history node can read the same chain report.
            placeholders = ",".join("?" for _ in group_ids)
            report_rows = conn.execute(
                f"""SELECT * FROM result_nodes
                    WHERE project_id=? AND galaxy_id=? AND fit_task_id IN ({placeholders})
                      AND is_deleted=0 AND fitting_status='Success'
                    ORDER BY round_index DESC, updated_at DESC""",
                (task["project_id"], item["galaxy_id"], *group_ids),
            ).fetchall()
            item["report_node"] = None
            fallback_report_node = None
            for report_row in report_rows:
                candidate = public_node_with_instruction(conn, dict(report_row))
                files = candidate.get("input_dir_file_list", []) + candidate.get("output_dir_file_list", [])
                has_analysis = any(
                    str(file.get("name", "")).lower().startswith("analysis_report")
                    or file.get("type") == "agent_analysis"
                    for file in files
                )
                has_working_note = any(
                    file.get("type") == "working_note"
                    or "working_note" in str(file.get("name", "")).lower()
                    for file in files
                )
                if has_working_note and fallback_report_node is None:
                    fallback_report_node = candidate
                if has_analysis:
                    item["report_node"] = candidate
                    break
            if item["report_node"] is None:
                item["report_node"] = fallback_report_node
            targets_out.append(item)
        task_out = dict(task)
        task_out["workflow_mode"], task_out["expert_components"] = summarize_components(t["expert_components"] for t in latest_targets)
        task_out["fit_task_id"] = root_id
        task_out["task_ids"] = group_ids
        task_out["conversation_id"] = conversation["conversation_id"]
        task_out["conversation_prepared_at"] = conversation.get("prepared_at")
    return {"task": task_out, "targets": targets_out}


def _activity_tool_name(payload: dict[str, Any]) -> str | None:
    """Extract a tool name without returning the model's raw conversation."""

    message = payload.get("message") if isinstance(payload, dict) else None
    content = message.get("content", []) if isinstance(message, dict) else []
    for block in content if isinstance(content, list) else []:
        if isinstance(block, dict) and block.get("type") == "tool_use":
            return str(block.get("name") or "")
    item = payload.get("item") if isinstance(payload, dict) else None
    if isinstance(item, dict):
        return str(item.get("name") or item.get("tool") or "") or None
    return None


_ACTIVITY_ABSOLUTE_PATH = re.compile(r"(?<![\w:])/(?:[^\s,;\"'<>|]+)")


def _activity_relative_path(value: str) -> str:
    """Turn a server path into a useful path relative to its task/repo root."""
    trailing = ""
    while value and value[-1] in ".:)]}":
        trailing = value[-1] + trailing
        value = value[:-1]
    parts = list(PurePosixPath(value).parts)
    relative: list[str] = []
    if "_communication_stage" in parts:
        # .../_communication_stage/{owner}/{project}/{galaxy}/{node}/...
        index = parts.index("_communication_stage") + 4
        relative = parts[index:]
    elif "oss_simulation_database" in parts:
        # .../oss_simulation_database/{owner}/{project}/{galaxy}/{node}/...
        index = parts.index("oss_simulation_database") + 4
        relative = parts[index:]
    else:
        repo_index = next(
            (index for index, part in enumerate(parts) if part.startswith("galaxy_morphology_mcp")),
            None,
        )
        if repo_index is not None:
            relative = parts[repo_index + 1 :]
        elif parts:
            # Unknown absolute paths still must not disclose the host layout.
            relative = parts[-3:]
    return ("/".join(relative) or ".") + trailing


def _activity_hide_absolute_paths(text: str) -> str:
    return _ACTIVITY_ABSOLUTE_PATH.sub(lambda match: _activity_relative_path(match.group(0)), text)


def _activity_text(value: Any, limit: int = 360) -> str:
    """Return a compact, single-line activity detail safe for the progress UI."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = _activity_hide_absolute_paths(text)
    # Do not accidentally echo credentials when a command or provider response
    # is summarized in the live activity feed.
    text = re.sub(
        r"(?i)(api[_-]?key|authorization|token|secret|password)(\s*[:=]\s*)([^\s,;]+)",
        r"\1\2***",
        text,
    )
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _activity_tool_detail(tool: str, payload: dict[str, Any]) -> tuple[str, str, str]:
    """Describe one tool call while keeping verbose prompts out of the feed."""
    message = payload.get("message") if isinstance(payload, dict) else None
    content = message.get("content", []) if isinstance(message, dict) else []
    block = next(
        (
            item
            for item in content if isinstance(content, list)
            if isinstance(item, dict) and item.get("type") == "tool_use"
        ),
        {},
    )
    args = block.get("input") if isinstance(block.get("input"), dict) else {}
    lower = tool.lower()
    stage, label = "running", f"调用工具：{tool}"
    if "run_galfit" in lower:
        fitter = "GalfitS" if "run_galfits" in lower else "GALFIT"
        stage, label = "fitting", f"正在运行 {fitter}"
        if "run_galfits_image_sed_fitting" in lower:
            label += " · Image-SED 联合拟合"
        elif "run_galfits_sed_fitting" in lower:
            label += " · SED 拟合"
    elif "component_analysis" in lower:
        stage, label = "analyzing", "正在分析模型成分与残差"
    elif "bar_recognition" in lower or "detect_bar" in lower:
        stage, label = "analyzing", "正在识别棒结构"
    elif "fourier" in lower or "lopsided" in lower:
        stage, label = "analyzing", "正在检查偏心与 Fourier 成分"
    elif "re_arcsec2pix" in lower:
        stage, label = "analyzing", "正在校验图像尺度"
    elif any(word in lower for word in ("verifier", "verify", "audit")):
        stage, label = "auditing", "正在进行最佳结果审计"
    elif lower in {"read", "glob", "grep"}:
        stage, label = "reading", {"read": "正在读取文件", "glob": "正在查找文件", "grep": "正在检索拟合资料"}[lower]
    elif lower == "write":
        stage, label = "reporting", "正在写入文件"
    elif lower == "edit":
        stage, label = "reporting", "正在更新文件"
    elif lower == "bash":
        stage, label = "running", "正在执行辅助命令"
    elif lower.startswith("task"):
        stage, label = "planning", "正在更新工作步骤"

    detail = ""
    for key in ("file_path", "config_file", "image_file", "fits_file", "summary_file", "pattern"):
        if args.get(key):
            detail = f"{key}: {_activity_text(args[key], 260)}"
            break
    if not detail and lower == "bash":
        detail = _activity_text(args.get("description") or args.get("command"), 260)
    if not detail and lower.startswith("task"):
        fields = [f"{key}={args[key]}" for key in ("taskId", "status", "subject") if args.get(key) is not None]
        detail = _activity_text(" · ".join(fields), 260)
    return stage, label, detail


def _activity_result_detail(payload: dict[str, Any], result: dict[str, Any]) -> str:
    """Summarize a tool result without exposing arbitrary file/API contents."""
    meta = payload.get("tool_use_result") if isinstance(payload, dict) else None
    if isinstance(meta, dict):
        file_info = meta.get("file") if isinstance(meta.get("file"), dict) else {}
        if file_info.get("filePath"):
            return f"file: {_activity_text(file_info['filePath'], 300)}"
        fields = []
        for key in ("status", "success", "taskId", "updatedFields"):
            if meta.get(key) is not None:
                fields.append(f"{key}={_activity_text(meta[key], 120)}")
        if fields:
            return " · ".join(fields)
    content = result.get("content")
    if isinstance(content, str):
        stripped = content.strip()
        if stripped.startswith("{"):
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                fields = []
                for key in ("status", "message", "round_id", "best_round_judge"):
                    if parsed.get(key):
                        fields.append(f"{key}: {_activity_text(parsed[key], 220)}")
                if fields:
                    return " · ".join(fields)[:360]
        safe_prefixes = ("File created", "The file ", "Updated task", "ready:", "done")
        if stripped.startswith(safe_prefixes):
            return _activity_text(stripped, 360)
    return "结果已返回；详细内容已写入对应日志或结果文件"


def _activity_from_event(event: dict[str, Any]) -> dict[str, Any] | None:
    """Map every Communication event to a safe, readable SSE activity item."""

    event_type = str(event.get("type") or "")
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    label = ""
    detail = ""
    stage = "running"
    source = "Communication"
    if event_type == "workflow.queued":
        stage, label = "queued", "目标已进入拟合队列"
    elif event_type == "workflow.resumed":
        stage, label = "queued", "服务重启后已恢复排队任务"
    elif event_type in {"local_platform.staged", "workflow.starting"}:
        stage, label = "preparing", "正在准备图像与配置文件"
        workflow = payload.get("workflow_file")
        if isinstance(workflow, str) and re.fullmatch(r"workflow_galfits?(_s1)?[.]md", workflow):
            detail = ("专家模式" if workflow.endswith("_s1.md") else "普通模式") + " · " + workflow
    elif event_type == "workflow.started":
        stage, label = "running", "拟合流程已启动"
    elif event_type == "fit_round_finished":
        fitter = "GalfitS" if str(payload.get("fitter") or "").casefold() == "galfits" else "GALFIT"
        stage, label = "fitting", f"{fitter} 拟合轮次已完成"
        if payload.get("round_index"):
            detail = f"第 {payload['round_index']} 轮结果已生成"
    elif event_type == "local_platform.files_copied":
        stage, label = "saving", "正在保存拟合结果"
        if payload.get("round_index"):
            detail = f"第 {payload['round_index']} 轮文件已写入结果节点"
    elif event_type == "local_platform.final_artifacts_copied":
        stage, label = "saving", "最终结果文件已整理"
    elif event_type == "workflow.succeeded":
        stage, label = "completed", "拟合流程已完成"
    elif event_type == "workflow.cancellation_requested":
        # The Agent/MCP process can still emit its interrupted tool result
        # before Communication records workflow.cancelled.  Do not terminate
        # the SSE proxy on the request event or the real terminal event can be
        # missed and the UI may remain on "tool returned an error".
        stage, label = "stopping", "正在停止拟合"
    elif event_type == "workflow.cancelled":
        stage, label = "cancelled", "拟合已停止"
    elif event_type == "workflow.failed":
        stage, label = "failed", "拟合执行失败"
        detail = str(payload.get("error") or "请查看该目标的失败详情")[:300]
    elif event_type == "claude.system":
        source = "Agent"
        subtype = str(payload.get("subtype") or "")
        if subtype == "init":
            stage, label = "preparing", "Agent 会话已初始化"
            mcp_servers = [
                str(item.get("name"))
                for item in payload.get("mcp_servers", [])
                if isinstance(item, dict) and item.get("name")
            ]
            detail = _activity_text(
                f"model={payload.get('model') or '—'} · MCP={', '.join(mcp_servers) or '—'}"
            )
        elif subtype == "task_started":
            stage, label = "running", "辅助任务已启动"
            detail = _activity_text(payload.get("description") or payload.get("task_type") or "")
        elif subtype == "task_updated":
            patch = payload.get("patch") if isinstance(payload.get("patch"), dict) else {}
            status = str(patch.get("status") or "")
            stage, label = "running", "辅助任务状态已更新"
            detail = _activity_text(f"status={status}" if status else "")
        elif subtype == "task_notification":
            status = str(payload.get("status") or "")
            stage = "failed" if status == "failed" else "running"
            label = "辅助任务执行失败" if status == "failed" else "辅助任务已结束"
            detail = _activity_text(payload.get("summary") or (f"status={status}" if status else ""))
        else:
            stage, label = "running", f"Agent 系统事件：{subtype or 'unknown'}"
    elif event_type in {"claude.assistant", "codex.item.completed"}:
        source = "Agent"
        tool = (_activity_tool_name(payload) or "").lower()
        if tool:
            stage, label, detail = _activity_tool_detail(tool, payload)
        else:
            message = payload.get("message") if isinstance(payload, dict) else None
            blocks = message.get("content", []) if isinstance(message, dict) else []
            visible_text = " ".join(
                str(block.get("text") or "")
                for block in blocks if isinstance(block, dict) and block.get("type") == "text"
            )
            if visible_text:
                stage, label = "planning", "AI 阶段说明"
                detail = _activity_text(visible_text)
            else:
                stage, label = "planning", "AI 正在规划下一步"
    elif event_type == "claude.user":
        source = "Tool"
        stage, label = "running", "工具已返回结果"
        message = payload.get("message") if isinstance(payload, dict) else None
        blocks = message.get("content", []) if isinstance(message, dict) else []
        results = [block for block in blocks if isinstance(block, dict) and block.get("type") == "tool_result"]
        if results:
            is_error = any(bool(block.get("is_error")) for block in results)
            stage, label = ("failed", "工具返回错误") if is_error else ("running", "工具执行完成")
            detail = _activity_result_detail(payload, results[0])
    elif event_type.startswith("claude.") or event_type.startswith("codex."):
        source = "Agent"
        stage, label = "running", f"Agent 事件：{event_type.split('.', 1)[1]}"
    elif event_type == "direct_fit.started":
        source = "GalfitS" if payload.get("data_type") == "multi_band" else "GALFIT"
        stage, label = "fitting", f"{source} 拟合已启动"
    elif event_type == "direct_fit.stderr":
        source = "拟合程序"
        stage, label = "fitting", "拟合程序诊断"
        message = _activity_text(payload.get("text"))
        if message.startswith(("WARNING:", "the RADECSYS keyword is deprecated")):
            label, detail = "拟合程序警告", message
    elif event_type == "direct_fit.stdout":
        source = "拟合程序"
        stage, label = "fitting", "拟合程序输出"
    elif event_type == "direct_fit.result":
        source = "拟合程序"
        stage, label = "fitting", "拟合程序已返回结果"
    else:
        stage, label = "running", f"系统事件：{event_type or 'unknown'}"
        detail = _activity_text(payload.get("message") or payload.get("status") or "")
    return {
        "sequence": int(event.get("sequence") or 0),
        "created_at": event.get("created_at"),
        "stage": stage,
        "label": label,
        "detail": detail,
        "event_type": event_type,
        "source": source,
    }


@app.get("/api/fit-tasks/{fit_task_id}/targets/{galaxy_id}/activity")
def fit_target_activity(
    fit_task_id: str,
    galaxy_id: str,
    after: int = 0,
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, Any]:
    """Return normalized progress events for the latest execution of one target."""

    with connect() as conn:
        requested = conn.execute(
            "SELECT fit_task_id FROM fit_tasks WHERE fit_task_id=? AND owner_id=?",
            (fit_task_id, user["user_id"]),
        ).fetchone()
        if not requested:
            raise HTTPException(status_code=404, detail="拟合任务不存在")
        _root_id, group_ids = fit_task_group_ids(conn, fit_task_id)
        target = next(
            (item for item in latest_group_targets(conn, group_ids) if item["galaxy_id"] == galaxy_id),
            None,
        )
    if not target:
        raise HTTPException(status_code=404, detail="拟合目标不存在")
    external_task_id = target.get("communication_task_id")
    if not external_task_id:
        return {
            "communication_task_id": None,
            "next_offset": 0,
            "fitting_status": target["fitting_status"],
            "events": [],
        }
    try:
        raw = get_json(
            f"{COMMUNICATION_SERVICE_URL}/api/galfit-workflows/{quote(external_task_id, safe='')}/events?after={max(0, after)}"
        )
        events = [mapped for event in raw.get("events", []) if (mapped := _activity_from_event(event))]
        return {
            "communication_task_id": external_task_id,
            "next_offset": int(raw.get("next_offset") or after),
            "fitting_status": target["fitting_status"],
            "events": events[-500:],
        }
    except RuntimeError as exc:
        # The task detail must remain usable while the execution service is
        # restarting.  Surface a concise availability message, never raw logs.
        return {
            "communication_task_id": external_task_id,
            "next_offset": after,
            "fitting_status": target["fitting_status"],
            "events": [],
            "service_error": f"暂时无法读取实时操作：{str(exc)[:180]}",
        }


def _owned_latest_fit_target(fit_task_id: str, galaxy_id: str, owner_id: str) -> dict[str, Any]:
    """Resolve the latest retry of a target while enforcing task ownership."""
    with connect() as conn:
        requested = conn.execute(
            "SELECT fit_task_id FROM fit_tasks WHERE fit_task_id=? AND owner_id=?",
            (fit_task_id, owner_id),
        ).fetchone()
        if not requested:
            raise HTTPException(status_code=404, detail="拟合任务不存在")
        _root_id, group_ids = fit_task_group_ids(conn, fit_task_id)
        target = next(
            (item for item in latest_group_targets(conn, group_ids) if item["galaxy_id"] == galaxy_id),
            None,
        )
    if not target:
        raise HTTPException(status_code=404, detail="拟合目标不存在")
    return target


def finalize_external_workflow_failure(external_task_id: str, error: str) -> None:
    """Use an explicit Communication terminal event as a callback fallback."""

    with connect() as conn:
        target = conn.execute(
            "SELECT * FROM fit_task_targets WHERE communication_task_id=?",
            (external_task_id,),
        ).fetchone()
        if not target or target["fitting_status"] not in ACTIVE_FIT_STATES:
            return
        stamp = now()
        message = (error or "Communication workflow failed")[:2000]
        conn.execute(
            """UPDATE fit_task_targets
               SET fitting_status='Failed',error_message=?,updated_at=?
               WHERE fit_task_target_id=?""",
            (message, stamp, target["fit_task_target_id"]),
        )
        conn.execute(
            """UPDATE result_nodes
               SET fitting_status='Failed',is_deleted=1,updated_at=?
               WHERE fit_task_target_id=? AND fitting_status!='Success'""",
            (stamp, target["fit_task_target_id"]),
        )
        conn.execute(
            """UPDATE fit_runs SET run_status='Failed',completed_at=?,exit_code=1,error_message=?
               WHERE fit_task_target_id=? AND run_status IN ('Pending','Running','CancelRequested')""",
            (stamp, message, target["fit_task_target_id"]),
        )
        ensure_terminal_target_review(conn, dict(target))
        refresh_task_status_conn(conn, target["fit_task_id"], stamp)


def _sse(event: str, payload: dict[str, Any], event_id: int | str | None = None) -> str:
    lines = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append(f"data: {json.dumps(payload, ensure_ascii=False)}")
    return "\n".join(lines) + "\n\n"


@app.get("/api/fit-tasks/{fit_task_id}/targets/{galaxy_id}/activity/stream")
async def stream_fit_target_activity(
    fit_task_id: str,
    galaxy_id: str,
    request: Request,
    after: int = 0,
    user: dict[str, Any] = Depends(workspace_user),
) -> StreamingResponse:
    """Proxy Communication Service SSE as stable, user-facing activity events."""
    _owned_latest_fit_target(fit_task_id, galaxy_id, user["user_id"])

    async def generate():
        cursor = max(0, after)
        current_external_id: str | None = None
        last_heartbeat = time.monotonic()
        while not await request.is_disconnected():
            target = _owned_latest_fit_target(fit_task_id, galaxy_id, user["user_id"])
            external_id = target.get("communication_task_id")
            if not external_id:
                yield _sse("snapshot", {
                    "communication_task_id": None,
                    "fitting_status": target.get("fitting_status"),
                    "next_offset": 0,
                })
                await asyncio.sleep(0.75)
                continue
            if current_external_id != external_id:
                cursor = 0
                current_external_id = external_id
                yield _sse("reset", {
                    "communication_task_id": external_id,
                    "fitting_status": target.get("fitting_status"),
                    "next_offset": 0,
                })

            upstream = None
            try:
                upstream_url = (
                    f"{COMMUNICATION_SERVICE_URL}/api/galfit-workflows/"
                    f"{quote(external_id, safe='')}/events/stream?after={cursor}"
                )
                upstream = await asyncio.to_thread(urlopen, upstream_url, None, 20)
                block: dict[str, str] = {}
                while not await request.is_disconnected():
                    raw_line = await asyncio.to_thread(upstream.readline)
                    if not raw_line:
                        break
                    line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                    if not line:
                        if "data" in block:
                            try:
                                raw_event = json.loads(block["data"])
                                cursor = int(raw_event.get("sequence") or block.get("id") or cursor)
                                mapped = _activity_from_event(raw_event)
                                if mapped:
                                    payload = {
                                        **mapped,
                                        "communication_task_id": external_id,
                                        "fitting_status": target.get("fitting_status"),
                                    }
                                    yield _sse("activity", payload, cursor)
                                    # A tool_result with is_error=true is a
                                    # recoverable step-level failure.  The
                                    # Agent may retry, choose another tool or
                                    # continue the workflow, so only explicit
                                    # workflow terminal events may close the
                                    # browser SSE stream.
                                    if str(raw_event.get("type") or "") in {
                                        "workflow.succeeded",
                                        "workflow.failed",
                                        "workflow.cancelled",
                                    }:
                                        if str(raw_event.get("type") or "") == "workflow.failed":
                                            await asyncio.to_thread(
                                                finalize_external_workflow_failure,
                                                external_id,
                                                str(raw_event.get("payload", {}).get("error") or "Communication workflow failed"),
                                            )
                                        yield _sse("terminal", payload, cursor)
                            except (ValueError, TypeError, json.JSONDecodeError):
                                pass
                        block = {}
                        continue
                    if line.startswith(":"):
                        if time.monotonic() - last_heartbeat >= 10:
                            last_heartbeat = time.monotonic()
                            yield ": heartbeat\n\n"
                        continue
                    key, separator, value = line.partition(":")
                    if separator:
                        block[key] = value.lstrip()
            except (HTTPError, URLError, TimeoutError, OSError) as exc:
                yield _sse("service_error", {"message": f"实时连接暂时中断：{str(exc)[:180]}"})
                await asyncio.sleep(1.5)
            finally:
                if upstream is not None:
                    await asyncio.to_thread(upstream.close)

            latest = _owned_latest_fit_target(fit_task_id, galaxy_id, user["user_id"])
            if latest.get("communication_task_id") == external_id and latest.get("fitting_status") in {
                "Success", "Failed", "Cancelled"
            }:
                return
            await asyncio.sleep(0.5)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@app.get("/api/fit-tasks/{fit_task_id}/status/stream")
async def stream_fit_task_status(
    fit_task_id: str,
    request: Request,
    user: dict[str, Any] = Depends(workspace_user),
) -> StreamingResponse:
    """Push changes to target/task states used by the unified review page."""
    with connect() as conn:
        requested = conn.execute(
            "SELECT fit_task_id FROM fit_tasks WHERE fit_task_id=? AND owner_id=?",
            (fit_task_id, user["user_id"]),
        ).fetchone()
        if not requested:
            raise HTTPException(status_code=404, detail="拟合任务不存在")

    async def generate():
        previous = ""
        heartbeat_at = time.monotonic()
        while not await request.is_disconnected():
            with connect() as conn:
                root_id, group_ids = fit_task_group_ids(conn, fit_task_id)
                placeholders = ",".join("?" for _ in group_ids)
                task_rows = conn.execute(
                    f"SELECT fit_task_id,task_status,updated_at FROM fit_tasks WHERE fit_task_id IN ({placeholders})",
                    group_ids,
                ).fetchall()
                targets = latest_group_targets(conn, group_ids)
                fit_execution_progress(conn, targets)
            payload = {
                "fit_task_id": root_id,
                "tasks": [dict(row) for row in task_rows],
                "targets": [
                    {
                        "galaxy_id": item["galaxy_id"],
                        "fitting_status": item.get("fitting_status"),
                        "communication_task_id": item.get("communication_task_id"),
                        "execution_completed_rounds": item["execution_completed_rounds"],
                        "execution_current_round": item["execution_current_round"],
                        "updated_at": item.get("updated_at"),
                    }
                    for item in targets
                ],
            }
            revision = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
            if revision != previous:
                previous = revision
                yield _sse("status", {**payload, "revision": revision})
            elif time.monotonic() - heartbeat_at >= 10:
                heartbeat_at = time.monotonic()
                yield ": heartbeat\n\n"
            await asyncio.sleep(0.75)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@app.get("/api/live/fit-status/stream")
async def stream_user_fit_status(
    request: Request,
    user: dict[str, Any] = Depends(workspace_user),
) -> StreamingResponse:
    """Notify data/task lists when any fit owned by this user changes."""

    async def generate():
        previous = ""
        heartbeat_at = time.monotonic()
        while not await request.is_disconnected():
            with connect() as conn:
                task_rows = conn.execute(
                    """SELECT ft.fit_task_id,ft.task_status,ft.updated_at,d.deleted_at
                       FROM fit_tasks ft LEFT JOIN deleted_fit_tasks d ON d.fit_task_id=ft.fit_task_id
                       WHERE ft.owner_id=? ORDER BY ft.fit_task_id""",
                    (user["user_id"],),
                ).fetchall()
                target_rows = conn.execute(
                    """SELECT ftt.fit_task_id,ftt.galaxy_id,ftt.fitting_status,ftt.updated_at
                       FROM fit_task_targets ftt
                       JOIN fit_tasks ft ON ft.fit_task_id=ftt.fit_task_id
                       WHERE ft.owner_id=? ORDER BY ftt.fit_task_id,ftt.galaxy_id""",
                    (user["user_id"],),
                ).fetchall()
            snapshot = {"tasks": [dict(row) for row in task_rows], "targets": [dict(row) for row in target_rows]}
            revision = hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
            if revision != previous:
                previous = revision
                yield _sse("status", {"revision": revision})
            elif time.monotonic() - heartbeat_at >= 10:
                heartbeat_at = time.monotonic()
                yield ": heartbeat\n\n"
            await asyncio.sleep(0.75)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


class StopTargetRef(BaseModel):
    fit_task_id: str
    galaxy_id: str


class StopTargetsIn(BaseModel):
    targets: list[StopTargetRef] = Field(min_length=1)


def owned_active_target(conn, fit_task_id: str, galaxy_id: str, owner_id: str) -> dict[str, Any]:
    requested = conn.execute(
        "SELECT fit_task_id FROM fit_tasks WHERE fit_task_id=? AND owner_id=?",
        (fit_task_id, owner_id),
    ).fetchone()
    if not requested:
        raise HTTPException(status_code=404, detail="拟合任务不存在")
    _root_id, group_ids = fit_task_group_ids(conn, fit_task_id)
    matches = [target for target in latest_group_targets(conn, group_ids) if target["galaxy_id"] == galaxy_id]
    if not matches:
        raise HTTPException(status_code=404, detail="任务中不存在该星系")
    return matches[0]


@app.post("/api/fit-tasks/{fit_task_id}/targets/{galaxy_id}/stop")
def stop_one_fit_target(
    fit_task_id: str,
    galaxy_id: str,
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, Any]:
    with connect() as conn:
        target = owned_active_target(conn, fit_task_id, galaxy_id, user["user_id"])
    return {**stop_fit_target(target["fit_task_target_id"]), "galaxy_id": galaxy_id}


@app.post("/api/fit-tasks/{fit_task_id}/stop")
def stop_fit_task(
    fit_task_id: str,
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, Any]:
    with connect() as conn:
        requested = conn.execute(
            "SELECT fit_task_id FROM fit_tasks WHERE fit_task_id=? AND owner_id=?",
            (fit_task_id, user["user_id"]),
        ).fetchone()
        if not requested:
            raise HTTPException(status_code=404, detail="拟合任务不存在")
        _root_id, group_ids = fit_task_group_ids(conn, fit_task_id)
        targets = conn.execute(
            f"""SELECT galaxy_id,fit_task_target_id FROM fit_task_targets
                WHERE fit_task_id IN ({','.join('?' for _ in group_ids)})
                AND fitting_status IN ('Pending','Running','CancelRequested')""",
            group_ids,
        ).fetchall()
    if not targets:
        raise HTTPException(status_code=409, detail="该任务没有正在运行或等待中的目标")
    results = []
    errors = []
    for target in targets:
        try:
            results.append({"galaxy_id": target["galaxy_id"], **stop_fit_target(target["fit_task_target_id"])})
        except HTTPException as exc:
            errors.append({"galaxy_id": target["galaxy_id"], "detail": exc.detail})
    return {"status": "success" if not errors else "partial", "stopped": results, "errors": errors}


@app.post("/api/fit-targets/stop")
def stop_selected_fit_targets(
    body: StopTargetsIn,
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, Any]:
    resolved: list[dict[str, Any]] = []
    seen: set[str] = set()
    with connect() as conn:
        for ref in body.targets:
            target = owned_active_target(conn, ref.fit_task_id, ref.galaxy_id, user["user_id"])
            if target["fit_task_target_id"] not in seen:
                seen.add(target["fit_task_target_id"])
                resolved.append(target)
    results = []
    errors = []
    for target in resolved:
        try:
            results.append({"galaxy_id": target["galaxy_id"], **stop_fit_target(target["fit_task_target_id"])})
        except HTTPException as exc:
            errors.append({"galaxy_id": target["galaxy_id"], "detail": exc.detail})
    return {"status": "success" if not errors else "partial", "stopped": results, "errors": errors}


@app.post("/api/fit-tasks/{fit_task_id}/retry-failed")
def retry_failed_fit_task(
    fit_task_id: str,
    background: BackgroundTasks,
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, Any]:
    return restart_fit_targets(fit_task_id, background, user)


@app.post("/api/fit-tasks/{fit_task_id}/restart")
def restart_stopped_fit_task(
    fit_task_id: str,
    background: BackgroundTasks,
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, Any]:
    return restart_fit_targets(fit_task_id, background, user, stopped=True)


def restart_fit_targets(
    fit_task_id: str, background: BackgroundTasks, user: dict[str, Any], *, stopped: bool = False,
) -> dict[str, Any]:
    new_task_id = uid("TASK")
    stamp = now()
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        requested = conn.execute(
            "SELECT * FROM fit_tasks WHERE fit_task_id=? AND owner_id=?",
            (fit_task_id, user["user_id"]),
        ).fetchone()
        if not requested:
            raise HTTPException(status_code=404, detail="任务不存在")
        root_id, group_ids = fit_task_group_ids(conn, fit_task_id)
        require_visible_fit_group(conn, root_id)
        original = conn.execute("SELECT * FROM fit_tasks WHERE fit_task_id=?", (root_id,)).fetchone() or requested
        if stopped and unfinished_fit_count(conn, group_ids):
            raise HTTPException(status_code=409, detail="请等待当前执行全部结束，再重新开始")
        target_status = "Cancelled" if stopped else "Failed"
        restart_targets = [
            target for target in latest_group_targets(conn, group_ids)
            if target["fitting_status"] == target_status
        ]
        if not restart_targets:
            detail = "该任务没有可重新开始的已停止目标" if stopped else "该任务没有可重新拟合的失败目标"
            raise HTTPException(status_code=409, detail=detail)
        original_targets = {
            row["galaxy_id"]: dict(row) for row in conn.execute(
                "SELECT * FROM fit_task_targets WHERE fit_task_id=?", (root_id,),
            )
        } if stopped else {}
        if stopped:
            restart_targets = [original_targets.get(target["galaxy_id"], target) for target in restart_targets]
        for target in restart_targets:
            require_current_source(conn, original["project_id"], target["galaxy_id"], target["source_version_id"])
        project = owned_project(original["project_id"], user["user_id"])
        retry_index = len(group_ids)
        attempt_label = "重新开始" if stopped else "失败重试"
        conn.execute(
            INSERT_FIT_TASK,
            (
                new_task_id,
                original["project_id"],
                user["user_id"],
                f"{original['task_name']}（{attempt_label} {retry_index}）",
                "batch" if len(restart_targets) > 1 else "single",
                "restart_stopped" if stopped else "retry_failed",
                root_id,
                original["note"],
                original["common_instruction"],
                original["fitting_mode"],
                original["data_type"],
                original["fit_max_round"],
                "Submitted",
                len(restart_targets),
                stamp, stamp, stamp, *summarize_components(t["expert_components"] for t in restart_targets),
            ),
        )
        task = row_dict(conn.execute("SELECT * FROM fit_tasks WHERE fit_task_id=?", (new_task_id,)).fetchone()) or {}
        for target in restart_targets:
            # Retrying a normal task starts from source again.  Only a failed
            # Refine execution (instruction_mode=replace) keeps its explicitly
            # selected historical base node.
            retry_base_node_id = (
                target["base_node_id"] if not stopped and target["instruction_mode"] == "replace" else None
            )
            target_record_id = uid("TASKTARGET")
            conn.execute(
                INSERT_FIT_TARGET,
                (
                    target_record_id,
                    new_task_id,
                    target["galaxy_id"],
                    retry_base_node_id,
                    target["source_version_id"],
                    target["target_instruction"],
                    target["effective_instruction"],
                    "append" if stopped else target["instruction_mode"],
                    "Pending", None, None, None, stamp, stamp,
                    target["expert_components"],
                ),
            )
            task_target = row_dict(
                conn.execute("SELECT * FROM fit_task_targets WHERE fit_task_target_id=?", (target_record_id,)).fetchone()
            ) or {}
            previous_node = conn.execute(
                "SELECT fit_type FROM result_nodes WHERE fit_task_target_id=? ORDER BY created_at DESC LIMIT 1",
                (target["fit_task_target_id"],),
            ).fetchone()
            create_node(
                conn, task=task, task_target=task_target, project=project, user=user,
                parent_node_id=retry_base_node_id,
                fit_type=previous_node["fit_type"] if previous_node and original["data_type"] != "multi_band" else "AI",
                seed_from_result=True,
            )
    background.add_task(execute_fit_task, new_task_id)
    return {
        "status": "success",
        "fit_task_id": new_task_id,
        "source_fit_task_id": root_id,
        "task_group_id": root_id,
        "target_count": len(restart_targets),
    }


class ReviewNodeIn(BaseModel):
    node_id: str


class RefitReviewIn(BaseModel):
    target_components: dict[str, str] | None = None
    galaxy_ids: list[str] | None = None
    refine_instructions: dict[str, str] | None = None
    base_node_ids: dict[str, str] | None = None


def review_refit_instruction(
    conn, conversation_id: str, galaxy_id: str, base_node_id: str | None,
    explicit_instruction: str = "",
) -> str:
    rows = conn.execute(
        """SELECT role,content,created_at FROM review_messages
           WHERE conversation_id=? AND (galaxy_id=? OR galaxy_id IS NULL OR galaxy_id='')
           ORDER BY created_at DESC,message_id DESC LIMIT 30""",
        (conversation_id, galaxy_id),
    ).fetchall()
    transcript = "\n".join(
        f"{'用户' if row['role'] == 'user' else 'AI'}：{row['content']}"
        for row in reversed(rows)
    )
    if not transcript:
        transcript = "用户已将当前结果标记为 Refine，请检查残差与模型结构并继续优化。"
    explicit_section = (
        f"\n\n用户本轮明确修改要求（优先执行）：\n{explicit_instruction.strip()}"
        if explicit_instruction.strip() else ""
    )
    start_text = (
        f"以结果节点 {base_node_id} 为起点，继承其 feedme 与约束文件"
        if base_node_id else "从当前源数据重新开始，不继承任何历史结果节点"
    )
    return (
        f"这是批量审核后的 Refine 重新拟合。{start_text}。"
        "请从以下审核对话中提取明确修改要求，生成合适的下一版 "
        "feedme，并使用 galaxy-morphology MCP 自主迭代；平台不限制拟合轮数，达到可靠结果后自行停止。\n\n"
        f"审核对话（当前星系 {galaxy_id}）：\n{transcript}{explicit_section}"
    )


@app.post("/api/fit-tasks/{fit_task_id}/refit")
def refit_review_targets(
    fit_task_id: str,
    body: RefitReviewIn,
    background: BackgroundTasks,
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, Any]:
    """Append one Refine execution attempt under the existing root Fit Task."""
    new_task_id = uid("TASK")
    stamp = now()
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        requested = conn.execute(
            "SELECT * FROM fit_tasks WHERE fit_task_id=? AND owner_id=?",
            (fit_task_id, user["user_id"]),
        ).fetchone()
        if not requested:
            raise HTTPException(status_code=404, detail="任务不存在")
        root_id, group_ids = fit_task_group_ids(conn, fit_task_id)
        require_visible_fit_group(conn, root_id)
        root = conn.execute("SELECT * FROM fit_tasks WHERE fit_task_id=?", (root_id,)).fetchone() or requested
        project = owned_project(root["project_id"], user["user_id"])
        requested_ids = set(body.galaxy_ids or [])
        reviews = [
            dict(row) for row in conn.execute(
                "SELECT * FROM fit_task_reviews WHERE fit_task_id=? AND review_status='Refine'",
                (root_id,),
            ).fetchall()
            if not requested_ids or row["galaxy_id"] in requested_ids
        ]
        if requested_ids:
            missing = requested_ids - {item["galaxy_id"] for item in reviews}
            if missing:
                raise HTTPException(
                    status_code=409,
                    detail=f"以下目标当前不是 Refine：{', '.join(sorted(missing))}",
                )
        if not reviews:
            raise HTTPException(status_code=409, detail="当前任务没有可重新拟合的 Refine 目标")
        placeholders = ",".join("?" for _ in group_ids)
        latest_by_id = {item["galaxy_id"]: item for item in latest_group_targets(conn, group_ids)}
        for review in reviews:
            require_current_source(
                conn, root["project_id"], review["galaxy_id"], latest_by_id.get(review["galaxy_id"], {}).get("source_version_id"),
            )
            active = conn.execute(
                f"""SELECT 1 FROM fit_task_targets
                    WHERE fit_task_id IN ({placeholders}) AND galaxy_id=?
                      AND fitting_status IN ('Pending','Running') LIMIT 1""",
                (*group_ids, review["galaxy_id"]),
            ).fetchone()
            if active:
                raise HTTPException(
                    status_code=409,
                    detail=f"{review['galaxy_id']} 已有正在执行的重新拟合",
                )
        selected_ids = {review["galaxy_id"] for review in reviews}
        if body.target_components is not None and set(body.target_components) != selected_ids:
            raise HTTPException(422, "请为每个审核目标确认拟合模式")
        components_by_id = {
            key: (body.target_components[key].strip() if body.target_components is not None
                  else latest_by_id[key]["expert_components"]) for key in selected_ids
        }
        attempt_index = len(group_ids)
        conn.execute(
            INSERT_FIT_TASK,
            (
                new_task_id, root["project_id"], user["user_id"],
                f"{root['task_name']}（审核重拟合 {attempt_index}）",
                "batch" if len(reviews) > 1 else "single", "review_refine", root_id,
                root["note"], "审核对话驱动的 Refine 重新拟合", root["fitting_mode"],
                root["data_type"], 0, "Submitted", len(reviews), stamp, stamp, stamp,
                *summarize_components(components_by_id.values()),
            ),
        )
        task = row_dict(conn.execute("SELECT * FROM fit_tasks WHERE fit_task_id=?", (new_task_id,)).fetchone()) or {}
        for review in reviews:
            requested_base = (body.base_node_ids or {}).get(review["galaxy_id"])
            base_node_id = (
                None if requested_base == "__source__"
                else requested_base or review["refine_from_node_id"] or review["review_result_node_id"]
            )
            reference_node_id = base_node_id or review["review_result_node_id"]
            base_node = conn.execute(
                "SELECT * FROM result_nodes WHERE node_id=? AND project_id=? AND galaxy_id=? AND fitting_status='Success'",
                (reference_node_id, root["project_id"], review["galaxy_id"]),
            ).fetchone()
            if not base_node:
                raise HTTPException(status_code=409, detail=f"{review['galaxy_id']} 的 Refine 参考节点不存在")
            fit_type = "AI" if root["data_type"] == "multi_band" or body.target_components is not None else base_node["fit_type"]
            require_current_source(conn, root["project_id"], review["galaxy_id"], base_node["source_version_id"])
            requested_instruction = (
                (body.refine_instructions or {}).get(review["galaxy_id"], "")
                or review.get("refine_instruction", "")
            )
            if fit_type == "human":
                instruction = requested_instruction.strip()
            else:
                instruction = review_refit_instruction(
                    conn, review["conversation_id"], review["galaxy_id"], base_node_id, requested_instruction,
                )
            target_record_id = uid("TASKTARGET")
            conn.execute(
                INSERT_FIT_TARGET,
                (
                    target_record_id, new_task_id, review["galaxy_id"], base_node_id,
                    base_node["source_version_id"], instruction, instruction, "replace",
                    "Pending", None, None, None, stamp, stamp,
                    components_by_id[review["galaxy_id"]],
                ),
            )
            task_target = row_dict(conn.execute(
                "SELECT * FROM fit_task_targets WHERE fit_task_target_id=?", (target_record_id,)
            ).fetchone()) or {}
            create_node(
                conn, task=task, task_target=task_target, project=project, user=user,
                parent_node_id=base_node_id, fit_type=fit_type, seed_from_result=True,
            )
            conn.execute(
                "INSERT INTO review_events VALUES (?,?,?,?,?,?,?)",
                (
                    uid("EVENT"), root_id, review["galaxy_id"], "refit_submitted",
                    json_value({"execution_fit_task_id": new_task_id, "base_node_id": base_node_id, "start_mode": "source" if base_node_id is None else "node"}),
                    user["user_id"], stamp,
                ),
            )
    background.add_task(execute_fit_task, new_task_id)
    return {
        "status": "success",
        "fit_task_id": new_task_id,
        "task_group_id": root_id,
        "target_count": len(reviews),
        "unlimited_rounds": True,
    }


@app.post("/api/fit-tasks/{fit_task_id}/targets/{galaxy_id}/select-node")
def select_review_node(fit_task_id: str, galaxy_id: str, body: ReviewNodeIn, user: dict[str, Any] = Depends(workspace_user)) -> dict[str, str]:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        task = conn.execute("SELECT * FROM fit_tasks WHERE fit_task_id=? AND owner_id=?", (fit_task_id, user["user_id"])).fetchone()
        node = conn.execute("SELECT * FROM result_nodes WHERE node_id=? AND project_id=? AND galaxy_id=? AND is_deleted=0 AND fitting_status='Success'", (body.node_id, task["project_id"] if task else "", galaxy_id)).fetchone()
        if not task or not node:
            raise HTTPException(status_code=404, detail="任务或节点不存在")
        require_review_source(conn, fit_task_id, task["project_id"], galaxy_id, node["source_version_id"])
        stamp = now()
        conn.execute("UPDATE fit_task_reviews SET review_result_node_id=?,selection_source='human_override',review_status='Unreviewed',updated_at=? WHERE fit_task_id=? AND galaxy_id=?", (body.node_id, stamp, fit_task_id, galaxy_id))
        conn.execute("INSERT INTO review_events VALUES (?,?,?,?,?,?,?)", (uid("EVENT"), fit_task_id, galaxy_id, "node_selected", json_value({"node_id": body.node_id}), user["user_id"], stamp))
    return {"status": "success"}


class ReviewDecisionIn(BaseModel):
    decision: str
    refine_instruction: str | None = None
    node_id: str | None = None


def require_review_source(
    conn: sqlite3.Connection, fit_task_id: str, project_id: str, galaxy_id: str, source_id: str,
) -> None:
    root_id, group_ids = fit_task_group_ids(conn, fit_task_id)
    require_visible_fit_group(conn, root_id)
    target = next((item for item in latest_group_targets(conn, group_ids) if item["galaxy_id"] == galaxy_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="审核目标不存在")
    require_current_source(conn, project_id, galaxy_id, target["source_version_id"])
    require_current_source(conn, project_id, galaxy_id, source_id)


@app.post("/api/fit-tasks/{fit_task_id}/targets/{galaxy_id}/review")
def decide_review(fit_task_id: str, galaxy_id: str, body: ReviewDecisionIn, user: dict[str, Any] = Depends(workspace_user)) -> dict[str, str]:
    decision = body.decision.capitalize()
    if decision not in {"Accept", "Refine"}:
        raise HTTPException(status_code=422, detail="decision 必须是 Accept 或 Refine")
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        task = conn.execute("SELECT * FROM fit_tasks WHERE fit_task_id=? AND owner_id=?", (fit_task_id, user["user_id"])).fetchone()
        review = conn.execute("SELECT * FROM fit_task_reviews WHERE fit_task_id=? AND galaxy_id=?", (fit_task_id, galaxy_id)).fetchone()
        if not task or not review or not review["review_result_node_id"]:
            raise HTTPException(status_code=404, detail="审核记录不存在")
        node_id = (body.node_id or review["review_result_node_id"] or "").strip()
        selected_node = conn.execute(
            """SELECT node_id,source_version_id FROM result_nodes
               WHERE node_id=? AND project_id=? AND galaxy_id=?
                 AND fitting_status='Success' AND is_deleted=0""",
            (node_id, task["project_id"], galaxy_id),
        ).fetchone()
        if not selected_node:
            raise HTTPException(status_code=409, detail="所选 Refine/Accept 起点不是可用的成功节点")
        require_review_source(conn, fit_task_id, task["project_id"], galaxy_id, selected_node["source_version_id"])
        stamp = now()
        conn.execute(
            """UPDATE fit_task_reviews SET review_result_node_id=?,selection_source='human_override',
               review_status=?,accepted_node_id=?,refine_from_node_id=?,refine_instruction=?,reviewed_by=?,reviewed_at=?,updated_at=?
               WHERE fit_task_id=? AND galaxy_id=?""",
            (
                node_id, decision,
                node_id if decision == "Accept" else None,
                node_id if decision == "Refine" else None,
                (body.refine_instruction or "").strip() if decision == "Refine" else "",
                user["user_id"], stamp, stamp, fit_task_id, galaxy_id,
            ),
        )
        if decision == "Accept":
            conn.execute(
                """UPDATE galaxy_targets SET accepted_node_id=?,accepted_from_fit_task_id=?,accepted_by=?,accepted_at=?,updated_at=?
                   WHERE project_id=? AND galaxy_id=?""",
                (node_id, fit_task_id, user["user_id"], stamp, stamp, task["project_id"], galaxy_id),
            )
        conn.execute("INSERT INTO review_events VALUES (?,?,?,?,?,?,?)", (uid("EVENT"), fit_task_id, galaxy_id, "review_decided", json_value({"decision": decision, "node_id": node_id}), user["user_id"], stamp))
    return {"status": "success", "decision": decision, "node_id": node_id}


CONTEXT_TEXT_SUFFIXES = {
    ".feedme", ".lyric", ".con", ".cons", ".constrain", ".prior", ".md", ".txt",
    ".json", ".log", ".yaml", ".yml", ".csv", ".gssummary",
}
FITS_ARTIFACT_SUFFIXES = {".fit", ".fits", ".fts", ".fz"}
CONTEXT_FILE_CHAR_LIMIT = 100_000
CONTEXT_TOTAL_CHAR_LIMIT = 2_000_000


def is_fits_artifact(path: Path) -> bool:
    name = path.name.lower()
    return path.suffix.lower() in FITS_ARTIFACT_SUFFIXES or bool(re.fullmatch(r"galfit\.\d+", name))


def build_fit_task_context(
    conn, fit_task_id: str, galaxy_id: str | None = None
) -> tuple[dict[str, Any], str]:
    root_id, group_ids = fit_task_group_ids(conn, fit_task_id)
    task_row = conn.execute("SELECT * FROM fit_tasks WHERE fit_task_id=?", (root_id,)).fetchone()
    if not task_row:
        raise HTTPException(status_code=404, detail="任务不存在")
    task = dict(task_row)
    targets = latest_group_targets(conn, group_ids)
    placeholders = ",".join("?" for _ in group_ids)
    node_filter = " AND galaxy_id=?" if galaxy_id else ""
    node_rows = conn.execute(
        f"""SELECT * FROM result_nodes
            WHERE fit_task_id IN ({placeholders}) AND is_deleted=0{node_filter}
            ORDER BY galaxy_id,round_index,created_at""",
        (*group_ids, galaxy_id) if galaxy_id else group_ids,
    ).fetchall()
    if galaxy_id:
        targets = [target for target in targets if target.get("galaxy_id") == galaxy_id]
        if not targets:
            raise HTTPException(status_code=404, detail="当前拟合任务中不存在该星系")
    remaining_chars = CONTEXT_TOTAL_CHAR_LIMIT
    nodes: list[dict[str, Any]] = []
    for row in node_rows:
        node = node_payload(dict(row))
        manifest = {
            str(item.get("path")): item
            for item in [*node.get("input_dir_file_list", []), *node.get("output_dir_file_list", [])]
            if item.get("path")
        }
        discovered: dict[str, Path] = {}
        for directory_value in (node.get("input_dir"), node.get("output_dir")):
            directory = Path(str(directory_value or ""))
            if directory.is_dir():
                for path in directory.rglob("*"):
                    if path.is_file():
                        discovered[str(path)] = path
        for path_value in manifest:
            path = Path(path_value)
            if path.is_file():
                discovered[path_value] = path
        files: list[dict[str, Any]] = []
        for path_value, path in sorted(discovered.items()):
            if is_fits_artifact(path):
                continue
            info = manifest.get(path_value, {})
            item: dict[str, Any] = {
                "name": info.get("name") or path.name,
                "type": info.get("type") or artifact_record(path)["type"],
                "path": path_value,
                "size": path.stat().st_size,
            }
            if remaining_chars > 0 and path.suffix.lower() in CONTEXT_TEXT_SUFFIXES:
                try:
                    content = path.read_text(encoding="utf-8", errors="replace")[:CONTEXT_FILE_CHAR_LIMIT]
                    if len(content) > remaining_chars:
                        content = content[:remaining_chars]
                    item["content"] = content
                    remaining_chars -= len(content)
                except OSError as exc:
                    item["read_error"] = str(exc)
            files.append(item)
        nodes.append(
            {
                "node_id": node["node_id"],
                "parent_node_id": node.get("parent_node_id"),
                "galaxy_id": node["galaxy_id"],
                "round_index": node["round_index"],
                "fitting_status": node["fitting_status"],
                "result_summary": node.get("result_summary") or {},
                "model_response": node.get("model_response"),
                "files": files,
            }
        )
    context = {
        "scope": "fit_task",
        "fit_task": {
            key: task.get(key)
            for key in (
                "fit_task_id", "project_id", "task_name", "common_instruction", "note",
                "workflow_mode", "expert_components", "fitting_mode", "data_type", "fit_max_round", "task_status", "created_at", "updated_at",
            )
        },
        "execution_task_ids": group_ids,
        "targets": [
            {
                key: target.get(key)
                for key in (
                    "galaxy_id", "base_node_id", "source_version_id", "target_instruction", "expert_components",
                    "effective_instruction", "fitting_status", "ai_selected_node_id", "error_message",
                )
            }
            for target in targets
        ],
        "nodes": nodes,
        "excluded_files": "FITS data are referenced by source_version_id and are not embedded in conversation context.",
    }
    serialized = json.dumps(context, ensure_ascii=False, sort_keys=True, default=str)
    return context, hashlib.sha256(serialized.encode("utf-8")).hexdigest()


@app.post("/api/fit-tasks/{fit_task_id}/conversation/prepare")
def prepare_fit_task_conversation(
    fit_task_id: str,
    galaxy_id: str | None = None,
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, Any]:
    with connect() as conn:
        task = conn.execute("SELECT * FROM fit_tasks WHERE fit_task_id=? AND owner_id=?", (fit_task_id, user["user_id"])).fetchone()
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        root_id = fit_task_root_id(conn, fit_task_id)
        conversation = ensure_task_conversation(conn, root_id, user["user_id"])
        context, digest = build_fit_task_context(conn, root_id, galaxy_id)
        if galaxy_id:
            history_rows = conn.execute(
                """SELECT role,content,context_node_id,scope,galaxy_id,created_at
                   FROM review_messages WHERE conversation_id=? AND galaxy_id=?
                   ORDER BY created_at,message_id""",
                (conversation["conversation_id"], galaxy_id),
            ).fetchall()
        else:
            history_rows = conn.execute(
                """SELECT role,content,context_node_id,scope,galaxy_id,created_at
                   FROM review_messages WHERE conversation_id=? ORDER BY created_at,message_id""",
                (conversation["conversation_id"],),
            ).fetchall()
        history = [dict(row) for row in history_rows]
    review_model = model_profile_for_user(user["user_id"], "review_chat")
    ready = False
    error = None
    try:
        response = post_json(
            f"{CHAT_SERVICE_URL}/api/chat/prepare",
            {
                "conversation_id": conversation["conversation_id"],
                "fit_task_id": root_id,
                "context_digest": digest,
                "context": context,
                "history": history,
                "model_config": review_model or {},
            },
            timeout=300,
        )
        ready = response.get("status") == "ready"
        if not ready:
            error = response.get("error") or "对话服务未返回 ready"
    except Exception as exc:
        error = str(exc)
    if ready:
        with connect() as conn:
            conn.execute(
                "UPDATE review_conversations SET prepared_at=?,context_digest=?,updated_at=? WHERE conversation_id=?",
                (now(), digest, now(), conversation["conversation_id"]),
            )
    return {
        "status": "ready" if ready else "context_built",
        "ready": ready,
        "conversation_id": conversation["conversation_id"],
        "fit_task_id": root_id,
        "galaxy_id": galaxy_id,
        "context_digest": digest,
        "target_count": len(context["targets"]),
        "node_count": len(context["nodes"]),
        "error": error,
    }


@app.get("/api/conversations/{conversation_id}/messages")
def messages(
    conversation_id: str,
    galaxy_id: str | None = None,
    user: dict[str, Any] = Depends(workspace_user),
) -> list[dict[str, Any]]:
    with connect() as conn:
        conversation = conn.execute("SELECT c.* FROM review_conversations c JOIN fit_tasks ft ON ft.fit_task_id=c.fit_task_id WHERE c.conversation_id=? AND ft.owner_id=?", (conversation_id, user["user_id"])).fetchone()
        if not conversation:
            raise HTTPException(status_code=404, detail="对话不存在")
        if galaxy_id:
            rows = conn.execute(
                """SELECT * FROM review_messages
                   WHERE conversation_id=? AND galaxy_id=? ORDER BY created_at,message_id""",
                (conversation_id, galaxy_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM review_messages WHERE conversation_id=? ORDER BY created_at,message_id",
                (conversation_id,),
            ).fetchall()
    return [{**dict(row), "proposal": parse_json(row["proposal_json"], None)} for row in rows]


class MessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=8000)
    context_node_id: str | None = None
    galaxy_id: str | None = None


@app.post("/api/conversations/{conversation_id}/messages")
def add_message(conversation_id: str, body: MessageIn, user: dict[str, Any] = Depends(workspace_user)) -> list[dict[str, Any]]:
    with connect() as conn:
        conversation = conn.execute("SELECT c.* FROM review_conversations c JOIN fit_tasks ft ON ft.fit_task_id=c.fit_task_id WHERE c.conversation_id=? AND ft.owner_id=?", (conversation_id, user["user_id"])).fetchone()
        if not conversation:
            raise HTTPException(status_code=404, detail="对话不存在")
        if body.galaxy_id:
            history_rows = conn.execute(
                """SELECT role,content,context_node_id,scope,galaxy_id,created_at
                   FROM review_messages WHERE conversation_id=? AND galaxy_id=?
                   ORDER BY created_at,message_id""",
                (conversation_id, body.galaxy_id),
            ).fetchall()
        else:
            history_rows = conn.execute(
                """SELECT role,content,context_node_id,scope,galaxy_id,created_at
                   FROM review_messages WHERE conversation_id=? ORDER BY created_at,message_id""",
                (conversation_id,),
            ).fetchall()
        history = [dict(row) for row in history_rows]
        stamp = now()
        user_message = {"message_id": uid("MSG"), "conversation_id": conversation_id, "role": "user", "content": body.content.strip(), "context_node_id": body.context_node_id, "proposal_json": None, "created_at": stamp, "scope": "task", "galaxy_id": body.galaxy_id}
        conn.execute(
            """INSERT INTO review_messages(
                   message_id,conversation_id,role,content,context_node_id,proposal_json,created_at,scope,galaxy_id
               ) VALUES(?,?,?,?,?,?,?,?,?)""",
            tuple(user_message.values()),
        )
    try:
        review_model = model_profile_for_user(user["user_id"], "review_chat")
        ai = post_json(
            f"{CHAT_SERVICE_URL}/api/chat/respond",
            {
                "conversation_id": conversation_id,
                "content": body.content,
                "galaxy_id": body.galaxy_id,
                "node_id": body.context_node_id,
                "context": {"fit_task_id": conversation["fit_task_id"], "scope": "fit_task"},
                "history": history,
                "model_config": review_model or {},
            },
            timeout=300,
        )
    except Exception as exc:
        ai = {"content": f"意见已保存，但模型调用失败：{exc}", "proposal": None}
    assistant_message = {"message_id": uid("MSG"), "conversation_id": conversation_id, "role": "assistant", "content": ai["content"], "context_node_id": body.context_node_id, "proposal_json": json_value(ai.get("proposal")) if ai.get("proposal") else None, "created_at": now(), "scope": "task", "galaxy_id": body.galaxy_id}
    with connect() as conn:
        conn.execute(
            """INSERT INTO review_messages(
                   message_id,conversation_id,role,content,context_node_id,proposal_json,created_at,scope,galaxy_id
               ) VALUES(?,?,?,?,?,?,?,?,?)""",
            tuple(assistant_message.values()),
        )
        conn.execute("UPDATE review_conversations SET updated_at=? WHERE conversation_id=?", (now(), conversation_id))
    return [
        {**user_message, "proposal": None},
        {**assistant_message, "proposal": ai.get("proposal")},
    ]


@app.post("/api/fitting/callbacks")
def fitting_callback(payload: dict[str, Any]) -> dict[str, Any]:
    external_task_id = payload.get("task_id")
    with connect() as conn:
        target = conn.execute("SELECT * FROM fit_task_targets WHERE communication_task_id=?", (external_task_id,)).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="未找到对应的本地拟合目标")
        if target["fitting_status"] in {"CancelRequested", "Cancelled"}:
            # Cancellation owns the terminal state.  A late round/workflow
            # callback must not recreate nodes or turn the target successful.
            return {"status": "success", "ignored": "target_cancelled"}
        current = conn.execute("SELECT * FROM result_nodes WHERE node_id=?", (payload.get("node_id"),)).fetchone()
        stamp = now()
        if payload.get("event") == "fit_round_finished" and current:
            records = [artifact_record(str(path)) for path in payload.get("artifacts", [])]
            input_types = {"config", "constraint"}
            input_records = [item for item in records if item["type"] in input_types]
            output_records = [item for item in records if item["type"] not in input_types]
            input_files = merge_artifacts(current["input_dir_file_list"], input_records)
            output_files = merge_artifacts(current["output_dir_file_list"], output_records)
            conn.execute(
                """UPDATE result_nodes SET fitting_status=?,is_deleted=?,input_dir_file_list=?,output_dir_file_list=?,
                   result_summary=?,updated_at=? WHERE node_id=?""",
                ("Success" if payload.get("status") == "success" else "Failed", 0 if payload.get("status") == "success" else 1, json_value(input_files),
                 json_value(output_files), json_value(normalize_fit_summary(
                     payload.get("fit_statistics") or payload.get("metrics") or {}
                 )), stamp, current["node_id"]),
            )
            round_success = payload.get("status") == "success"
            conn.execute(
                """UPDATE fit_runs SET run_status=?,completed_at=?,exit_code=?,error_message=?
                   WHERE node_id=?""",
                (
                    "Success" if round_success else "Failed",
                    stamp,
                    0 if round_success else 1,
                    None if round_success else payload.get("message"),
                    current["node_id"],
                ),
            )
            if round_success:
                compact_successful_node_feedmes(conn, current["node_id"])
            else:
                sync_node_manifest(conn, current["node_id"])
            if payload.get("has_next_round"):
                task = row_dict(conn.execute("SELECT * FROM fit_tasks WHERE fit_task_id=?", (target["fit_task_id"],)).fetchone()) or {}
                project = row_dict(conn.execute("SELECT * FROM projects WHERE project_id=?", (task["project_id"],)).fetchone()) or {}
                owner = row_dict(conn.execute("SELECT * FROM users WHERE user_id=?", (task["owner_id"],)).fetchone()) or {}
                next_node = create_node(
                    conn, task=task, task_target=dict(target), project=project, user=owner,
                    parent_node_id=current["node_id"], fit_type=current["fit_type"],
                )
                return {"status": "success", "next_node_id": next_node["node_id"], "next_input_dir": next_node["input_dir"], "next_output_dir": next_node["output_dir"]}
        if payload.get("event") == "workflow_finished":
            success = payload.get("status") == "success"
            final_node_id = payload.get("node_id")
            if final_node_id:
                final_node = conn.execute("SELECT * FROM result_nodes WHERE node_id=?", (final_node_id,)).fetchone()
                if final_node:
                    final_records = [artifact_record(str(path)) for path in payload.get("final_artifacts", [])]
                    final_outputs = merge_artifacts(final_node["output_dir_file_list"], final_records)
                    conn.execute(
                        "UPDATE result_nodes SET output_dir_file_list=?,updated_at=? WHERE node_id=?",
                        (json_value(final_outputs), stamp, final_node_id),
                    )
                    sync_node_manifest(conn, final_node_id)
            selected_node_id = payload.get("selected_node_id") if success else None
            if selected_node_id:
                selected_node = conn.execute(
                    """SELECT node_id FROM result_nodes
                       WHERE node_id=? AND fit_task_target_id=?""",
                    (selected_node_id, target["fit_task_target_id"]),
                ).fetchone()
                if not selected_node:
                    selected_node_id = None
            # Compatibility fallback for older communication services that do
            # not yet return the final-audit selection.
            selected_node_id = selected_node_id or (final_node_id if success else None)
            if selected_node_id and selected_node_id != final_node_id:
                selected = conn.execute(
                    "SELECT data_type,output_dir_file_list FROM result_nodes WHERE node_id=?",
                    (selected_node_id,),
                ).fetchone()
                if selected and selected["data_type"] == "multi_band":
                    reports = [
                        artifact_record(str(path)) for path in payload.get("final_artifacts", [])
                        if Path(path).name.startswith("analysis_report_") and Path(path).suffix == ".md"
                    ]
                    conn.execute(
                        "UPDATE result_nodes SET output_dir_file_list=?,updated_at=? WHERE node_id=?",
                        (json_value(merge_artifacts(selected["output_dir_file_list"], reports)), stamp, selected_node_id),
                    )
            if success:
                # The final callback is authoritative even if a preceding
                # fit_round_finished callback could not reach the platform.
                # Promote both the last completed and AI-selected nodes before
                # the unused-node cleanup below so valid output is preserved.
                completed_node_ids = {
                    node_id for node_id in (final_node_id, selected_node_id) if node_id
                }
                for completed_node_id in completed_node_ids:
                    conn.execute(
                        """UPDATE result_nodes
                           SET fitting_status='Success',is_deleted=0,updated_at=?
                           WHERE node_id=? AND fit_task_target_id=?""",
                        (stamp, completed_node_id, target["fit_task_target_id"]),
                    )
                    recover_node_output_metadata(conn, completed_node_id, stamp)
                    compact_successful_node_feedmes(conn, completed_node_id)
            conn.execute("UPDATE fit_task_targets SET fitting_status=?,ai_selected_node_id=?,error_message=?,updated_at=? WHERE fit_task_target_id=?", ("Success" if success else "Failed", selected_node_id, None if success else payload.get("message"), stamp, target["fit_task_target_id"]))
            # A round callback allocates the next node only after the current
            # fit succeeds. In unlimited mode the final successful round also
            # allocates one rolling look-ahead node that the workflow never
            # consumes. Reclaim that reservation completely; node ids remain
            # immutable and are never reused. Successful historical rounds
            # are intentionally preserved.
            reclaimed_nodes = [
                dict(row)
                for row in conn.execute(
                    """SELECT n.* FROM result_nodes n
                       WHERE n.fit_task_target_id=?
                         AND n.fitting_status IN ('Pending','Running')
                         AND NOT EXISTS(
                             SELECT 1 FROM result_nodes child
                             WHERE child.parent_node_id=n.node_id
                         )""",
                    (target["fit_task_target_id"],),
                ).fetchall()
            ]
            reclaimed_node_ids = [node["node_id"] for node in reclaimed_nodes]
            if reclaimed_node_ids:
                placeholders = ",".join("?" for _ in reclaimed_node_ids)
                conn.execute(
                    f"DELETE FROM fit_runs WHERE node_id IN ({placeholders})",
                    reclaimed_node_ids,
                )
                conn.execute(
                    f"DELETE FROM result_nodes WHERE node_id IN ({placeholders})",
                    reclaimed_node_ids,
                )
            unused_nodes = conn.execute(
                "SELECT node_id FROM result_nodes WHERE fit_task_target_id=? AND fitting_status!='Success'",
                (target["fit_task_target_id"],),
            ).fetchall()
            conn.execute(
                "UPDATE result_nodes SET fitting_status='Failed',is_deleted=1,updated_at=? WHERE fit_task_target_id=? AND fitting_status!='Success'",
                (stamp, target["fit_task_target_id"]),
            )
            conn.execute(
                "UPDATE result_nodes SET is_final_selected=CASE WHEN node_id=? THEN 1 ELSE 0 END,updated_at=? WHERE fit_task_target_id=?",
                (selected_node_id or "", stamp, target["fit_task_target_id"]),
            )
            conn.execute(
                """UPDATE fit_runs
                   SET run_status=CASE
                         WHEN EXISTS(SELECT 1 FROM result_nodes n WHERE n.node_id=fit_runs.node_id AND n.fitting_status='Success') THEN 'Success'
                         ELSE 'Failed' END,
                       completed_at=?,
                       exit_code=CASE
                         WHEN EXISTS(SELECT 1 FROM result_nodes n WHERE n.node_id=fit_runs.node_id AND n.fitting_status='Success') THEN 0
                         ELSE 1 END,
                       error_message=CASE
                         WHEN EXISTS(SELECT 1 FROM result_nodes n WHERE n.node_id=fit_runs.node_id AND n.fitting_status='Success') THEN NULL
                         ELSE ? END
                   WHERE fit_task_target_id=?""",
                (stamp, None if success else payload.get("message"), target["fit_task_target_id"]),
            )
            for unused_node in unused_nodes:
                sync_node_manifest(conn, unused_node["node_id"])
            if success and selected_node_id:
                ensure_review(conn, target["fit_task_id"], target["galaxy_id"], selected_node_id)
                conn.execute(
                    "INSERT INTO review_events VALUES (?,?,?,?,?,?,?)",
                    (
                        uid("EVENT"), fit_task_root_id(conn, target["fit_task_id"]), target["galaxy_id"],
                        "ai_best_round_selected",
                        json_value({
                            "selected_node_id": selected_node_id,
                            "selected_round_index": payload.get("selected_round_index"),
                            "selected_archive_label": payload.get("selected_archive_label"),
                            "last_completed_node_id": final_node_id,
                        }),
                        "system", stamp,
                    ),
                )
            elif not success:
                # Earlier successful rounds remain valid Refine starting
                # points even when the overall workflow fails.
                ensure_terminal_target_review(conn, dict(target))
            # Refresh in the same transaction. The previous background thread
            # could read the old target state before this transaction committed,
            # leaving a completed task permanently displayed as Running.
            refresh_task_status_conn(conn, target["fit_task_id"], stamp)
            # Commit the relationship cleanup before touching the filesystem;
            # a storage failure must never resurrect a reclaimed DB node.
            conn.commit()
            try:
                reclaim_node_directories(reclaimed_nodes)
            except OSError:
                # The DB is authoritative. A later storage housekeeping pass
                # may remove an orphan directory without affecting history.
                pass
            return {"status": "success", "terminal": True}
    return {"status": "success"}


EXPORT_ROOT = (RUNTIME_ROOT / "exports").resolve()


def _export_segment(value: Any, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", str(value or "").strip())
    return cleaned.strip("._")[:120] or fallback


def _manifest_paths(raw: str | None) -> list[Path]:
    paths: list[Path] = []
    for item in parse_json(raw, []):
        path_value = item.get("path") if isinstance(item, dict) else None
        if not path_value:
            continue
        try:
            path = storage_path(str(path_value))
        except HTTPException:
            continue
        if path.is_file() and path not in paths:
            paths.append(path)
    return paths


def _iteration_number(path: Path) -> int | None:
    match = re.search(r"(?:^|_)iter(\d+)(?:\.(?:feedme|con|cons|constrain))$", path.name, re.I)
    return int(match.group(1)) if match else None


def _final_node_artifacts(node: dict[str, Any]) -> list[Path]:
    """Return final per-round files while excluding MCP intermediate configs."""
    input_paths = _manifest_paths(node.get("input_dir_file_list"))
    output_paths = _manifest_paths(node.get("output_dir_file_list"))
    feedmes = [path for path in input_paths if path.suffix.lower() in {".feedme", ".lyric"}]
    round_index = int(node.get("round_index") or 0)
    selected_feedme: Path | None = None
    exact = [path for path in feedmes if _iteration_number(path) == round_index]
    if exact:
        selected_feedme = max(exact, key=lambda path: path.stat().st_mtime_ns)
    elif feedmes:
        selected_feedme = max(
            feedmes,
            key=lambda path: (_iteration_number(path) or -1, path.stat().st_mtime_ns),
        )
    constraints = [
        path for path in input_paths
        if path.suffix.lower() in {".con", ".cons", ".constrain", ".prior"}
    ]
    selected_constraint: Path | None = None
    if selected_feedme:
        try:
            for line in selected_feedme.read_text(encoding="utf-8", errors="replace").splitlines():
                match = re.match(r"^\s*G\)\s+([^\s#]+)", line, re.I)
                if match:
                    name = Path(match.group(1)).name
                    selected_constraint = next((path for path in constraints if path.name == name), None)
                    break
        except OSError:
            pass
    if selected_constraint is None and constraints:
        exact_constraints = [path for path in constraints if _iteration_number(path) == round_index]
        selected_constraint = max(
            exact_constraints or constraints,
            key=lambda path: (_iteration_number(path) or -1, path.stat().st_mtime_ns),
        )
    configs = set(feedmes + constraints)
    # Raw FITS inputs live once under source/.  Keep generated FITS products
    # from output/, but do not duplicate source images in every node folder.
    selected = [
        path for path in input_paths
        if path not in configs and path.suffix.lower() not in FITS_FILE_SUFFIXES
    ]
    if selected_feedme:
        selected.append(selected_feedme)
    if selected_constraint:
        selected.append(selected_constraint)
    selected.extend(output_paths)
    return list(dict.fromkeys(selected))


def _zip_write_unique(
    archive: zipfile.ZipFile,
    path: Path,
    prefix: str,
    used: set[str],
    export_name: str | None = None,
) -> str:
    name = _export_segment(export_name or path.name, "artifact")
    stem, suffix = Path(name).stem, Path(name).suffix
    arcname = f"{prefix}/{name}"
    index = 2
    while arcname in used:
        arcname = f"{prefix}/{stem}-{index}{suffix}"
        index += 1
    archive.write(path, arcname)
    used.add(arcname)
    return arcname


def _export_file_record(path: Path, archive_path: str) -> dict[str, Any]:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return {
        "name": path.name,
        "archive_path": archive_path,
        "size": path.stat().st_size,
        "sha256": digest.hexdigest(),
    }


def _export_snapshot(conn: sqlite3.Connection, project_id: str, galaxy_ids: list[str]) -> dict[str, Any]:
    """Capture the exact database revision represented by an export request."""
    targets: list[dict[str, Any]] = []
    for galaxy_id in sorted(set(galaxy_ids)):
        target = conn.execute(
            """SELECT galaxy_id,current_source_version_id,accepted_node_id,initial_fit_instruction,expert_components,updated_at,source_generation
               FROM galaxy_targets WHERE project_id=? AND galaxy_id=? AND is_deleted=0""",
            (project_id, galaxy_id),
        ).fetchone()
        if not target:
            continue
        source = conn.execute(
            """SELECT source_version_id,version_index,files_json,created_at
               FROM source_versions WHERE source_version_id=?""",
            (target["current_source_version_id"],),
        ).fetchone()
        nodes = [dict(row) for row in conn.execute(
            """SELECT node_id,parent_node_id,fit_task_id,round_index,fitting_status,is_final_selected,
                      input_dir_file_list,output_dir_file_list,result_summary,created_at,updated_at
               FROM result_nodes
               WHERE project_id=? AND galaxy_id=? AND is_deleted=0
                 AND COALESCE((SELECT source_generation FROM source_versions s
                               WHERE s.source_version_id=result_nodes.source_version_id),1)=?
               ORDER BY created_at,node_id""",
            (project_id, galaxy_id, target["source_generation"]),
        ).fetchall()]
        targets.append({
            "galaxy_id": galaxy_id,
            "current_source_version_id": target["current_source_version_id"],
            "accepted_node_id": target["accepted_node_id"],
            "initial_fit_instruction": target["initial_fit_instruction"],
            "expert_components": target["expert_components"],
            "target_updated_at": target["updated_at"],
            "source": dict(source) if source else None,
            "nodes": nodes,
        })
    return {"project_id": project_id, "targets": targets}


def _snapshot_fingerprint(snapshot: dict[str, Any]) -> str:
    payload = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _build_export_job(export_id: str) -> None:
    EXPORT_ROOT.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        job_row = conn.execute("SELECT * FROM export_jobs WHERE export_id=?", (export_id,)).fetchone()
        if not job_row:
            return
        job = dict(job_row)
        conn.execute("UPDATE export_jobs SET status='Building',error_message=NULL WHERE export_id=?", (export_id,))
    destination = EXPORT_ROOT / str(job["owner_id"]) / f"{export_id}.zip"
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".zip.part")
    try:
        with connect() as conn:
            project_row = conn.execute("SELECT * FROM projects WHERE project_id=?", (job["project_id"],)).fetchone()
            if not project_row:
                raise RuntimeError("项目不存在")
            project = dict(project_row)
            galaxy_ids = [str(value) for value in parse_json(job["galaxy_ids_json"], [])]
            snapshot = parse_json(job.get("snapshot_json"), {})
            snapshot_targets = {
                str(item.get("galaxy_id")): item
                for item in snapshot.get("targets", [])
                if isinstance(item, dict) and item.get("galaxy_id")
            }
            project_dir = _export_segment(project["project_name"], project["project_id"])
            download_name = (
                f"{project_dir}_galaxy_export_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_"
                f"{_export_segment(export_id, 'export')}.zip"
            )
            used: set[str] = set()
            exported_at = now()
            owner_row = conn.execute(
                "SELECT username,display_name FROM users WHERE user_id=?", (job["owner_id"],),
            ).fetchone()
            export_manifest: dict[str, Any] = {
                "schema_version": 1,
                "export_id": export_id,
                "created_at": job["created_at"],
                "exported_at": exported_at,
                "owner": dict(owner_row) if owner_row else {"user_id": job["owner_id"]},
                "project": {"project_id": project["project_id"], "project_name": project["project_name"]},
                "snapshot_fingerprint": job.get("snapshot_fingerprint"),
                "targets": [],
            }
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                project_readme = (
                    f"Project: {project['project_name']}\n"
                    f"Project ID: {project['project_id']}\n"
                    f"Exported at: {now()}\n"
                    "目录采用 fit-XX/round-XX[-分支]；真实 node_id 与父子关系保存在 node.json/history.json。\n"
                )
                archive.writestr(f"{project_dir}/README.txt", project_readme)
                for galaxy_id in galaxy_ids:
                    target_snapshot = snapshot_targets.get(galaxy_id, {})
                    target = conn.execute(
                        """SELECT * FROM galaxy_targets WHERE project_id=? AND galaxy_id=?
                           AND (is_deleted=0 OR ?)""",
                        (project["project_id"], galaxy_id, bool(target_snapshot)),
                    ).fetchone()
                    if not target:
                        continue
                    galaxy_dir = f"{project_dir}/{_export_segment(galaxy_id, 'galaxy')}"
                    source_version_id = target_snapshot.get("current_source_version_id") or target["current_source_version_id"]
                    source = conn.execute(
                        "SELECT * FROM source_versions WHERE source_version_id=?",
                        (source_version_id,),
                    ).fetchone()
                    source_files: list[dict[str, Any]] = []
                    if source:
                        for path in _manifest_paths(source["files_json"]):
                            arcname = _zip_write_unique(archive, path, f"{galaxy_dir}/source", used)
                            source_files.append(_export_file_record(path, arcname))
                    nodes = [dict(row) for row in conn.execute(
                        """SELECT * FROM result_nodes
                           WHERE project_id=? AND galaxy_id=? AND is_deleted=0
                             AND COALESCE((SELECT source_generation FROM source_versions s
                                           WHERE s.source_version_id=result_nodes.source_version_id),1)=?
                           ORDER BY created_at,node_id""",
                        (project["project_id"], galaxy_id, source_generation(conn, source_version_id)),
                    ).fetchall()]
                    snapshot_node_ids = {
                        str(item.get("node_id")) for item in target_snapshot.get("nodes", [])
                        if isinstance(item, dict) and item.get("node_id")
                    }
                    if "nodes" in target_snapshot:
                        nodes = [node for node in nodes if str(node["node_id"]) in snapshot_node_ids]
                    aliases = node_display_map(conn, project["project_id"], galaxy_id)
                    ai_ids = {
                        str(row["ai_selected_node_id"]) for row in conn.execute(
                            """SELECT ftt.ai_selected_node_id FROM fit_task_targets ftt
                               JOIN fit_tasks ft ON ft.fit_task_id=ftt.fit_task_id
                               WHERE ft.project_id=? AND ftt.galaxy_id=? AND ftt.ai_selected_node_id IS NOT NULL""",
                            (project["project_id"], galaxy_id),
                        ).fetchall()
                    }
                    human_ids = {
                        str(row["review_result_node_id"]) for row in conn.execute(
                            """SELECT r.review_result_node_id FROM fit_task_reviews r
                               JOIN fit_tasks ft ON ft.fit_task_id=r.fit_task_id
                               WHERE ft.project_id=? AND r.galaxy_id=? AND r.review_status IN ('Accept','Refine')
                                 AND r.review_result_node_id IS NOT NULL""",
                            (project["project_id"], galaxy_id),
                        ).fetchall()
                    }
                    history: list[dict[str, Any]] = []
                    for node in nodes:
                        alias = aliases.get(str(node["node_id"]), {})
                        node_dir = f"{galaxy_dir}/{alias.get('export_fit_dir','fit-00')}/{alias.get('export_round_dir','round-00')}"
                        files: list[dict[str, Any]] = []
                        for path in _final_node_artifacts(node):
                            suffix = path.suffix.lower()
                            export_name = None
                            if suffix in {".feedme", ".lyric"}:
                                export_name = f"model{suffix}"
                            elif suffix in {".con", ".cons", ".constrain", ".prior"}:
                                export_name = f"constraints{suffix}"
                            arcname = _zip_write_unique(archive, path, node_dir, used, export_name)
                            files.append(_export_file_record(path, arcname))
                        metadata = {
                            "display_id": alias.get("display_id"),
                            "display_label": alias.get("display_label"),
                            "node_id": node["node_id"],
                            "parent_node_id": node.get("parent_node_id"),
                            "parent_display_id": alias.get("parent_display_id"),
                            "fit_task_id": node.get("fit_task_id"),
                            "fit_execution": alias.get("fit_execution"),
                            "round_index": node.get("round_index"),
                            "round_branch": alias.get("round_branch"),
                            "fitting_status": node.get("fitting_status"),
                            "ai_recommended": str(node["node_id"]) in ai_ids,
                            "human_selected": str(node["node_id"]) in human_ids,
                            "result_summary": parse_json(node.get("result_summary"), {}),
                            "files": files,
                        }
                        archive.writestr(
                            f"{node_dir}/node.json",
                            json.dumps(metadata, ensure_ascii=False, indent=2, default=str),
                        )
                        history.append(metadata)
                    archive.writestr(
                        f"{galaxy_dir}/history.json",
                        json.dumps({
                            "galaxy_id": galaxy_id,
                            "source_version_id": source_version_id,
                            "source_files": source_files,
                            "nodes": history,
                        }, ensure_ascii=False, indent=2),
                    )
                    export_manifest["targets"].append({
                        "galaxy_id": galaxy_id,
                        "source_version_id": source_version_id,
                        "accepted_node_id": target_snapshot.get("accepted_node_id") or target["accepted_node_id"],
                        "source_files": source_files,
                        "nodes": history,
                    })
                    archive.writestr(
                        f"{galaxy_dir}/README.txt",
                        "source/ 保存当前源数据版本；fit-XX 表示第 XX 次拟合执行，round-XX 表示逻辑轮次。\n"
                        "若同一次拟合同一轮存在并行节点，目录追加 -A/-B。node.json 保留真实节点标识。\n",
                    )
                archive.writestr(
                    f"{project_dir}/export-manifest.json",
                    json.dumps(export_manifest, ensure_ascii=False, indent=2, default=str),
                )
        temporary.replace(destination)
        digest = hashlib.sha256()
        with destination.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        with connect() as conn:
            conn.execute(
                """UPDATE export_jobs SET status='Ready',file_path=?,file_name=?,file_size=?,sha256=?,
                       completed_at=?,error_message=NULL WHERE export_id=?""",
                (str(destination), download_name, destination.stat().st_size, digest.hexdigest(), now(), export_id),
            )
    except Exception as exc:
        temporary.unlink(missing_ok=True)
        with connect() as conn:
            conn.execute("UPDATE export_jobs SET status='Failed',error_message=? WHERE export_id=?", (str(exc), export_id))


def _export_job_for_user(export_id: str, user_id: str) -> dict[str, Any]:
    with connect() as conn:
        row = conn.execute("SELECT * FROM export_jobs WHERE export_id=? AND owner_id=?", (export_id, user_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="导出任务不存在")
    return dict(row)


def _public_export(job: dict[str, Any]) -> dict[str, Any]:
    return {key: job.get(key) for key in (
        "export_id", "project_id", "status", "file_name", "file_size", "sha256",
        "error_message", "created_at", "completed_at", "expires_at",
    )}


@app.post("/api/data-bundles", include_in_schema=False)
@app.post("/api/exports")
def create_export(
    body: ExportTargetsIn,
    background_tasks: BackgroundTasks,
    user: dict[str, Any] = Depends(workspace_user),
) -> dict[str, Any]:
    accessible_project(body.project_id, user["user_id"])
    galaxy_ids = sorted(set(value.strip() for value in body.galaxy_ids if value.strip()))
    if not galaxy_ids:
        raise HTTPException(status_code=422, detail="请至少选择一个目标")
    with connect() as conn:
        # Serialize identical export submissions so repeated clicks cannot
        # create multiple pending batches before either request sees the other.
        conn.execute("BEGIN IMMEDIATE")
        existing = {
            str(row["galaxy_id"]) for row in conn.execute(
                "SELECT galaxy_id FROM galaxy_targets WHERE project_id=? AND is_deleted=0",
                (body.project_id,),
            ).fetchall()
        }
        missing = [value for value in galaxy_ids if value not in existing]
        if missing:
            raise HTTPException(status_code=422, detail=f"目标不存在：{', '.join(missing[:5])}")
        snapshot = _export_snapshot(conn, body.project_id, galaxy_ids)
        fingerprint = _snapshot_fingerprint(snapshot)
        reusable_rows = conn.execute(
            """SELECT * FROM export_jobs
               WHERE owner_id=? AND project_id=? AND snapshot_fingerprint=?
                 AND status IN ('Pending','Building','Ready') AND expires_at>?
               ORDER BY created_at DESC""",
            (user["user_id"], body.project_id, fingerprint, now()),
        ).fetchall()
        for reusable_row in reusable_rows:
            reusable = dict(reusable_row)
            if reusable["status"] == "Ready":
                file_path = reusable.get("file_path")
                if not file_path or not Path(file_path).is_file():
                    conn.execute(
                        "UPDATE export_jobs SET status='Failed',error_message=? WHERE export_id=?",
                        ("导出文件已不存在", reusable["export_id"]),
                    )
                    continue
            return {
                "export_id": reusable["export_id"],
                "status": reusable["status"],
                "target_count": len(galaxy_ids),
                "reused": True,
            }
        export_id = uid("EXPORT")
        stamp = now()
        expires_at = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
        conn.execute(
            """INSERT INTO export_jobs(
                   export_id,owner_id,project_id,galaxy_ids_json,status,snapshot_fingerprint,
                   snapshot_json,created_at,expires_at
               ) VALUES(?,?,?,?, 'Pending',?,?,?,?)""",
            (
                export_id, user["user_id"], body.project_id, json_value(galaxy_ids), fingerprint,
                json_value(snapshot), stamp, expires_at,
            ),
        )
    background_tasks.add_task(_build_export_job, export_id)
    return {"export_id": export_id, "status": "Pending", "target_count": len(galaxy_ids), "reused": False}


@app.get("/api/exports/{export_id}")
def export_status(export_id: str, user: dict[str, Any] = Depends(workspace_user)) -> dict[str, Any]:
    return _public_export(_export_job_for_user(export_id, user["user_id"]))


@app.get("/api/exports/{export_id}/download")
def download_export(export_id: str, user: dict[str, Any] = Depends(workspace_user)):
    job = _export_job_for_user(export_id, user["user_id"])
    if job.get("expires_at") and str(job["expires_at"]) <= now():
        raise HTTPException(status_code=410, detail="导出文件已过期，请重新创建")
    if job["status"] != "Ready" or not job.get("file_path"):
        raise HTTPException(status_code=409, detail="导出文件尚未准备完成")
    path = Path(job["file_path"]).resolve()
    try:
        path.relative_to(EXPORT_ROOT)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="导出路径无效") from exc
    return FileResponse(path, media_type="application/zip", filename=job.get("file_name") or path.name)


def _create_export_token(export_id: str, user_id: str) -> str:
    raw = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw.encode()).hexdigest()
    with connect() as conn:
        conn.execute(
            """INSERT INTO export_tokens(token_hash,export_id,created_by,created_at,expires_at)
               VALUES(?,?,?,?,?)""",
            (token_hash, export_id, user_id, now(), (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()),
        )
    return raw


def _token_export(export_id: str, token: str) -> dict[str, Any]:
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with connect() as conn:
        row = conn.execute(
            """SELECT ej.* FROM export_tokens et JOIN export_jobs ej ON ej.export_id=et.export_id
               WHERE et.token_hash=? AND et.export_id=? AND et.revoked_at IS NULL AND et.expires_at>?""",
            (token_hash, export_id, now()),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=401, detail="下载 Token 无效或已过期")
        conn.execute("UPDATE export_tokens SET last_used_at=? WHERE token_hash=?", (now(), token_hash))
    return dict(row)


@app.get("/api/download-exports/{export_id}")
def token_download_export(export_id: str, token: str):
    job = _token_export(export_id, token)
    if job.get("expires_at") and str(job["expires_at"]) <= now():
        raise HTTPException(status_code=410, detail="导出文件已过期，请重新创建")
    if job["status"] != "Ready" or not job.get("file_path"):
        raise HTTPException(status_code=409, detail="导出文件尚未准备完成")
    path = Path(job["file_path"]).resolve()
    try:
        path.relative_to(EXPORT_ROOT)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="导出路径无效") from exc
    return FileResponse(path, media_type="application/zip", filename=job.get("file_name") or path.name)


@app.post("/api/exports/{export_id}/script")
def export_download_script(export_id: str, user: dict[str, Any] = Depends(workspace_user), request: Request = None):
    job = _export_job_for_user(export_id, user["user_id"])
    if job["status"] != "Ready":
        raise HTTPException(status_code=409, detail="导出文件尚未准备完成")
    token = _create_export_token(export_id, user["user_id"])
    # Only configured origins may receive the download token. Keep callbacks internal.
    base = PLATFORM_PUBLIC_URL
    if EXPORT_PUBLIC_URL and request and str(request.base_url).rstrip("/") == EXPORT_PUBLIC_URL:
        base = EXPORT_PUBLIC_URL
    url = f"{base}/api/download-exports/{quote(export_id)}?token={quote(token)}"
    filename = job.get("file_name") or f"{export_id}.zip"
    script = f'''#!/usr/bin/env python3
"""Galaxy platform export downloader. Token expires after 24 hours."""
import argparse
import hashlib
import pathlib
import shutil
import urllib.request
import zipfile

URL = {url!r}
EXPECTED_SHA256 = {str(job.get('sha256') or '')!r}
DEFAULT_NAME = {filename!r}

parser = argparse.ArgumentParser()
parser.add_argument("--output-dir", default="downloads", help="Parent directory for this isolated export batch")
parser.add_argument("--archive-only", action="store_true", help="Keep the ZIP without extracting it")
parser.add_argument("--overwrite", action="store_true", help="Explicitly replace this exact export batch")
args = parser.parse_args()
output_dir = pathlib.Path(args.output_dir).expanduser().resolve()
target = output_dir / DEFAULT_NAME
bundle_dir = output_dir / pathlib.Path(DEFAULT_NAME).stem
existing = [path for path in (target, bundle_dir) if path.exists()]
if existing and not args.overwrite:
    names = ", ".join(str(path) for path in existing)
    raise SystemExit(f"Refusing to overwrite existing export: {{names}}. Use --overwrite explicitly.")
output_dir.mkdir(parents=True, exist_ok=True)
if args.overwrite:
    if target.is_file():
        target.unlink()
    if bundle_dir.is_dir():
        shutil.rmtree(bundle_dir)
partial = target.with_suffix(target.suffix + ".part")
partial.unlink(missing_ok=True)
hasher = hashlib.sha256()
with urllib.request.urlopen(URL, timeout=120) as response, partial.open("wb") as handle:
    while True:
        chunk = response.read(1024 * 1024)
        if not chunk:
            break
        handle.write(chunk)
        hasher.update(chunk)
digest = hasher.hexdigest()
if EXPECTED_SHA256 and digest != EXPECTED_SHA256:
    partial.unlink(missing_ok=True)
    raise SystemExit(f"SHA256 mismatch: {{digest}}")
partial.replace(target)
print(f"Downloaded export batch to {{target}} (sha256={{digest}})")
if not args.archive_only:
    bundle_dir.mkdir(parents=True, exist_ok=False)
    root = bundle_dir.resolve()
    with zipfile.ZipFile(target) as archive:
        for member in archive.infolist():
            destination = (root / member.filename).resolve()
            if root not in destination.parents and destination != root:
                raise SystemExit(f"Unsafe archive member: {{member.filename}}")
        archive.extractall(bundle_dir)
    print(f"Extracted isolated export batch to {{bundle_dir}}")
'''
    headers = {"Content-Disposition": f'attachment; filename="download_{export_id}.py"'}
    return Response(script, media_type="text/x-python; charset=utf-8", headers=headers)


@app.delete("/api/exports/{export_id}/tokens")
def revoke_export_tokens(export_id: str, user: dict[str, Any] = Depends(workspace_user)) -> dict[str, Any]:
    _export_job_for_user(export_id, user["user_id"])
    stamp = now()
    with connect() as conn:
        cursor = conn.execute(
            """UPDATE export_tokens SET revoked_at=?
               WHERE export_id=? AND created_by=? AND revoked_at IS NULL""",
            (stamp, export_id, user["user_id"]),
        )
    return {"export_id": export_id, "revoked": cursor.rowcount, "revoked_at": stamp}


def artifact_response(path_value: str, download: bool) -> FileResponse:
    resolved = storage_path(path_value)
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(
        resolved,
        media_type=mimetypes.guess_type(resolved.name)[0],
        filename=resolved.name if download else None,
        content_disposition_type="attachment" if download else "inline",
    )


@lru_cache(maxsize=512)
def _list_jpeg(path: Path, mtime_ns: int, size: int) -> bytes:
    # File metadata invalidates cached thumbnails after preview regeneration.
    with Image.open(path) as image:
        image.thumbnail((256, 160), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        image.convert("RGB").save(output, "JPEG", quality=83)
        return output.getvalue()


def list_thumbnail(path_value: str) -> Response:
    # The caller has already checked project access and source membership.
    path = storage_path(path_value)
    try:
        stat = path.stat()
        content = _list_jpeg(path, stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError):
        return artifact_response(path_value, False)
    return Response(content, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300", "Vary": "Cookie"})


@app.get("/api/projects/{project_id}/targets/{galaxy_id}/sources/{source_version_id}/galfits-preview")
def multiband_source_preview(
    project_id: str,
    galaxy_id: str,
    source_version_id: str,
    user: dict[str, Any] = Depends(workspace_user),
    compact: bool = False,
) -> Response:
    accessible_project(project_id, user["user_id"])
    with connect() as conn:
        source = conn.execute(
            """SELECT sv.storage_dir FROM galaxy_targets gt
               JOIN source_versions sv ON sv.source_version_id=gt.current_source_version_id
               WHERE gt.project_id=? AND gt.galaxy_id=? AND sv.source_version_id=?
                 AND gt.data_type='multi_band' AND gt.is_deleted=0""",
            (project_id, galaxy_id, source_version_id),
        ).fetchone()
    if not source:
        raise HTTPException(status_code=404, detail="多波段源数据版本不存在")
    preview = render_multiband_preview(storage_path(source["storage_dir"]))
    if preview["status"] != "success":
        raise HTTPException(status_code=422, detail=preview["error"])
    if compact:
        return list_thumbnail(preview["path"])
    return artifact_response(preview["path"], download=False)


@app.get(
    "/api/projects/{project_id}/targets/{galaxy_id}/sources/{source_version_id}/artifacts/{requested_artifact_id}"
)
def source_artifact(
    project_id: str,
    galaxy_id: str,
    source_version_id: str,
    requested_artifact_id: str,
    download: bool = False,
    user: dict[str, Any] = Depends(workspace_user),
    compact: bool = False,
):
    accessible_project(project_id, user["user_id"])
    with connect() as conn:
        source = conn.execute(
            """SELECT sv.* FROM source_versions sv
               JOIN galaxy_targets gt ON gt.project_id=sv.project_id AND gt.galaxy_id=sv.galaxy_id
               WHERE sv.source_version_id=? AND sv.project_id=? AND sv.galaxy_id=?""",
            (source_version_id, project_id, galaxy_id),
        ).fetchone()
    if not source:
        raise HTTPException(status_code=404, detail="源数据版本不存在")
    candidates = [
        str(item["path"])
        for item in parse_json(source["files_json"], [])
        if isinstance(item, dict) and item.get("path")
    ]
    if source["thumbnail_path"]:
        candidates.append(str(source["thumbnail_path"]))
    for path_value in dict.fromkeys(candidates):
        if artifact_id(source_version_id, path_value) == requested_artifact_id:
            if compact and not download and path_value == source["thumbnail_path"]:
                return list_thumbnail(path_value)
            return artifact_response(path_value, download)
    raise HTTPException(status_code=404, detail="文件不存在或不属于该源数据版本")


@lru_cache(maxsize=192)
def _review_preview(path: Path, modified_ns: int, size: int) -> tuple[bytes, str]:
    """Bound the review canvas payload without altering scientific source files."""
    with Image.open(path) as image:
        image.thumbnail((1050, 820), Image.Resampling.LANCZOS)
        if image.mode in ("RGBA", "LA") or "transparency" in image.info:
            rgba = image.convert("RGBA")
            rgb = Image.new("RGB", rgba.size, "white")
            rgb.paste(rgba, mask=rgba.getchannel("A"))
        else:
            rgb = image.convert("RGB")
        out = io.BytesIO()
        try:
            rgb.save(out, "WEBP", quality=84, method=3)
            return out.getvalue(), "image/webp"
        except KeyError:
            rgb.save(out, "JPEG", quality=86)
            return out.getvalue(), "image/jpeg"


def review_preview(path_value: str) -> Response:
    path = storage_path(path_value)
    try:
        stat = path.stat()
        if stat.st_size > 65536:
            content, mime = _review_preview(path, stat.st_mtime_ns, stat.st_size)
            if len(content) < stat.st_size:
                return Response(content, media_type=mime, headers={"Cache-Control": "private, max-age=300", "Vary": "Cookie"})
    except (OSError, ValueError, Image.DecompressionBombError):
        pass
    return artifact_response(path_value, False)


@app.get(
    "/api/projects/{project_id}/targets/{galaxy_id}/nodes/{node_id}/artifacts/{requested_artifact_id}"
)
def node_artifact(
    project_id: str,
    galaxy_id: str,
    node_id: str,
    requested_artifact_id: str,
    download: bool = False,
    user: dict[str, Any] = Depends(workspace_user),
    preview: bool = False,
):
    accessible_project(project_id, user["user_id"])
    with connect() as conn:
        node = conn.execute(
            """SELECT * FROM result_nodes
               WHERE node_id=? AND project_id=? AND galaxy_id=?""",
            (node_id, project_id, galaxy_id),
        ).fetchone()
    if not node:
        raise HTTPException(status_code=404, detail="拟合节点不存在")
    candidates = []
    for field in ("input_dir_file_list", "output_dir_file_list"):
        candidates.extend(
            str(item["path"])
            for item in parse_json(node[field], [])
            if isinstance(item, dict) and item.get("path")
        )
    for path_value in dict.fromkeys(candidates):
        if artifact_id(node_id, path_value) == requested_artifact_id:
            if preview and not download and Path(path_value).suffix.lower() in {".png", ".jpg", ".jpeg"}:
                return review_preview(path_value)
            return artifact_response(path_value, download)
    raise HTTPException(status_code=404, detail="文件不存在或不属于该拟合节点")


@app.get("/api/files")
def files(path: str, download: bool = False, user: dict[str, Any] = Depends(workspace_user)):
    # Absolute-path file access is intentionally retired.  All clients must
    # resolve an artifact through its project/target/source-or-node identity.
    raise HTTPException(status_code=410, detail="路径式文件接口已停用，请使用 artifact ID 文件接口")


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "database": "sqlite", "storage": str(STORAGE_ROOT), "fit_execution_mode": FIT_EXECUTION_MODE, "communication_service_url": COMMUNICATION_SERVICE_URL, "chat_service_url": CHAT_SERVICE_URL}
