"""
认证安全模块：密码哈希 + JWT 签发/校验

选型说明（为什么不用 passlib）：
  passlib[bcrypt] 与 bcrypt>=4.1 存在已知兼容问题（__about__ 移除导致告警/异常）。
  本项目直接使用 bcrypt 官方 API，依赖更少、行为更可控。

  JWT 使用 PyJWT（RFC 7519 标准实现，活跃维护），自动校验 exp 过期。

职责：
  - hash_password / verify_password：bcrypt 单向哈希
  - create_access_token：签发带 sub(用户ID) / role / exp 的 JWT
  - decode_access_token：校验签名与过期，返回 payload
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import bcrypt
import jwt

from .config import Settings, get_jwt_secret, get_settings

# JWT audience，防止 token 被其他系统误用
JWT_AUDIENCE = "enterprise-rag-api"
JWT_ISSUER = "enterprise-rag-assistant"


def hash_password(plain: str) -> str:
    """bcrypt 哈希密码（含随机盐）。"""
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    """校验明文密码与哈希是否匹配。哈希为空时返回 False。"""
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def create_access_token(
    user_id: str,
    role: str,
    expires_delta: Optional[timedelta] = None,
    settings: Optional[Settings] = None,
) -> str:
    """签发 JWT。payload 含 sub / role / iat / exp / aud / iss。"""
    s = settings or get_settings()
    now = datetime.now(timezone.utc)
    expire = now + (
        expires_delta
        or timedelta(minutes=s.access_token_expire_minutes)
    )
    payload: dict[str, Any] = {
        "sub": user_id,
        "role": role,
        "iat": now,
        "exp": expire,
        "aud": JWT_AUDIENCE,
        "iss": JWT_ISSUER,
    }
    return jwt.encode(
        payload,
        get_jwt_secret(s),
        algorithm=s.jwt_algorithm,
    )


def decode_access_token(token: str, settings: Optional[Settings] = None) -> dict[str, Any]:
    """
    校验并解析 JWT。签名错误/过期/aud 不匹配都会抛 jwt.PyJWTError。
    调用方应捕获并转换为 401。
    """
    s = settings or get_settings()
    return jwt.decode(
        token,
        get_jwt_secret(s),
        algorithms=[s.jwt_algorithm],
        audience=JWT_AUDIENCE,
        issuer=JWT_ISSUER,
    )


# ---------------------------------------------------------------------------
# 文件名安全
# ---------------------------------------------------------------------------

def sanitize_filename(filename: str) -> str:
    """
    清洗上传文件名，防御路径穿越（../../etc/passwd）与绝对路径注入。

    策略：
      - 只取 basename，丢弃任何目录部分（兼容 Windows \\ 与 Unix /）
      - 白名单字符：中文、字母、数字、点、下划线、连字符、空格
      - 去掉前导点（防隐藏文件），空结果拒绝
    """
    import re
    if not filename:
        raise ValueError("文件名不能为空")
    # 统一分隔符后取末段
    base = filename.replace("\\", "/").split("/")[-1]
    # 白名单过滤
    cleaned = re.sub(r"[^\w\u4e00-\u9fff.\- ]", "", base, flags=re.UNICODE)
    cleaned = cleaned.strip().lstrip(".")
    if not cleaned:
        raise ValueError("文件名不合法")
    return cleaned


def validate_extension(filename: str, allowed: set[str]) -> None:
    """校验文件扩展名在白名单内（大小写不敏感）。"""
    from pathlib import Path
    ext = Path(filename).suffix.lower()
    if ext not in allowed:
        raise ValueError(f"不支持的文件类型: {ext or '(无扩展名)'}")
