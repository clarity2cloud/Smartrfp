"""
Dual NVIDIA LLM Provider with Automatic Fallback.

Supports:
- Primary: NVIDIA Llama 3.3 70B Instruct (high quality, production model)
- Fallback: NVIDIA Llama 3.3 Nemotron (faster, ultra-reliable backup)

If primary LLM doesn't respond within 20 seconds, automatically switches to fallback.
Includes prompt optimization before inference.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Dict, Optional

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

PRIMARY_LLM_TIMEOUT = 20  # seconds - if no response, use fallback
FALLBACK_LLM_TIMEOUT = 15  # seconds
TOTAL_REQUEST_TIMEOUT = 35  # max time for request (primary + fallback)

# NVIDIA Model Endpoints
PRIMARY_LLAMA_ENDPOINT = "https://build.nvidia.com/nvidia/llama-3_3-70b-instruct"
FALLBACK_LLAMA_ENDPOINT = "https://build.nvidia.com/nvidia/llama-3_3-nemotron-super-49b-v1_5"


class LLMProvider(str, Enum):
    """Available LLM providers."""

    LLAMA_70B_INSTRUCT = "llama_70b_instruct"  # Primary
    LLAMA_NEMOTRON = "llama_nemotron"  # Fallback


class LLMStatus(str, Enum):
    """Status of LLM response."""

    SUCCESS_PRIMARY = "success_primary"
    SUCCESS_FALLBACK = "success_fallback"
    FAILED_BOTH = "failed_both"
    TIMEOUT_PRIMARY = "timeout_primary"
    TIMEOUT_FALLBACK = "timeout_fallback"


@dataclass
class LLMResponse:
    """Response from LLM with metadata."""

    text: str
    provider: LLMProvider
    status: LLMStatus
    tokens_used: int = 0
    latency_ms: float = 0.0
    fallback_used: bool = False
    error_message: Optional[str] = None


class LLMProviderService:
    """
    Dual NVIDIA LLM service with automatic fallback.

    Flow:
    1. Try primary LLM (Llama 70B Instruct) with 20s timeout
    2. If timeout/failure, try fallback (Llama Nemotron) with 15s timeout
    3. Return whichever succeeds first
    4. If both fail, return error

    Usage:
        service = get_llm_service()
        response = await service.generate("Your prompt here")
    """

    def __init__(self):
        self.nvidia_api_key = settings.get_secret("NVIDIA_API_KEY")
        if not self.nvidia_api_key:
            logger.warning("NVIDIA_API_KEY not configured - LLM service will not work")

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        max_tokens: int = 2000,
        temperature: float = 0.7,
        use_fallback: bool = True,
    ) -> LLMResponse:
        """
        Generate response using primary LLM with automatic fallback.

        Args:
            prompt: User prompt
            system_prompt: System instructions
            max_tokens: Max response length
            temperature: Creativity (0-2)
            use_fallback: Enable fallback LLM

        Returns:
            LLMResponse with text and metadata
        """
        start_time = datetime.now()

        try:
            # Try primary LLM (Llama 70B Instruct)
            try:
                logger.info("Attempting primary LLM (Llama 3.3 70B Instruct)...")
                response = await asyncio.wait_for(
                    self._call_llama_70b(
                        prompt=prompt,
                        system_prompt=system_prompt,
                        max_tokens=max_tokens,
                        temperature=temperature,
                    ),
                    timeout=PRIMARY_LLM_TIMEOUT,
                )

                latency = (datetime.now() - start_time).total_seconds() * 1000
                response.latency_ms = latency
                logger.info(f"Primary LLM succeeded in {latency:.0f}ms")
                return response

            except asyncio.TimeoutError:
                logger.warning(f"Primary LLM timeout ({PRIMARY_LLM_TIMEOUT}s) - using fallback")
            except Exception as e:
                logger.error(f"Primary LLM error: {e} - using fallback")

            # Fallback to Llama Nemotron
            if use_fallback:
                logger.info("Attempting fallback LLM (Llama 3.3 Nemotron)...")
                try:
                    response = await asyncio.wait_for(
                        self._call_llama_nemotron(
                            prompt=prompt,
                            system_prompt=system_prompt,
                            max_tokens=max_tokens,
                            temperature=temperature,
                        ),
                        timeout=FALLBACK_LLM_TIMEOUT,
                    )

                    latency = (datetime.now() - start_time).total_seconds() * 1000
                    response.latency_ms = latency
                    response.fallback_used = True
                    logger.info(f"Fallback LLM succeeded in {latency:.0f}ms")
                    return response

                except asyncio.TimeoutError:
                    logger.error(f"Fallback LLM timeout ({FALLBACK_LLM_TIMEOUT}s)")
                except Exception as e:
                    logger.error(f"Fallback LLM error: {e}")

            # Both failed
            return LLMResponse(
                text="",
                provider=LLMProvider.LLAMA_70B_INSTRUCT,
                status=LLMStatus.FAILED_BOTH,
                error_message="Both primary and fallback LLMs failed",
                latency_ms=(datetime.now() - start_time).total_seconds() * 1000,
            )

        except Exception as e:
            logger.error(f"LLM service error: {e}")
            return LLMResponse(
                text="",
                provider=LLMProvider.LLAMA_70B_INSTRUCT,
                status=LLMStatus.FAILED_BOTH,
                error_message=str(e),
                latency_ms=(datetime.now() - start_time).total_seconds() * 1000,
            )

    async def _call_llama_70b(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        max_tokens: int = 2000,
        temperature: float = 0.7,
    ) -> LLMResponse:
        """Call NVIDIA Llama 3.3 70B Instruct API (primary)."""
        if not self.nvidia_api_key:
            raise ValueError("NVIDIA_API_KEY not configured")

        headers = {
            "Authorization": f"Bearer {self.nvidia_api_key}",
            "Content-Type": "application/json",
        }

        payload = {
            "messages": [
                {
                    "role": "system",
                    "content": system_prompt or "You are a helpful assistant.",
                },
                {"role": "user", "content": prompt},
            ],
            "temperature": temperature,
            "top_p": 0.7,
            "max_tokens": max_tokens,
        }

        async with httpx.AsyncClient(timeout=PRIMARY_LLM_TIMEOUT) as client:
            response = await client.post(
                f"{PRIMARY_LLAMA_ENDPOINT}/chat/completions",
                json=payload,
                headers=headers,
            )

            if response.status_code != 200:
                raise Exception(f"NVIDIA API error: {response.status_code} - {response.text}")

            data = response.json()
            text = data["choices"][0]["message"]["content"]
            tokens = data.get("usage", {}).get("total_tokens", 0)

            return LLMResponse(
                text=text,
                provider=LLMProvider.LLAMA_70B_INSTRUCT,
                status=LLMStatus.SUCCESS_PRIMARY,
                tokens_used=tokens,
            )

    async def _call_llama_nemotron(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        max_tokens: int = 2000,
        temperature: float = 0.7,
    ) -> LLMResponse:
        """Call NVIDIA Llama 3.3 Nemotron API (fallback)."""
        if not self.nvidia_api_key:
            raise ValueError("NVIDIA_API_KEY not configured")

        headers = {
            "Authorization": f"Bearer {self.nvidia_api_key}",
            "Content-Type": "application/json",
        }

        payload = {
            "messages": [
                {
                    "role": "system",
                    "content": system_prompt or "You are a helpful assistant.",
                },
                {"role": "user", "content": prompt},
            ],
            "temperature": temperature,
            "top_p": 0.7,
            "max_tokens": max_tokens,
        }

        async with httpx.AsyncClient(timeout=FALLBACK_LLM_TIMEOUT) as client:
            response = await client.post(
                f"{FALLBACK_LLAMA_ENDPOINT}/chat/completions",
                json=payload,
                headers=headers,
            )

            if response.status_code != 200:
                raise Exception(f"NVIDIA API error: {response.status_code} - {response.text}")

            data = response.json()
            text = data["choices"][0]["message"]["content"]
            tokens = data.get("usage", {}).get("total_tokens", 0)

            return LLMResponse(
                text=text,
                provider=LLMProvider.LLAMA_NEMOTRON,
                status=LLMStatus.SUCCESS_FALLBACK,
                tokens_used=tokens,
            )

    async def compare_responses(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Call both LLMs in parallel (for testing/comparison).
        Returns responses from both with timing info.
        """
        start = datetime.now()

        try:
            # Run both in parallel
            primary_task = self._call_llama_70b(
                prompt=prompt,
                system_prompt=system_prompt,
            )

            fallback_task = self._call_llama_nemotron(
                prompt=prompt,
                system_prompt=system_prompt,
            )

            tasks = [primary_task, fallback_task]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            raw_primary, raw_fallback = results[0], results[1]
            primary_result = None if isinstance(raw_primary, BaseException) else raw_primary
            fallback_result = None if isinstance(raw_fallback, BaseException) else raw_fallback

            return {
                "llama_70b_instruct": {
                    "text": primary_result.text if primary_result else None,
                    "error": str(raw_primary) if isinstance(raw_primary, Exception) else None,
                    "latency_ms": (primary_result.latency_ms if primary_result else 0),
                    "tokens_used": (primary_result.tokens_used if primary_result else 0),
                },
                "llama_nemotron": {
                    "text": fallback_result.text if fallback_result else None,
                    "error": str(raw_fallback) if isinstance(raw_fallback, Exception) else None,
                    "latency_ms": (fallback_result.latency_ms if fallback_result else 0),
                    "tokens_used": (fallback_result.tokens_used if fallback_result else 0),
                },
                "total_time_ms": (datetime.now() - start).total_seconds() * 1000,
            }
        except Exception as e:
            logger.error(f"Comparison error: {e}")
            return {"error": str(e)}


# Singleton instance
_llm_service: Optional[LLMProviderService] = None


def get_llm_service() -> LLMProviderService:
    """Get LLM provider service instance."""
    global _llm_service
    if _llm_service is None:
        _llm_service = LLMProviderService()
    return _llm_service
