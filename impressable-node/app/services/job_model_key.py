"""An account's own model key, sealed for one job, on its way to the worker (alpha plan M2.10).

The worker has no database: it reads a job from Redis and its photos from the object store. A job that
runs on its owner's key needs that key, so the control plane puts it in Redis for that job only:

- sealed with ``OWN_KEY_SEAL_KEY`` (Fernet), a secret the control plane and the worker share and nothing
  else holds. It is a different secret from the one that encrypts keys at rest
  (``PROVIDER_KEY_ENCRYPTION_KEY``), which the worker never has;
- bound to the job: the job id is inside the sealed text, and a token found under another job's name
  is refused;
- short-lived: it expires on its own, and the worker removes it when the job ends.

The key is in the clear only in the memory of the process that seals it and the worker that uses it.
It is never logged: nothing here formats the key or the token into a message.

The Redis name starts with ``capture_job`` and only ``SET``, ``GET`` and ``EXPIRE`` are used, which is
what the worker's Redis user is allowed (``deploy/home/redis-users.acl.example``;
``tests/test_redis_worker_acl.py`` pins it).
"""

from __future__ import annotations

import json
import logging
import os
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from app.services import job_store

logger = logging.getLogger(__name__)

# Long enough for a job that waits behind others and then runs; the worker removes it sooner.
SEAL_SECONDS = 24 * 3600


def _name(job_id: str) -> str:
    return f"capture_job_model_key:{job_id}"


def _seal_key() -> Optional[Fernet]:
    raw = os.getenv("OWN_KEY_SEAL_KEY", "").strip()
    if not raw:
        return None
    try:
        return Fernet(raw.encode())
    except (ValueError, TypeError):
        return None


def available() -> bool:
    """Whether this process can seal or unseal at all."""
    return _seal_key() is not None


def seal(job_id: str, key: str) -> bool:
    """Put ``key`` in Redis for ``job_id``, sealed. False when it could not be done; never raises."""
    cipher = _seal_key()
    if cipher is None:
        logger.error("own-key seal is not configured (OWN_KEY_SEAL_KEY); job %s will pause at the worker", job_id)
        return False
    try:
        redis = job_store._get_redis()
        if redis is None:
            return False
        token = cipher.encrypt(json.dumps({"job_id": job_id, "key": key}).encode()).decode()
        redis.set(_name(job_id), token, ex=SEAL_SECONDS)
        return True
    except Exception as exc:  # noqa: BLE001 - the class only: a message could carry the request
        logger.error("own-key seal could not be written for job %s (%s)", job_id, type(exc).__name__)
        return False


def unseal(job_id: str) -> Optional[str]:
    """The key sealed for ``job_id``, or None: nothing there, expired, tampered, or meant for another job."""
    cipher = _seal_key()
    if cipher is None:
        return None
    try:
        redis = job_store._get_redis()
        token = redis.get(_name(job_id)) if redis is not None else None
        if not token:
            return None
        sealed = json.loads(cipher.decrypt(token.encode() if isinstance(token, str) else token, ttl=SEAL_SECONDS + 3600))
        if sealed.get("job_id") != job_id or not isinstance(sealed.get("key"), str):
            return None
        return sealed["key"]
    except (InvalidToken, ValueError, TypeError):
        return None
    except Exception as exc:  # noqa: BLE001
        logger.error("own-key seal could not be read for job %s (%s)", job_id, type(exc).__name__)
        return None


def forget(job_id: str) -> None:
    """Remove the sealed key. Best effort: it expires by itself anyway."""
    try:
        redis = job_store._get_redis()
        if redis is not None:
            redis.expire(_name(job_id), 0)
    except Exception as exc:  # noqa: BLE001
        logger.warning("own-key seal could not be removed for job %s (%s)", job_id, type(exc).__name__)
