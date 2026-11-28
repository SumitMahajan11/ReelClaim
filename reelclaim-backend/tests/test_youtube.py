import os
import json
import pytest
from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient

from app.main import app
from app.youtube import (
    extract_youtube_video_id,
    is_youtube_url,
    extract_promoted_urls_from_text,
    fetch_youtube_metadata,
    fetch_youtube_transcript,
    fetch_youtube_transcript_details,
    ingest_youtube_short,
    YouTubeIngestResult,
    YouTubeQuotaExceededError,
    YouTubeVideoNotFoundError,
    YouTubeAPIKeyInvalidError,
    YouTubeAPIError
)
from app.models import (
    Claim,
    CheckResponse,
    ScoreBreakdown,
    ClaimVerdict
)

client = TestClient(app)

# ---------------------------------------------------------------------------
# 1. URL & ID Parsing Tests
# ---------------------------------------------------------------------------

def test_extract_youtube_video_id_variants():
    # Standard shorts URL
    assert extract_youtube_video_id("https://www.youtube.com/shorts/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    # Shorts with query parameters
    assert extract_youtube_video_id("https://youtube.com/shorts/dQw4w9WgXcQ?feature=share&si=123") == "dQw4w9WgXcQ"
    # youtu.be shortlink
    assert extract_youtube_video_id("https://youtu.be/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    # Standard watch URL
    assert extract_youtube_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    # Mobile URL
    assert extract_youtube_video_id("https://m.youtube.com/shorts/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    # Direct 11-char ID
    assert extract_youtube_video_id("dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    # Invalid URLs
    assert extract_youtube_video_id("https://instagram.com/reel/Cx12345") is None
    assert extract_youtube_video_id("") is None
    assert extract_youtube_video_id("not-a-youtube-url") is None

def test_is_youtube_url():
    assert is_youtube_url("https://www.youtube.com/shorts/3f5G8kL9XYZ") is True
    assert is_youtube_url("https://youtu.be/3f5G8kL9XYZ") is True
    assert is_youtube_url("https://www.instagram.com/reel/12345") is False
    assert is_youtube_url("Some text without links") is False

def test_extract_promoted_urls_from_text():
    sample_text = (
        "Check out our full course at https://boot.dev/pricing! "
        "Also follow us on https://youtube.com/c/bootdev and https://instagram.com/bootdev. "
        "Get extra discounts at https://courses.example.org/discount"
    )
    urls = extract_promoted_urls_from_text(sample_text)
    assert "https://boot.dev/pricing" in urls
    assert "https://courses.example.org/discount" in urls
    # Social platforms should be filtered out
    assert not any("youtube.com" in u for u in urls)
    assert not any("instagram.com" in u for u in urls)

# ---------------------------------------------------------------------------
# 2. YouTube Data API v3 Metadata Retrieval Tests
# ---------------------------------------------------------------------------

def test_fetch_youtube_metadata_data_api_success():
    video_id = "test_vid_123"
    fake_api_response = {
        "items": [{
            "snippet": {
                "title": "Top 5 Free Coding Bootcamps in 2026",
                "description": "Learn coding with 100% free certificates at https://boot.dev",
                "channelTitle": "TechReviewer",
                "publishedAt": "2026-01-15T10:00:00Z",
                "thumbnails": {
                    "maxres": {"url": "https://i.ytimg.com/vi/test_vid_123/maxresdefault.jpg"},
                    "high": {"url": "https://i.ytimg.com/vi/test_vid_123/hqdefault.jpg"}
                }
            },
            "statistics": {
                "viewCount": "154200"
            }
        }]
    }

    with patch("requests.get") as mock_get:
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = fake_api_response

        meta = fetch_youtube_metadata(video_id, api_key="AIzaSyFakeKey123")
        assert meta["title"] == "Top 5 Free Coding Bootcamps in 2026"
        assert "https://boot.dev" in meta["description"]
        assert meta["channel_title"] == "TechReviewer"
        assert meta["published_at"] == "2026-01-15T10:00:00Z"
        assert meta["view_count"] == 154200
        assert "maxresdefault.jpg" in meta["thumbnail_url"]
        assert meta["source"] == "youtube_data_api_v3"

def test_fetch_youtube_metadata_data_api_quota_exceeded():
    video_id = "test_vid_quota"
    quota_error_response = {
        "error": {
            "code": 403,
            "message": "The request cannot be completed because you have exceeded your quota.",
            "errors": [
                {
                    "message": "The request cannot be completed because you have exceeded your quota.",
                    "domain": "youtube.quota",
                    "reason": "quotaExceeded"
                }
            ]
        }
    }

    with patch("requests.get") as mock_get:
        mock_get.return_value.status_code = 403
        mock_get.return_value.json.return_value = quota_error_response
        mock_get.return_value.text = json.dumps(quota_error_response)

        with pytest.raises(YouTubeQuotaExceededError) as exc_info:
            fetch_youtube_metadata(video_id, api_key="AIzaSyValidKey")
        assert "quota exceeded" in str(exc_info.value).lower()
        assert "10,000 units/day" in str(exc_info.value)

def test_fetch_youtube_metadata_data_api_invalid_key():
    video_id = "test_vid_key_err"
    invalid_key_response = {
        "error": {
            "code": 400,
            "message": "API key not valid. Please pass a valid API key.",
            "errors": [
                {
                    "message": "API key not valid. Please pass a valid API key.",
                    "domain": "global",
                    "reason": "badRequest"
                }
            ],
            "status": "INVALID_ARGUMENT"
        }
    }

    with patch("requests.get") as mock_get:
        mock_get.return_value.status_code = 400
        mock_get.return_value.json.return_value = invalid_key_response
        mock_get.return_value.text = json.dumps(invalid_key_response)

        with pytest.raises(YouTubeAPIKeyInvalidError) as exc_info:
            fetch_youtube_metadata(video_id, api_key="InvalidKey")
        assert "invalid" in str(exc_info.value).lower()

def test_fetch_youtube_metadata_data_api_video_not_found():
    video_id = "nonexistent"
    empty_items_response = {
        "kind": "youtube#videoListResponse",
        "items": []
    }

    with patch("requests.get") as mock_get:
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = empty_items_response

        with pytest.raises(YouTubeVideoNotFoundError) as exc_info:
            fetch_youtube_metadata(video_id, api_key="AIzaSyValidKey")
        assert "not found" in str(exc_info.value).lower()

def test_fetch_youtube_metadata_oembed_fallback():
    video_id = "test_vid_456"
    fake_oembed_response = {
        "title": "Learn Python Free in 60 Seconds",
        "author_name": "CodeQuick",
        "thumbnail_url": "https://i.ytimg.com/vi/test_vid_456/hqdefault.jpg"
    }

    # When no API key is provided, oEmbed is used
    with patch("requests.get") as mock_get:
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = fake_oembed_response

        meta = fetch_youtube_metadata(video_id, api_key=None)
        assert meta["title"] == "Learn Python Free in 60 Seconds"
        assert meta["channel_title"] == "CodeQuick"
        assert meta["thumbnail_url"] == "https://i.ytimg.com/vi/test_vid_456/hqdefault.jpg"

# ---------------------------------------------------------------------------
# 3. Transcript Extraction & Hardening Tests
# ---------------------------------------------------------------------------

def test_fetch_youtube_transcript_mocked():
    video_id = "test_transcript_vid"

    with patch("youtube_transcript_api.YouTubeTranscriptApi.fetch") as mock_fetch:
        mock_snippet1 = MagicMock()
        mock_snippet1.text = "Hey guys, today I am showing you this course."
        mock_snippet2 = MagicMock()
        mock_snippet2.text = "It is completely free and includes a full refund policy."
        mock_fetch.return_value = [mock_snippet1, mock_snippet2]

        transcript = fetch_youtube_transcript(video_id)
        assert "Hey guys" in transcript
        assert "completely free and includes a full refund policy" in transcript

def test_fetch_youtube_transcript_disabled_handling():
    video_id = "test_disabl"
    from youtube_transcript_api._errors import TranscriptsDisabled

    with patch("youtube_transcript_api.YouTubeTranscriptApi.fetch", side_effect=TranscriptsDisabled(video_id)):
        details = fetch_youtube_transcript_details(video_id)
        assert details["transcript"] == ""
        assert details["transcript_status"] == "disabled"

def test_fetch_youtube_transcript_no_transcript_found():
    video_id = "test_notran"
    from youtube_transcript_api._errors import NoTranscriptFound

    with patch("youtube_transcript_api.YouTubeTranscriptApi.fetch", side_effect=NoTranscriptFound(video_id, ['en'], None)), \
         patch("yt_dlp.YoutubeDL") as mock_ydl:
        mock_ydl.return_value.__enter__.return_value.extract_info.return_value = None

        details = fetch_youtube_transcript_details(video_id)
        assert details["transcript"] == ""
        assert details["transcript_status"] == "no_transcript"

# ---------------------------------------------------------------------------
# 4. Ingest Orchestrator Tests
# ---------------------------------------------------------------------------

def test_ingest_youtube_short_valid_with_captions():
    url = "https://www.youtube.com/shorts/abc12345678"

    with patch("app.youtube.fetch_youtube_metadata") as mock_meta, \
         patch("app.youtube.fetch_youtube_transcript_details") as mock_trans:

        mock_meta.return_value = {
            "title": "Free Full-Stack Bootcamp",
            "description": "Enroll today at https://boot.dev/pricing",
            "channel_title": "DeveloperGuide",
            "published_at": "2026-02-10T12:00:00Z",
            "view_count": 89200,
            "thumbnail_url": "https://i.ytimg.com/vi/abc12345678/hqdefault.jpg"
        }
        mock_trans.return_value = {
            "transcript": "Boot dev offers free interactive tracks and a 30-day refund window.",
            "transcript_status": "available"
        }

        res = ingest_youtube_short(url)
        assert res.video_id == "abc12345678"
        assert res.title == "Free Full-Stack Bootcamp"
        assert res.channel_title == "DeveloperGuide"
        assert res.published_at == "2026-02-10T12:00:00Z"
        assert res.view_count == 89200
        assert res.detected_site == "https://boot.dev/pricing"
        assert "Audio Transcript:" in res.combined_text
        assert res.status == "success"
        assert res.transcript_status == "available"

def test_ingest_youtube_short_valid_no_captions():
    url = "https://www.youtube.com/shorts/nocaption12"

    with patch("app.youtube.fetch_youtube_metadata") as mock_meta, \
         patch("app.youtube.fetch_youtube_transcript_details") as mock_trans:

        mock_meta.return_value = {
            "title": "Instrumental Coding Music",
            "description": "Listen free and check our tools at https://lofi-tools.dev",
            "channel_title": "LofiBeats",
            "published_at": "2026-03-01T08:00:00Z",
            "view_count": 12000,
            "thumbnail_url": "https://i.ytimg.com/vi/nocaption12/hqdefault.jpg"
        }
        mock_trans.return_value = {
            "transcript": "",
            "transcript_status": "no_transcript"
        }

        res = ingest_youtube_short(url)
        assert res.video_id == "nocaption12"
        assert res.title == "Instrumental Coding Music"
        assert res.transcript == ""
        assert res.transcript_status == "no_transcript"
        assert res.status == "no_transcript"
        assert "No transcript or captions available" in res.combined_text
        assert res.detected_site == "https://lofi-tools.dev"

def test_ingest_youtube_short_invalid_url():
    res = ingest_youtube_short("https://instagram.com/reel/12345")
    assert res.status == "error"
    assert "Could not parse valid YouTube video ID" in (res.error_message or "")

def test_ingest_youtube_short_quota_exceeded():
    url = "https://www.youtube.com/shorts/quotavid123"

    with patch("app.youtube.fetch_youtube_metadata", side_effect=YouTubeQuotaExceededError("YouTube Data API quota exceeded (10,000 units/day limit reached).")):
        res = ingest_youtube_short(url)
        assert res.status == "quota_exceeded"
        assert "quota exceeded" in (res.error_message or "").lower()

# ---------------------------------------------------------------------------
# 5. Endpoint Integration Tests (/ingest-youtube & /audit-reel)
# ---------------------------------------------------------------------------

def test_ingest_youtube_endpoint_api():
    with patch("app.main.ingest_youtube_short") as mock_ingest:
        mock_ingest.return_value = YouTubeIngestResult(
            video_id="xyz98765432",
            video_url="https://www.youtube.com/shorts/xyz98765432",
            title="Python Course Reel",
            description="Link: https://python.org",
            channel_title="PythonCoder",
            published_at="2026-01-20T14:30:00Z",
            view_count=50000,
            thumbnail_url="https://i.ytimg.com/vi/xyz98765432/hqdefault.jpg",
            transcript="Python is 100% open source and free forever.",
            transcript_status="available",
            combined_text="Video Title: Python Course Reel\n\nAudio Transcript:\nPython is 100% open source and free forever.",
            detected_site="https://python.org",
            status="success"
        )

        response = client.post("/ingest-youtube", json={"video_url": "https://www.youtube.com/shorts/xyz98765432"})
        assert response.status_code == 200
        data = response.json()
        assert data["video_id"] == "xyz98765432"
        assert data["title"] == "Python Course Reel"
        assert data["published_at"] == "2026-01-20T14:30:00Z"
        assert data["view_count"] == 50000
        assert data["detected_site"] == "https://python.org"
        assert "open source" in data["transcript"]

def test_ingest_youtube_endpoint_quota_exceeded_returns_429():
    with patch("app.main.ingest_youtube_short") as mock_ingest:
        mock_ingest.return_value = YouTubeIngestResult(
            video_id="xyz98765432",
            video_url="https://www.youtube.com/shorts/xyz98765432",
            status="quota_exceeded",
            error_message="YouTube Data API quota exceeded (10,000 units/day limit reached)."
        )

        response = client.post("/ingest-youtube", json={"video_url": "https://www.youtube.com/shorts/xyz98765432"})
        assert response.status_code == 429
        assert "quota exceeded" in response.json()["detail"].lower()

def test_ingest_youtube_endpoint_video_not_found_returns_404():
    with patch("app.main.ingest_youtube_short") as mock_ingest:
        mock_ingest.return_value = YouTubeIngestResult(
            video_id="notfound123",
            video_url="https://www.youtube.com/shorts/notfound123",
            status="error",
            error_message="YouTube video ID 'notfound123' not found or is private/deleted."
        )

        response = client.post("/ingest-youtube", json={"video_url": "https://www.youtube.com/shorts/notfound123"})
        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

def test_audit_reel_youtube_url_only_submission():
    with patch("app.main.ingest_youtube_short") as mock_ingest, \
         patch("app.main.extract_claims") as mock_extract, \
         patch("app.main.crawl_site") as mock_crawl, \
         patch("app.main.gather_all_evidence") as mock_gather, \
         patch("app.main.cross_check_claims") as mock_check:

        mock_ingest.return_value = YouTubeIngestResult(
            video_id="short1234567",
            video_url="https://www.youtube.com/shorts/short1234567",
            title="Free Trial Reel",
            description="Visit https://example.com/trial",
            channel_title="SaaSReviewer",
            published_at="2026-02-01T10:00:00Z",
            view_count=25000,
            thumbnail_url="https://i.ytimg.com/vi/short1234567/hqdefault.jpg",
            transcript="Get a 14-day free trial on example.com with no credit card required.",
            transcript_status="available",
            combined_text="Video Title: Free Trial Reel\n\nTranscript: Get a 14-day free trial on example.com with no credit card required.",
            detected_site="https://example.com/trial",
            status="success"
        )

        mock_extract.return_value.promoted_site = "https://example.com/trial"
        mock_extract.return_value.claims = [
            Claim(text="14-day free trial with no credit card required", category="discount", source_type="caption", confidence="high")
        ]

        mock_crawl.return_value.crawl_status = "success"
        mock_crawl.return_value.facts = []
        mock_gather.return_value = []

        mock_check.return_value = CheckResponse(
            confidence_tier="LIKELY_TRUE",
            coverage_status="verified",
            summary_label="14-day trial confirmed on site",
            score_breakdown=ScoreBreakdown(confirmed_count=1, total_claims=1, addressed_claims=1),
            verdicts=[
                ClaimVerdict(
                    claim_text="14-day free trial with no credit card required",
                    category="discount",
                    source_type="caption",
                    verdict="confirmed",
                    evidence_text="Start your 14-day free trial now, no credit card required.",
                    source_url="https://example.com/trial",
                    reasoning="Confirmed on landing page.",
                    is_self_attested=True,
                    evidence_source="site_crawl",
                    trust_weight=0.5
                )
            ]
        )

        # Submit with ONLY video_url (no caption, no override_url)
        response = client.post("/audit-reel", json={"video_url": "https://www.youtube.com/shorts/short1234567"})
        assert response.status_code == 200
        data = response.json()
        assert data["promoted_site"] == "https://example.com/trial"
        assert len(data["claims"]) == 1
        assert data["youtube_metadata"] is not None
        assert data["youtube_metadata"]["video_id"] == "short1234567"
        assert data["youtube_metadata"]["title"] == "Free Trial Reel"
        assert data["youtube_metadata"]["published_at"] == "2026-02-01T10:00:00Z"
        assert data["youtube_metadata"]["view_count"] == 25000
        assert data["check_result"]["confidence_tier"] == "LIKELY_TRUE"

def test_audit_reel_quota_exceeded_returns_429():
    with patch("app.main.ingest_youtube_short") as mock_ingest:
        mock_ingest.return_value = YouTubeIngestResult(
            video_id="short1234567",
            video_url="https://www.youtube.com/shorts/short1234567",
            status="quota_exceeded",
            error_message="YouTube Data API quota exceeded (10,000 units/day limit reached)."
        )

        response = client.post("/audit-reel", json={"video_url": "https://www.youtube.com/shorts/short1234567"})
        assert response.status_code == 429
        assert "quota exceeded" in response.json()["detail"].lower()

def test_audit_reel_invalid_video_id_returns_404():
    with patch("app.main.ingest_youtube_short") as mock_ingest:
        mock_ingest.return_value = YouTubeIngestResult(
            video_id="invalid123",
            video_url="https://www.youtube.com/shorts/invalid123",
            status="error",
            error_message="YouTube video ID 'invalid123' not found or is private/deleted."
        )

        response = client.post("/audit-reel", json={"video_url": "https://www.youtube.com/shorts/invalid123"})
        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

def test_audit_reel_no_captions_graceful_degradation():
    """
    When a video has no audio captions/transcript, the audit pipeline must gracefully
    extract claims from the description and title without crashing or failing.
    """
    with patch("app.main.ingest_youtube_short") as mock_ingest, \
         patch("app.main.extract_claims") as mock_extract, \
         patch("app.main.crawl_site") as mock_crawl, \
         patch("app.main.gather_all_evidence") as mock_gather, \
         patch("app.main.cross_check_claims") as mock_check:

        mock_ingest.return_value = YouTubeIngestResult(
            video_id="nocapvid123",
            video_url="https://www.youtube.com/shorts/nocapvid123",
            title="Special Launch Offer",
            description="Use code DISCOUNT50 for 50% off all plans at https://example.com/pricing",
            channel_title="SpecialDeals",
            published_at="2026-03-01T12:00:00Z",
            view_count=1000,
            thumbnail_url="https://i.ytimg.com/vi/nocapvid123/hqdefault.jpg",
            transcript="",
            transcript_status="no_transcript",
            combined_text="Video Title: Special Launch Offer\n\nDescription:\nUse code DISCOUNT50 for 50% off all plans at https://example.com/pricing\n\n[Audio Transcript: No transcript or captions available for this video (status: no_transcript)]",
            detected_site="https://example.com/pricing",
            status="no_transcript"
        )

        mock_extract.return_value.promoted_site = "https://example.com/pricing"
        mock_extract.return_value.claims = [
            Claim(text="50% off all plans with code DISCOUNT50", category="discount", source_type="caption", confidence="high")
        ]

        mock_crawl.return_value.crawl_status = "success"
        mock_crawl.return_value.facts = []
        mock_gather.return_value = []

        mock_check.return_value = CheckResponse(
            confidence_tier="LIKELY_TRUE",
            coverage_status="verified",
            summary_label="50% discount confirmed on site pricing page",
            score_breakdown=ScoreBreakdown(confirmed_count=1, total_claims=1, addressed_claims=1),
            verdicts=[
                ClaimVerdict(
                    claim_text="50% off all plans with code DISCOUNT50",
                    category="discount",
                    source_type="caption",
                    verdict="confirmed",
                    evidence_text="Get 50% off with promo code DISCOUNT50 at checkout.",
                    source_url="https://example.com/pricing",
                    reasoning="Confirmed on checkout pricing page.",
                    is_self_attested=True,
                    evidence_source="site_crawl",
                    trust_weight=0.5
                )
            ]
        )

        response = client.post("/audit-reel", json={"video_url": "https://www.youtube.com/shorts/nocapvid123"})
        assert response.status_code == 200
        data = response.json()
        assert data["youtube_metadata"]["transcript"] == ""
        assert data["youtube_metadata"]["transcript_status"] == "no_transcript"
        assert len(data["claims"]) == 1
        assert data["claims"][0]["text"] == "50% off all plans with code DISCOUNT50"
        assert data["check_result"]["confidence_tier"] == "LIKELY_TRUE"

def test_audit_reel_no_input_returns_422():
    response = client.post("/audit-reel", json={})
    assert response.status_code == 422
