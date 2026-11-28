import os
import re
import logging
from typing import Optional, Dict, Any, List
from urllib.parse import urlparse, parse_qs
from pydantic import BaseModel, Field

import requests

logger = logging.getLogger("reelclaim.youtube")

class YouTubeError(Exception):
    """Base exception for YouTube operations."""
    pass

class YouTubeQuotaExceededError(YouTubeError):
    """Raised when YouTube Data API v3 quota limit is exceeded."""
    pass

class YouTubeVideoNotFoundError(YouTubeError):
    """Raised when YouTube video ID does not exist, is invalid, or video is deleted/private."""
    pass

class YouTubeAPIKeyInvalidError(YouTubeError):
    """Raised when YouTube Data API key is invalid or unauthorized."""
    pass

class YouTubeAPIError(YouTubeError):
    """Raised when YouTube Data API returns an unexpected error."""
    pass

class YouTubeIngestResult(BaseModel):
    video_id: str
    video_url: str
    title: str = ""
    description: str = ""
    channel_title: str = ""
    published_at: Optional[str] = None
    view_count: Optional[int] = None
    thumbnail_url: Optional[str] = None
    transcript: str = ""
    transcript_status: str = "available"  # "available", "no_transcript", "disabled", "unavailable"
    combined_text: str = ""
    detected_site: Optional[str] = None
    status: str = "success"  # "success", "no_transcript", "quota_exceeded", "error"
    error_message: Optional[str] = None

def extract_youtube_video_id(url: str) -> Optional[str]:
    """
    Extracts the YouTube 11-character video ID from various YouTube URL structures:
    - https://www.youtube.com/shorts/3f5G8kL9XYZ
    - https://youtube.com/shorts/3f5G8kL9XYZ?feature=share
    - https://www.youtube.com/watch?v=3f5G8kL9XYZ
    - https://youtu.be/3f5G8kL9XYZ
    - https://m.youtube.com/watch?v=3f5G8kL9XYZ
    """
    if not url or not isinstance(url, str):
        return None
    url = url.strip()

    # Pattern for shorts: /shorts/<id>
    shorts_match = re.search(r'(?:youtube\.com|youtu\.be)/shorts/([a-zA-Z0-9_-]{11})', url)
    if shorts_match:
        return shorts_match.group(1)

    # Pattern for youtu.be/<id>
    youtu_match = re.search(r'youtu\.be/([a-zA-Z0-9_-]{11})', url)
    if youtu_match:
        return youtu_match.group(1)

    # Pattern for watch?v=<id>
    watch_match = re.search(r'[?&]v=([a-zA-Z0-9_-]{11})', url)
    if watch_match:
        return watch_match.group(1)

    # Pattern for embed or direct 11-char ID
    embed_match = re.search(r'(?:youtube\.com/embed/|youtube\.com/v/)([a-zA-Z0-9_-]{11})', url)
    if embed_match:
        return embed_match.group(1)

    if re.match(r'^[a-zA-Z0-9_-]{11}$', url):
        return url

    return None

def is_youtube_url(url: str) -> bool:
    """Returns True if the string looks like a YouTube URL or YouTube Shorts URL."""
    if not url or not isinstance(url, str):
        return False
    lower = url.lower()
    return "youtube.com" in lower or "youtu.be" in lower or extract_youtube_video_id(url) is not None

def extract_promoted_urls_from_text(text: str) -> List[str]:
    """
    Extracts third-party promoted website URLs from description or transcript text.
    Filters out common social media platforms (youtube, instagram, twitter, etc.).
    """
    if not text:
        return []
    
    # URL extraction regex
    url_pattern = r'https?://[^\s<>"\')]+'
    matches = re.findall(url_pattern, text)
    
    excluded_domains = {
        "youtube.com", "youtu.be", "google.com", "instagram.com", "twitter.com",
        "x.com", "facebook.com", "tiktok.com", "linkedin.com", "reddit.com"
    }

    valid_urls = []
    for u in matches:
        cleaned = u.rstrip(".,;!?:")
        try:
            parsed = urlparse(cleaned)
            netloc = parsed.netloc.replace("www.", "").lower()
            if netloc and not any(netloc == exc or netloc.endswith(f".{exc}") for exc in excluded_domains):
                valid_urls.append(cleaned)
        except Exception:
            continue

    return list(dict.fromkeys(valid_urls))

