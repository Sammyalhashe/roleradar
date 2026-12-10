import logging

from cryptography.fernet import Fernet, InvalidToken

from roleradar.config import get_settings

log = logging.getLogger(__name__)
_PLAIN_PREFIX = "plain:"
_ENC_PREFIX = "fernet:"


def _fernet() -> Fernet | None:
    key = get_settings().secret_key
    return Fernet(key.encode()) if key else None


def encrypt(value: str) -> str:
    f = _fernet()
    return _ENC_PREFIX + f.encrypt(value.encode()).decode() if f else _PLAIN_PREFIX + value


def decrypt(stored: str | None) -> str | None:
    if not stored:
        return None
    if stored.startswith(_PLAIN_PREFIX):
        return stored.removeprefix(_PLAIN_PREFIX)
    f = _fernet()
    if f is None:
        raise RuntimeError("API key is encrypted but ROLERADAR_SECRET_KEY is not set")
    try:
        return f.decrypt(stored.removeprefix(_ENC_PREFIX).encode()).decode()
    except InvalidToken as e:
        raise RuntimeError("ROLERADAR_SECRET_KEY does not match the key used to encrypt API keys") from e


def mask(value: str | None) -> str | None:
    if not value:
        return None
    return f"{value[:3]}…{value[-4:]}" if len(value) > 10 else "…" + value[-2:]


def warn_if_plaintext() -> None:
    if not get_settings().secret_key:
        log.warning("ROLERADAR_SECRET_KEY not set: API keys are stored unencrypted in the SQLite DB")
