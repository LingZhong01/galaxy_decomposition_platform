from __future__ import annotations

import base64
import json
import time
from typing import Any
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding


REQUIRED_FIELDS = ("project_id", "client_email", "private_key", "token_uri")
CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"


def parse_service_account(value: str) -> dict[str, str]:
    try:
        payload = json.loads(value)
    except json.JSONDecodeError as exc:
        raise ValueError("Service Account 凭据不是有效 JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("Service Account 凭据必须是 JSON 对象")
    missing = [name for name in REQUIRED_FIELDS if not str(payload.get(name) or "").strip()]
    if missing:
        raise ValueError(f"Service Account 凭据缺少字段：{', '.join(missing)}")
    if payload.get("type") not in (None, "service_account"):
        raise ValueError("凭据 type 必须为 service_account")
    return {str(key): str(value) for key, value in payload.items() if value is not None}


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def service_account_access_token(value: str, *, timeout: int = 45) -> tuple[str, dict[str, str]]:
    credential = parse_service_account(value)
    now = int(time.time())
    header = {"alg": "RS256", "typ": "JWT", "kid": credential.get("private_key_id", "")}
    claims = {
        "iss": credential["client_email"],
        "scope": CLOUD_PLATFORM_SCOPE,
        "aud": credential["token_uri"],
        "iat": now,
        "exp": now + 3600,
    }
    signing_input = (
        f"{_b64url(json.dumps(header, separators=(',', ':')).encode())}."
        f"{_b64url(json.dumps(claims, separators=(',', ':')).encode())}"
    ).encode("ascii")
    try:
        private_key = serialization.load_pem_private_key(
            credential["private_key"].encode("utf-8"), password=None
        )
        signature = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    except (ValueError, TypeError) as exc:
        raise ValueError("Service Account private_key 无法解析") from exc
    assertion = f"{signing_input.decode('ascii')}.{_b64url(signature)}"
    body = urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        }
    ).encode("ascii")
    request = Request(
        credential["token_uri"],
        data=body,
        headers={"content-type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urlopen(request, timeout=timeout) as response:
        result = json.loads(response.read().decode("utf-8", errors="replace"))
    access_token = str(result.get("access_token") or "")
    if not access_token:
        raise RuntimeError("Google OAuth 未返回 access_token")
    return access_token, credential


def vertex_openai_base_url(api_root: str, project_id: str) -> str:
    root = api_root.strip().rstrip("/")
    if "/projects/" in root and root.endswith("/endpoints/openapi"):
        return root
    parsed = urlparse(root)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Vertex API URL 必须是有效的 http(s) 地址")
    hostname = parsed.hostname or ""
    location = "global"
    marker = "-aiplatform.googleapis.com"
    if hostname.endswith(marker):
        location = hostname[: -len(marker)] or "global"
    return (
        f"{root}/v1beta1/projects/{quote(project_id, safe='')}/locations/"
        f"{quote(location, safe='')}/endpoints/openapi"
    )


def vertex_model_name(value: str) -> str:
    value = value.strip()
    return value if "/" in value else f"google/{value}"
