"""Live verification of gpt's blocking finding (wo20260822F).

Run: .venv/bin/python scripts/verify_session_ownership.py
Exits nonzero on any failure.
"""

import io
import sys

import numpy as np
from PIL import Image

from app.api import routes_premium_grading
import app.core.permissions as perms
from app.services.premium_pipeline import _sessions


def good_image(w=1000, h=1500, seed=7):
    arr = np.random.RandomState(seed).randint(80, 220, (h, w, 3), dtype=np.uint8)
    b = io.BytesIO()
    Image.fromarray(arr).save(b, format="JPEG", quality=95)
    return b.getvalue()


def install_stub(uid):
    async def _user(request=None, credentials=None):
        return {"user_id": uid, "sub": uid, "email": f"{uid}@localhost"}

    async def _account(request=None, credentials=None):
        from app.models.subscription import SubscriptionTier, UserAccount

        return UserAccount(
            user_id=uid, email=f"{uid}@localhost", tier=SubscriptionTier.PRO
        )

    routes_premium_grading.get_current_user = _user
    perms.get_current_user = _account


def main():
    from fastapi.testclient import TestClient

    client = TestClient(app := __import__("app.main", fromlist=["app"]).app)
    install_stub("real-owner")

    r = client.get("/grading-pipeline/session/gpt-verify-1")
    assert r.status_code == 200, r.status_code
    assert "gpt-verify-1" not in _sessions, "status probe created a session"
    print("1. status probe: 200 default, no session stored")

    r = client.post(
        "/grading-pipeline/sessions/gpt-verify-1/switch-plan",
        json={"to": "slab_v1"},
    )
    assert r.status_code == 404, r.status_code
    assert "gpt-verify-1" not in _sessions, "switch created a session"
    print("2. switch on unseen comic: 404, no side effect")

    r = client.post(
        "/grading-pipeline/upload",
        files={"file": ("front.jpg", good_image(), "image/jpeg")},
        data={
            "comic_id": "gpt-verify-1",
            "view": "front_flat",
            "slot_plan": "raw_premium_v2",
            "series_name": "Test",
            "issue_number": "1",
        },
    )
    assert r.status_code == 200, r.json()
    sess = _sessions["gpt-verify-1"]
    assert sess["user_id"] == "real-owner", sess.get("user_id")
    assert sess["slot_plan"] == "raw_premium_v2"
    print(f"3. upload: 200, owner={sess['user_id']}, plan={sess['slot_plan']}")

    r = client.post(
        "/grading-pipeline/sessions/gpt-verify-1/switch-plan",
        json={"to": "slab_v1"},
    )
    assert r.status_code == 200, r.json()
    print("4. owner switch raw->slab: 200")

    install_stub("attacker")
    r = client.post(
        "/grading-pipeline/sessions/gpt-verify-1/switch-plan",
        json={"to": "raw_premium_v2"},
    )
    assert r.status_code == 404, r.status_code
    print("5. foreign switch attempt on owned session: 404")

    print("ALL PASS: gpt blocking finding closed, verified live")


if __name__ == "__main__":
    sys.exit(main())
