"""Retry classification shared by investigation orchestration and tool results."""

import httpx
from google.api_core.exceptions import GoogleAPICallError
from google.genai.errors import APIError

from .warehouse import TRANSIENT_BQ_EXCEPTIONS


def is_retryable_error(error: Exception) -> bool:
    """Retry known temporary failures, never permanent or unclassified errors."""
    if isinstance(error, TRANSIENT_BQ_EXCEPTIONS + (httpx.TimeoutException, httpx.NetworkError)):
        return True
    if isinstance(error, (GoogleAPICallError, APIError)):
        return error.code in (408, 429, 500, 502, 503, 504)
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in (408, 429, 500, 502, 503, 504)
    return False
