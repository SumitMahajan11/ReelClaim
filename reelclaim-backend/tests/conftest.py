import os
from unittest.mock import MagicMock

import dotenv
import google.generativeai as genai
import pytest


def _disabled_load_dotenv(*args, **kwargs):
    """Prevent tests from loading secrets (e.g. GEMINI_API_KEY) from .env."""
    return False


# Neutralize load_dotenv BEFORE any test module imports app.*
dotenv.load_dotenv = _disabled_load_dotenv
os.environ.pop("GEMINI_API_KEY", None)


def _fail_unmocked_gemini(*args, **kwargs):
    pytest.fail(
        "Unmocked Gemini API call blocked by tests/conftest.py! "
        "Use the shared `mock_gemini` fixture to stub Gemini client responses.",
        pytrace=False,
    )


@pytest.fixture(autouse=True)
def isolate_gemini_env_and_block_network(monkeypatch):
    """
    Ensure every test ignores any real GEMINI_API_KEY (from env or .env)
    and fails loudly if any unmocked Gemini API call is attempted.
    """
    monkeypatch.setattr(dotenv, "load_dotenv", _disabled_load_dotenv)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(genai, "configure", _fail_unmocked_gemini)
    monkeypatch.setattr(genai.GenerativeModel, "generate_content", _fail_unmocked_gemini)


@pytest.fixture
def mock_gemini(monkeypatch):
    """
    Shared fixture mocking at the google.generativeai client boundary.

    - Injects a dummy GEMINI_API_KEY so app/ passes key presence checks with no .env key.
    - Stubs genai.configure as a harmless MagicMock.
    - Stubs genai.GenerativeModel.generate_content as a MagicMock defaulting to fail loudly
      until the test configures `return_value` or `side_effect`.
    """
    monkeypatch.setenv("GEMINI_API_KEY", "test-fake-gemini-key-no-network")
    mock_configure = MagicMock(name="genai.configure")
    mock_generate = MagicMock(
        name="genai.GenerativeModel.generate_content",
        side_effect=_fail_unmocked_gemini,
    )
    monkeypatch.setattr(genai, "configure", mock_configure)
    monkeypatch.setattr(genai.GenerativeModel, "generate_content", mock_generate)
    return mock_generate
