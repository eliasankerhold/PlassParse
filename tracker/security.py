"""Password handling for the reset function: salted PBKDF2-HMAC-SHA256 hash in a small JSON file."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import tempfile

ITERATIONS = 600_000


class PasswordError(Exception):
    pass


def _hash(password: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)


def password_is_set(path: str) -> bool:
    return os.path.isfile(path)


def verify_password(path: str, password: str) -> bool:
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        salt = base64.b64decode(d["salt"])
        expected = base64.b64decode(d["hash"])
        it = int(d["iterations"])
    except (OSError, ValueError, KeyError):
        raise PasswordError("Password file missing or unreadable")
    return hmac.compare_digest(_hash(password, salt, it), expected)


def set_password(path: str, new_password: str, old_password: str = None) -> None:
    """Create/replace the password file. If one exists, the old password must be given."""
    if len(new_password) < 6:
        raise PasswordError("Password must have at least 6 characters")
    if password_is_set(path):
        if old_password is None or not verify_password(path, old_password):
            raise PasswordError("Current password is wrong")
    salt = secrets.token_bytes(16)
    data = {"algo": "pbkdf2_sha256", "iterations": ITERATIONS,
            "salt": base64.b64encode(salt).decode(),
            "hash": base64.b64encode(_hash(new_password, salt, ITERATIONS)).decode()}
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
