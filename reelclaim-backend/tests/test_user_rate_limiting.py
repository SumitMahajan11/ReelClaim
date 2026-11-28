import time
import uuid
import pytest
from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient

from app.main import app
from app.auth import reset_user_rate_limits, check_user_rate_limit
from app.models import ExtractionResponse, CrawlResponse, CheckResponse, ScoreBreakdown

client = TestClient(app)

@pytest.fixture(autouse=True)
def cleanup_rate_limits():
    reset_user_rate_limits()
    yield
    reset_user_rate_limits()

def test_user_rate_limit_exceeded_returns_429():
    """
    Exceeding the per-user rate limit without BYOK returns HTTP 429
    with a clear Retry-After header and informative error message.
    """
    user_id = f"test_usr_{uuid.uuid4().hex[:8]}"

    # Mock pipeline extraction without external network calls
    mock_extract = ExtractionResponse(
        caption="Fast track python course at pydev.io",
        promoted_site=None,
        claims=[]
    )

    with patch("app.main.extract_claims", return_value=mock_extract), \
         patch("app.auth.DEFAULT_USER_RATE_LIMIT_PER_HOUR", 3), \
         patch("app.auth.USER_RATE_LIMIT_WINDOW_SECONDS", 3600):

        # Requests 1, 2, 3 should succeed
        for i in range(3):
            resp = client.post(
                "/audit-reel",
                json={"caption": "Fast track python course at pydev.io"},
                headers={"X-User-ID": user_id}
            )
            assert resp.status_code == 200, f"Request {i+1} failed with {resp.status_code}: {resp.text}"

        # Request 4 exceeds limit (limit=3) -> must return HTTP 429
        resp_blocked = client.post(
            "/audit-reel",
            json={"caption": "Fast track python course at pydev.io"},
            headers={"X-User-ID": user_id}
        )
        assert resp_blocked.status_code == 429
        data = resp_blocked.json()
        assert "Rate limit exceeded" in data["detail"]
        assert "3 audits per hour" in data["detail"]
        assert "Retry-After" in resp_blocked.headers
        retry_after = int(resp_blocked.headers["Retry-After"])
        assert retry_after > 0
        assert retry_after <= 3600

def test_user_rate_limit_resets_after_window():
    """
    After the rate limit window elapses, the counter resets and new requests succeed.
    """
    user_id = f"test_usr_reset_{uuid.uuid4().hex[:8]}"

    mock_extract = ExtractionResponse(
        caption="Learn programming fast at codehub.org",
        promoted_site=None,
        claims=[]
    )

    # Use a small window of 1 second and limit of 2 requests
    with patch("app.main.extract_claims", return_value=mock_extract), \
         patch("app.auth.DEFAULT_USER_RATE_LIMIT_PER_HOUR", 2), \
         patch("app.auth.USER_RATE_LIMIT_WINDOW_SECONDS", 1):

        # 2 requests succeed
        resp1 = client.post("/audit-reel", json={"caption": "test 1"}, headers={"X-User-ID": user_id})
        assert resp1.status_code == 200

        resp2 = client.post("/audit-reel", json={"caption": "test 2"}, headers={"X-User-ID": user_id})
        assert resp2.status_code == 200

        # 3rd request immediately blocked
        resp3 = client.post("/audit-reel", json={"caption": "test 3"}, headers={"X-User-ID": user_id})
        assert resp3.status_code == 429
        assert "Retry-After" in resp3.headers

        # Wait out the 1-second window + buffer
        time.sleep(1.15)

        # 4th request must succeed after window resets
        resp4 = client.post("/audit-reel", json={"caption": "test 4 after reset"}, headers={"X-User-ID": user_id})
        assert resp4.status_code == 200, f"Expected reset to allow request, got {resp4.status_code}: {resp4.text}"

def test_byok_bypasses_user_rate_limit():
    """
    A user providing their own BYOK Gemini API key is not blocked by the server rate limit.
    """
    user_id = f"test_usr_byok_{uuid.uuid4().hex[:8]}"
    mock_extract = ExtractionResponse(caption="Special offer", promoted_site=None, claims=[])

    with patch("app.main.extract_claims", return_value=mock_extract), \
         patch("app.auth.DEFAULT_USER_RATE_LIMIT_PER_HOUR", 1), \
         patch("app.auth.USER_RATE_LIMIT_WINDOW_SECONDS", 3600):

        # User exhausts their 1 free server audit
        resp1 = client.post("/audit-reel", json={"caption": "test 1"}, headers={"X-User-ID": user_id})
        assert resp1.status_code == 200

        # 2nd request without BYOK is blocked
        resp2 = client.post("/audit-reel", json={"caption": "test 2"}, headers={"X-User-ID": user_id})
        assert resp2.status_code == 429

        # 3rd request WITH BYOK key bypasses user rate limit
        resp3 = client.post(
            "/audit-reel",
            json={
                "caption": "test 3 with byok",
                "gemini_api_key": "AIzaSyTestValidFormatKeyPlausible12345678"
            },
            headers={"X-User-ID": user_id}
        )
        assert resp3.status_code == 200

def test_different_users_have_isolated_rate_limits():
    """
    User A hitting their limit does not block User B.
    """
    user_a = "usr_alice_123"
    user_b = "usr_bob_456"

    mock_extract = ExtractionResponse(caption="Data science course", promoted_site=None, claims=[])

    with patch("app.main.extract_claims", return_value=mock_extract), \
         patch("app.auth.DEFAULT_USER_RATE_LIMIT_PER_HOUR", 1), \
         patch("app.auth.USER_RATE_LIMIT_WINDOW_SECONDS", 3600):

        # User A makes 1 request
        resp_a1 = client.post("/audit-reel", json={"caption": "Alice req"}, headers={"X-User-ID": user_a})
        assert resp_a1.status_code == 200

        # User A makes 2nd request -> blocked
        resp_a2 = client.post("/audit-reel", json={"caption": "Alice req 2"}, headers={"X-User-ID": user_a})
        assert resp_a2.status_code == 429

        # User B makes their 1st request -> NOT blocked
        resp_b1 = client.post("/audit-reel", json={"caption": "Bob req"}, headers={"X-User-ID": user_b})
        assert resp_b1.status_code == 200
