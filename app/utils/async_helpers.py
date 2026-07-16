"""
Async utilities for handling concurrent operations and gathering results.

Provides consistent error handling for asyncio.gather operations across the application.
"""

from typing import Any, List


def handle_gather_results(results: List[Any]) -> tuple[List[Any], List[Exception]]:
    """
    Process results from asyncio.gather(return_exceptions=True).

    Separates successful results from exceptions for easier error handling.

    Args:
        results: List of results from asyncio.gather with return_exceptions=True.

    Returns:
        Tuple of (successful_results, exceptions).

    Example:
        results = await asyncio.gather(*tasks, return_exceptions=True)
        successful, errors = handle_gather_results(results)
        if errors:
            logger.warning(f"Some tasks failed: {errors}")
    """
    successful = []
    exceptions = []

    for result in results:
        if isinstance(result, Exception):
            exceptions.append(result)
        else:
            successful.append(result)

    return successful, exceptions
