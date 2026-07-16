"""
JSON parsing helpers for safe and consistent JSON decoding across the application.

Provides unified error handling for JSON parsing operations to avoid code duplication.
"""

import json
from typing import Any, Optional


def parse_json_safely(text: str, default: Optional[Any] = None) -> Any:
    """
    Parse JSON text safely with fallback to default value.

    Args:
        text: JSON string to parse.
        default: Value to return if parsing fails. Defaults to None.

    Returns:
        Parsed JSON object or the default value on error.

    Example:
        events = parse_json_safely(events_str, default=[])
    """
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError):
        return default
