"""Local password policy and Argon2id helpers."""

from __future__ import annotations

import re

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHash, VerificationError, VerifyMismatchError

from app.api.errors import AppError

_PASSWORD_HASHER = PasswordHasher()
_SPECIAL_CHARACTER = re.compile(r"[^A-Za-z0-9]")


def normalize_username(value: str) -> str:
    normalized = value.strip().lower()
    if not normalized or len(normalized) > 128:
        raise AppError("USERNAME_INVALID", "Username is invalid", status_code=422)
    if any(char.isspace() for char in normalized):
        raise AppError("USERNAME_INVALID", "Username is invalid", status_code=422)
    return normalized


def validate_password(password: str, *, minimum_length: int) -> None:
    if (
        len(password) < minimum_length
        or not any(char.islower() for char in password)
        or not any(char.isupper() for char in password)
        or not any(char.isdigit() for char in password)
        or _SPECIAL_CHARACTER.search(password) is None
    ):
        raise AppError(
            "PASSWORD_POLICY_VIOLATION",
            "Password does not meet the required policy",
            status_code=422,
        )


def hash_password(password: str) -> str:
    return _PASSWORD_HASHER.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _PASSWORD_HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHash):
        return False