def fetch_youtube_metadata(
    video_id: str,
    api_key: Optional[str] = None,
    allow_fallback: bool = True
) -> Dict[str, Any]:
    """
    Fetches video metadata (title, description, channel name, publish date, view count, thumbnail).
    Prioritizes YouTube Data API v3 (part='snippet,statistics') via YOUTUBE_API_KEY.
    Explicitly handles quota exceeded (403 quotaExceeded), invalid API keys (400),
    and missing/invalid video IDs (404 or items: []).
    Falls back gracefully to oEmbed + yt-dlp if no key is configured and allow_fallback=True.
    """
    key = api_key or os.environ.get("YOUTUBE_API_KEY")
    result: Dict[str, Any] = {
        "title": "",
        "description": "",
        "channel_title": "",
        "published_at": None,
        "view_count": None,
        "thumbnail_url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        "source": "uninitialized"
    }

    # Strategy 1: Official YouTube Data API v3 (if key provided)
    if key and key.strip():
        api_url = "https://www.googleapis.com/youtube/v3/videos"
        params = {
            "part": "snippet,statistics",
            "id": video_id,
            "key": key.strip()
        }
        resp = None
        try:
            resp = requests.get(api_url, params=params, timeout=10)
        except Exception as net_err:
            logger.warning(f"YouTube Data API network request error ({net_err}).")
            if not allow_fallback:
                raise YouTubeAPIError(f"Network error contacting YouTube Data API: {net_err}")

        if resp is not None:
            if resp.status_code == 200:
                data = resp.json()
                items = data.get("items", [])
                if not items:
                    raise YouTubeVideoNotFoundError(
                        f"YouTube video ID '{video_id}' not found or is private/deleted."
                    )
                item = items[0]
                snippet = item.get("snippet", {})
                statistics = item.get("statistics", {})

                result["title"] = snippet.get("title", "")
                result["description"] = snippet.get("description", "")
                result["channel_title"] = snippet.get("channelTitle", "")
                result["published_at"] = snippet.get("publishedAt")

                raw_views = statistics.get("viewCount")
                if raw_views is not None and str(raw_views).isdigit():
                    result["view_count"] = int(raw_views)

                thumbs = snippet.get("thumbnails", {})
                if "maxres" in thumbs and thumbs["maxres"].get("url"):
                    result["thumbnail_url"] = thumbs["maxres"]["url"]
                elif "high" in thumbs and thumbs["high"].get("url"):
                    result["thumbnail_url"] = thumbs["high"]["url"]
                elif "default" in thumbs and thumbs["default"].get("url"):
                    result["thumbnail_url"] = thumbs["default"]["url"]

                result["source"] = "youtube_data_api_v3"
                logger.info(
                    f"Retrieved YouTube metadata via Data API v3 for {video_id}: "
                    f"title='{result['title'][:40]}...', published_at={result['published_at']}, views={result['view_count']}"
                )
                return result

            elif resp.status_code == 403:
                try:
                    err_json = resp.json().get("error", {})
                    errors_list = err_json.get("errors", [])
                    reasons = [e.get("reason") for e in errors_list if isinstance(e, dict)]
                    err_msg = err_json.get("message", "Forbidden")
                except Exception:
                    reasons = []
                    err_msg = resp.text

                if any(r in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded") for r in reasons):
                    raise YouTubeQuotaExceededError(
                        "YouTube Data API quota exceeded (10,000 units/day limit reached). "
                        "Please verify quota in Google Cloud Console or wait for daily reset at midnight PT."
                    )
                raise YouTubeAPIError(f"YouTube Data API access forbidden: {err_msg}")

            elif resp.status_code == 400:
                try:
                    err_json = resp.json().get("error", {})
                    errors_list = err_json.get("errors", [])
                    reasons = [e.get("reason") for e in errors_list if isinstance(e, dict)]
                    err_msg = err_json.get("message", "Bad request")
                except Exception:
                    reasons = []
                    err_msg = resp.text

                if any(r in ("keyInvalid", "API_KEY_INVALID") for r in reasons) or "API key not valid" in err_msg:
                    raise YouTubeAPIKeyInvalidError(f"YouTube Data API key is invalid: {err_msg}")
                raise YouTubeAPIError(f"YouTube Data API bad request: {err_msg}")

            elif resp.status_code == 404:
                raise YouTubeVideoNotFoundError(f"YouTube video ID '{video_id}' not found.")
            else:
                logger.warning(f"YouTube Data API returned status {resp.status_code}: {resp.text}")
                if not allow_fallback:
                    raise YouTubeAPIError(f"YouTube Data API error ({resp.status_code}): {resp.text}")

    # Fallback path if no key configured or network failure with allow_fallback
    if not allow_fallback and not key:
        raise YouTubeAPIError(
            "YOUTUBE_API_KEY is not configured. Please set the YOUTUBE_API_KEY environment variable "
            "or provide youtube_api_key in the request."
        )

    # Strategy 2: YouTube oEmbed endpoint (Free, no auth, lightweight)
    try:
        oembed_url = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json"
        resp = requests.get(oembed_url, timeout=5)
        if resp.status_code == 200:
            data = resp.json()
            if not result["title"]:
                result["title"] = data.get("title", "")
            if not result["channel_title"]:
                result["channel_title"] = data.get("author_name", "")
            if "thumbnail_url" in data and data["thumbnail_url"]:
                result["thumbnail_url"] = data.get("thumbnail_url")
            result["source"] = "oembed"
            logger.info(f"Retrieved YouTube metadata via oEmbed for {video_id}")
        elif resp.status_code == 404:
            raise YouTubeVideoNotFoundError(f"YouTube video ID '{video_id}' not found on YouTube.")
    except YouTubeVideoNotFoundError:
        raise
    except Exception as e:
        logger.warning(f"oEmbed metadata lookup failed: {e}")

    # Strategy 3: yt-dlp metadata extraction if description is still empty
    if not result["description"]:
        try:
            import yt_dlp
            ydl_opts = {
                'skip_download': True,
                'extract_flat': False,
                'quiet': True,
                'no_warnings': True,
            }
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
                if info:
                    if not result["title"]:
                        result["title"] = info.get("title", "")
                    result["description"] = info.get("description", "")
                    if not result["channel_title"]:
                        result["channel_title"] = info.get("uploader", "") or info.get("channel", "")
                    if info.get("thumbnail"):
                        result["thumbnail_url"] = info.get("thumbnail")
                    if info.get("upload_date") and not result["published_at"]:
                        result["published_at"] = info.get("upload_date")
                    if info.get("view_count") is not None and result["view_count"] is None:
                        result["view_count"] = info.get("view_count")
                    result["source"] = "yt_dlp"
        except Exception as ytdl_err:
            logger.debug(f"yt-dlp metadata lookup note: {ytdl_err}")

    return result

def fetch_youtube_transcript_details(video_id: str) -> Dict[str, str]:
    """
    Fetches auto-generated or creator-uploaded transcripts/captions without OAuth.
    Returns dict with keys:
    - 'transcript': extracted textual transcript or empty string
    - 'transcript_status': 'available', 'no_transcript', 'disabled', or 'unavailable'
    """
    transcript_text = ""
    transcript_status = "no_transcript"

    try:
        from youtube_transcript_api import (
            YouTubeTranscriptApi,
            TranscriptsDisabled,
            NoTranscriptFound,
            VideoUnavailable,
            CouldNotRetrieveTranscript
        )
    except ImportError:
        logger.warning("youtube_transcript_api is not installed.")
        YouTubeTranscriptApi = None
        TranscriptsDisabled = Exception
        NoTranscriptFound = Exception
        VideoUnavailable = Exception
        CouldNotRetrieveTranscript = Exception

    # Strategy 1: youtube-transcript-api (Fast, pure Python, direct API)
    if YouTubeTranscriptApi is not None:
        try:
            ytt = YouTubeTranscriptApi() if isinstance(YouTubeTranscriptApi, type) else None

            # Try ytt.fetch or static fetch/get_transcript
            if ytt and hasattr(ytt, "fetch"):
                fetched = ytt.fetch(video_id, languages=('en', 'en-US', 'en-GB', 'hi', 'auto'))
                texts = []
                for item in fetched:
                    t = getattr(item, "text", None) if not isinstance(item, dict) else item.get("text")
                    if t:
                        texts.append(t.strip())
                transcript_text = " ".join(texts)
            elif hasattr(YouTubeTranscriptApi, "get_transcript"):
                chunks = YouTubeTranscriptApi.get_transcript(video_id, languages=['en', 'en-US', 'en-GB', 'hi'])
                texts = [item.get("text", "").strip() for item in chunks if isinstance(item, dict) and item.get("text")]
                transcript_text = " ".join(texts)

            if transcript_text:
                logger.info(f"Successfully retrieved transcript ({len(transcript_text)} chars) for {video_id}")
                return {"transcript": transcript_text, "transcript_status": "available"}
        except TranscriptsDisabled:
            logger.info(f"Transcripts are disabled for YouTube video {video_id}")
            transcript_status = "disabled"
        except NoTranscriptFound:
            logger.info(f"No transcript found in requested languages for {video_id}")
            transcript_status = "no_transcript"
        except VideoUnavailable:
            logger.info(f"Video {video_id} is unavailable for transcripts")
            transcript_status = "unavailable"
        except Exception as primary_err:
            logger.info(f"Primary transcript fetch attempt for {video_id}: {primary_err}")

        # Fallback to ytt.list() or list_transcripts if not disabled/unavailable
        if not transcript_text and transcript_status not in ("disabled", "unavailable"):
            try:
                list_func = getattr(ytt, "list", None) or getattr(YouTubeTranscriptApi, "list_transcripts", None)
                if list_func:
                    t_list = list_func(video_id)
                    for t in t_list:
                        fetched = t.fetch()
                        texts = []
                        for item in fetched:
                            t_str = getattr(item, "text", None) if not isinstance(item, dict) else item.get("text")
                            if t_str:
                                texts.append(t_str.strip())
                        transcript_text = " ".join(texts)
                        if transcript_text:
                            return {"transcript": transcript_text, "transcript_status": "available"}
            except TranscriptsDisabled:
                transcript_status = "disabled"
            except Exception as list_err:
                logger.warning(f"Transcript list fallback for {video_id}: {list_err}")

    # Strategy 2: yt-dlp subtitle extraction if transcripts not disabled/unavailable
    if not transcript_text and transcript_status not in ("disabled", "unavailable"):
        try:
            import yt_dlp
            ydl_opts = {
                'skip_download': True,
                'writesubtitles': True,
                'writeautomaticsub': True,
                'subtitleslangs': ['en.*', 'en', 'hi'],
                'quiet': True,
                'no_warnings': True,
            }
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
                if info:
                    subtitles = info.get("subtitles") or info.get("automatic_captions") or {}
                    for lang, sub_entries in subtitles.items():
                        if lang.startswith("en") or lang.startswith("hi"):
                            for entry in sub_entries:
                                sub_url = entry.get("url")
                                if sub_url:
                                    try:
                                        resp = requests.get(sub_url, timeout=5)
                                        if resp.status_code == 200:
                                            clean_text = re.sub(r'<[^>]+>', '', resp.text)
                                            clean_text = re.sub(r'WEBVTT.*?\n', '', clean_text, flags=re.DOTALL)
                                            clean_text = re.sub(r'\d{2}:\d{2}:\d{2}\.\d{3} --> \d{2}:\d{2}:\d{2}\.\d{3}', '', clean_text)
                                            lines = [line.strip() for line in clean_text.splitlines() if line.strip() and not line.strip().isdigit()]
                                            transcript_text = " ".join(lines)
                                            if transcript_text:
                                                logger.info(f"Retrieved transcript via yt-dlp subtitle URL for {video_id}")
                                                return {"transcript": transcript_text, "transcript_status": "available"}
                                    except Exception:
                                        continue
        except Exception as ytdl_err:
            logger.debug(f"yt-dlp transcript extraction error: {ytdl_err}")

    return {"transcript": transcript_text, "transcript_status": transcript_status}

def fetch_youtube_transcript(video_id: str) -> str:
    """Backward-compatible helper returning raw transcript string."""
    return fetch_youtube_transcript_details(video_id)["transcript"]

def ingest_youtube_short(video_url: str, api_key: Optional[str] = None) -> YouTubeIngestResult:
    """
    High-level orchestrator:
    1. Extracts video ID from YouTube Short or Video URL.
    2. Fetches metadata (title, description, channel, publish date, view count, thumbnail).
    3. Fetches audio transcript / captions with explicit status.
    4. Auto-detects promoted site URL.
    5. Assembles combined textual corpus for claim extraction.
    """
    video_id = extract_youtube_video_id(video_url)
    if not video_id:
        return YouTubeIngestResult(
            video_id="",
            video_url=video_url,
            status="error",
            error_message=f"Could not parse valid YouTube video ID from URL: {video_url}"
        )

    clean_video_url = f"https://www.youtube.com/shorts/{video_id}"

    # 1. Fetch metadata
    try:
        metadata = fetch_youtube_metadata(video_id, api_key=api_key)
    except YouTubeQuotaExceededError as qe:
        logger.error(f"YouTube Data API quota exceeded: {qe}")
        return YouTubeIngestResult(
            video_id=video_id,
            video_url=clean_video_url,
            status="quota_exceeded",
            error_message=str(qe)
        )
    except YouTubeVideoNotFoundError as nfe:
        logger.warning(f"YouTube video not found: {nfe}")
        return YouTubeIngestResult(
            video_id=video_id,
            video_url=clean_video_url,
            status="error",
            error_message=str(nfe)
        )
    except (YouTubeAPIKeyInvalidError, YouTubeAPIError) as ape:
        logger.error(f"YouTube API error: {ape}")
        return YouTubeIngestResult(
            video_id=video_id,
            video_url=clean_video_url,
            status="error",
            error_message=str(ape)
        )
    except Exception as ge:
        logger.error(f"Unexpected error fetching YouTube metadata: {ge}")
        return YouTubeIngestResult(
            video_id=video_id,
            video_url=clean_video_url,
            status="error",
            error_message=f"Unexpected error during YouTube metadata fetch: {ge}"
        )

    # 2. Fetch transcript details
    transcript_info = fetch_youtube_transcript_details(video_id)
    transcript = transcript_info["transcript"]
    transcript_status = transcript_info["transcript_status"]

    # 3. Detect promoted URLs in description, title, or transcript
    combined_raw = f"{metadata.get('title', '')}\n{metadata.get('description', '')}\n{transcript}"
    detected_links = extract_promoted_urls_from_text(combined_raw)
    detected_site = detected_links[0] if detected_links else None

    # 4. Assemble structured combined text for claim extraction
    combined_parts = []
    if metadata.get("title"):
        combined_parts.append(f"Video Title: {metadata['title']}")
    if metadata.get("channel_title"):
        combined_parts.append(f"Channel: {metadata['channel_title']}")
    if metadata.get("published_at"):
        combined_parts.append(f"Published Date: {metadata['published_at']}")
    if metadata.get("view_count") is not None:
        combined_parts.append(f"View Count: {metadata['view_count']}")
    if metadata.get("description"):
        combined_parts.append(f"Description:\n{metadata['description']}")
    if transcript:
        combined_parts.append(f"Audio Transcript:\n{transcript}")
    elif metadata.get("title") or metadata.get("description"):
        combined_parts.append(f"[Audio Transcript: No transcript or captions available for this video (status: {transcript_status})]")
    else:
        combined_parts.append("No video metadata or transcript could be extracted.")

    combined_text = "\n\n".join(combined_parts)

    status = "success"
    if not transcript and not metadata.get("title") and not metadata.get("description"):
        status = "error"
        error_message = "No video metadata or transcript could be extracted."
    elif not transcript:
        status = "no_transcript"
        error_message = None
    else:
        error_message = None

    return YouTubeIngestResult(
        video_id=video_id,
        video_url=clean_video_url,
        title=metadata.get("title", ""),
        description=metadata.get("description", ""),
        channel_title=metadata.get("channel_title", ""),
        published_at=metadata.get("published_at"),
        view_count=metadata.get("view_count"),
        thumbnail_url=metadata.get("thumbnail_url"),
        transcript=transcript,
        transcript_status=transcript_status,
        combined_text=combined_text,
        detected_site=detected_site,
        status=status,
        error_message=error_message
    )
