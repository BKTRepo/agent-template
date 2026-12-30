"""平台口令策略。"""
import re
import secrets

from fastapi import HTTPException

PASSWORD_HINT = "密码须为 12 至 128 位，包含大小写字母、数字、符号中的至少三类"
LOGIN_DENIED = "账号或密码错误，或账号暂时无法登录"
def strong_password(value: str) -> bool:
    if not 12 <= len(value) <= 128 or len(set(value)) < 5:
        return False
    # 部署工具生成的长随机十六进制密钥也是有效口令。
    if re.fullmatch(r"[a-fA-F0-9]{32,128}", value) and len(set(value.lower())) >= 10:
        return True
    return sum(bool(re.search(pattern, value)) for pattern in
               (r"[A-Z]", r"[a-z]", r"[0-9]", r"[^\w\s]|_")) >= 3


def require_strong_password(value: str) -> None:
    if not strong_password(value):
        raise HTTPException(400, PASSWORD_HINT)


def random_password() -> str:
    return "Aa9!" + secrets.token_urlsafe(32)
