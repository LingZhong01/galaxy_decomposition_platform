from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


PURPOSES = ("fit_agent", "mcp_analysis", "review_chat")
PURPOSE_META = {
    "fit_agent": {
        "label": "拟合 Agent 主流程",
        "default_format": "anthropic",
        "supported_formats": ("anthropic", "openai"),
        "description": "驱动 MCP 拟合工作流、轮次决策和最终审计。",
    },
    "mcp_analysis": {
        "label": "MCP 图像分析",
        "default_format": "openai",
        "supported_formats": ("openai", "gemini", "vertex"),
        "description": "供 component analysis、Fourier analysis 等视觉分析工具使用。",
    },
    "review_chat": {
        "label": "批量审核对话",
        "default_format": "anthropic",
        "supported_formats": ("anthropic", "openai", "gemini"),
        "description": "供 Fit Task 审核页面中的持续对话使用。",
    },
}


def key_file_path(runtime_root: Path) -> Path:
    configured = os.getenv("MODEL_SETTINGS_KEY_FILE", "").strip()
    return Path(configured).expanduser().resolve() if configured else runtime_root / "model-settings.key"


def ensure_key_file(runtime_root: Path) -> Path:
    path = key_file_path(runtime_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_bytes(Fernet.generate_key())
        path.chmod(0o600)
    return path


def _fernet(runtime_root: Path) -> Fernet:
    return Fernet(ensure_key_file(runtime_root).read_bytes().strip())


def encrypt_secret(value: str, runtime_root: Path) -> str:
    return _fernet(runtime_root).encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(value: str | None, runtime_root: Path) -> str:
    if not value:
        return ""
    try:
        return _fernet(runtime_root).decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise RuntimeError("模型 API Key 无法解密，请重新保存该项设置") from exc


def encrypt_profile(profile: dict[str, Any], runtime_root: Path) -> str:
    payload = json.dumps(profile, ensure_ascii=False, separators=(",", ":"))
    return _fernet(runtime_root).encrypt(payload.encode("utf-8")).decode("ascii")


def profile_fingerprint(profile: dict[str, Any]) -> str:
    payload = json.dumps(profile, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def public_setting(row: dict[str, Any] | None, purpose: str) -> dict[str, Any]:
    meta = PURPOSE_META[purpose]
    return {
        "purpose": purpose,
        **meta,
        "api_format": (row or {}).get("api_format") or meta["default_format"],
        "base_url": (row or {}).get("base_url", ""),
        "model_name": (row or {}).get("model_name", ""),
        "has_api_key": bool((row or {}).get("api_key_encrypted")),
        "updated_at": (row or {}).get("updated_at"),
        "tested_at": (row or {}).get("tested_at"),
        "test_status": (row or {}).get("test_status"),
        "test_message": (row or {}).get("test_message"),
    }
