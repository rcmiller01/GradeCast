#!/usr/bin/env python
"""Submit five generated JPEGs through the public intake contract."""

from __future__ import annotations

import hashlib
import io
import os
import uuid

import requests
from PIL import Image


base_url = os.environ["CAPTURE_SMOKE_BASE_URL"].rstrip("/")
email = os.environ["CAPTURE_SMOKE_EMAIL"]
password = os.environ["CAPTURE_SMOKE_PASSWORD"]
login = requests.post(
    f"{base_url}/api/auth/login",
    json={"email": email, "password": password, "client_type": "android"},
    timeout=30,
)
login.raise_for_status()
token = login.json()["access_token"]
headers = {"Authorization": f"Bearer {token}"}
client_id = f"synthetic-smoke-{uuid.uuid4()}"
created = requests.post(
    f"{base_url}/capture-submissions",
    headers=headers,
    json={"client_submission_id": client_id, "capture_plan": "raw_premium_v2"},
    timeout=30,
)
created.raise_for_status()
submission_id = created.json()["submission_id"]

slots = ["front_flat", "back_flat", "front_angled", "back_angled", "centerfold"]
for index, slot in enumerate(slots):
    image = Image.new("RGB", (1200, 1800), (30 + index * 25, 80, 120))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=92)
    raw = buffer.getvalue()
    response = requests.put(
        f"{base_url}/capture-submissions/{submission_id}/slots/{slot}",
        headers=headers,
        data={"client_asset_id": f"{client_id}-{slot}", "metadata_json": "{}"},
        files={"file": (f"{slot}.jpg", raw, "image/jpeg")},
        timeout=120,
    )
    response.raise_for_status()
    receipt = response.json()
    assert receipt["sha256"] == hashlib.sha256(raw).hexdigest()
    assert receipt["byte_size"] == len(raw)

complete = requests.post(
    f"{base_url}/capture-submissions/{submission_id}/complete",
    headers=headers,
    timeout=30,
)
complete.raise_for_status()
print(
    f"synthetic submission={submission_id} job={complete.json()['job_id']} "
    f"manifest_sha256={complete.json()['manifest_sha256']}"
)
