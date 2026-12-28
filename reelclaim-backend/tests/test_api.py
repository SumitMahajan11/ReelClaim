import json
import sys
from pathlib import Path
from unittest.mock import MagicMock
from fastapi.testclient import TestClient

# Add project root directory to python path
sys.path.insert(0, str(Path(__file__).parent.parent))

from app.main import app

client = TestClient(app)

def test_health_check():
    response = client.get("/")
    assert response.status_code == 200
    assert response.json()["service"] == "ReelClaim Backend"

def test_extract_claims_endpoint(mock_gemini):
    mock_gemini.side_effect = None
    mock_gemini.return_value = MagicMock(
        text=json.dumps({
            "promoted_site": "google.com/careers",
            "claims": [
                {
                    "category": "price",
                    "text": "FREE AI Internship",
                    "confidence": "high",
                    "source_type": "caption",
                },
                {
                    "category": "certificate",
                    "text": "verified certificate",
                    "confidence": "high",
                    "source_type": "caption",
                },
            ],
        })
    )
    payload = {
        "caption": "🔥 FREE AI Internship with verified certificate on google.com/careers"
    }
    response = client.post("/extract-claims", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert "promoted_site" in data
    assert "claims" in data
    assert data["promoted_site"] == "google.com/careers"
