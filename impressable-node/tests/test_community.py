from fastapi.testclient import TestClient

from app.api.routes_community import community_results
from app.main import app

client = TestClient(app)


def test_submit_result():
    # Clear previous results
    community_results.clear()

    payload = {
        "hashed_user_id": "test_hash_123",
        "defect_type": "corner_crease",
        "before_grade": 8.0,
        "after_grade": 9.0,
        "press_outcome": "improved",
        "timestamp": "2023-01-01T00:00:00",
    }

    response = client.post("/community/result", json=payload)
    assert response.status_code == 201
    assert response.json()["status"] == "success"
    assert response.json()["count"] == 1

    # Verify stored
    assert len(community_results) == 1
    assert community_results[0].defect_type == "corner_crease"


def test_get_stats():
    # Setup data via API to ensure proper Pydantic object creation
    community_results.clear()

    client.post(
        "/community/result",
        json={
            "hashed_user_id": "u1",
            "defect_type": "corner_crease",
            "before_grade": 8.0,
            "after_grade": 9.0,
            "press_outcome": "improved",
            "timestamp": "2023-01-01T00:00:00",
        },
    )
    client.post(
        "/community/result",
        json={
            "hashed_user_id": "u2",
            "defect_type": "corner_crease",
            "before_grade": 9.0,
            "after_grade": 9.0,
            "press_outcome": "same",
            "timestamp": "2023-01-01T00:00:00",
        },
    )

    # Test aggregate stats
    response = client.get("/community/stats?defect_type=corner_crease")
    assert response.status_code == 200
    data = response.json()

    assert data["sample_size"] == 2
    assert data["success_rate"] == 0.5  # 1 improved out of 2
    assert (
        data["avg_grade_improvement"] == 1.0
    )  # (1.0 + 0) / 1 improved? No, logic was avg of improved only?
    # Logic check:
    # grade_deltas = []
    # if r.after_grade > r.before_grade: grade_deltas.append(...)
    # avg = sum / len
    # So only improved items contribute to avg improvement.
    # Item 1: 9.0 - 8.0 = 1.0. Item 2: 9.0 - 9.0 = 0 (not >).
    # So avg should be 1.0.

    assert data["avg_grade_improvement"] == 1.0


def test_get_stats_empty():
    community_results.clear()
    response = client.get("/community/stats?defect_type=non_existent")
    assert response.status_code == 200
    data = response.json()
    assert data["sample_size"] == 0
    assert data["success_rate"] == 0
