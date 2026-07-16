"""
Prompt Generator Service for SmartRFP.
Uses NVIDIA NIM (meta/llama-3.3-70b-instruct) — no Anthropic dependency.
"""

import json
import logging
from enum import Enum
from typing import Any, Dict, List, Optional

from app.config import settings

logger = logging.getLogger(__name__)


class OutputFormat(str, Enum):
    TEXT = "text"
    JSON = "json"
    MARKDOWN = "markdown"
    CODE = "code"
    TABLE = "table"
    LIST = "list"
    STRUCTURED = "structured"


class PersonaType(str, Enum):
    EXPERT = "expert"
    TEACHER = "teacher"
    CONSULTANT = "consultant"
    ANALYST = "analyst"
    CREATIVE = "creative"
    TECHNICAL = "technical"
    CONVERSATIONAL = "conversational"


ENHANCEMENT_SYSTEM_PROMPT = """You are an expert prompt engineer. Analyze and enhance the given prompt.
Respond ONLY with a valid JSON object:
{
    "analysis": {
        "main_goal": "core objective",
        "persona": "expert|teacher|consultant|analyst|creative|technical|conversational",
        "output_format": "text|json|markdown|code|table|list|structured",
        "requirements": ["req1", "req2"],
        "improvements": ["imp1", "imp2"]
    },
    "enhanced_prompt": "the optimized prompt text",
    "example": "a concrete example of desired output"
}"""


class PromptGeneratorService:
    """Prompt enhancement service backed by NVIDIA NIM."""

    def __init__(self):
        import httpx

        self._http = httpx
        self.api_key = settings.NVIDIA_API_KEY
        self.model = settings.NVIDIA_MODEL
        self.base_url = "https://integrate.api.nvidia.com/v1"

    async def enhance_prompt_async(
        self,
        user_prompt: str,
        context: Optional[str] = None,
        persona_hint: Optional[str] = None,
        output_format_hint: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        request_text = self._build_request(user_prompt, context, persona_hint, output_format_hint)

        messages = [
            {"role": "system", "content": ENHANCEMENT_SYSTEM_PROMPT},
            {"role": "user", "content": request_text},
        ]

        try:
            async with self._http.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json={"model": self.model, "messages": messages, "max_tokens": 1000},
                )
                resp.raise_for_status()
                data = resp.json()

            text = data["choices"][0]["message"]["content"].strip()
            # Strip markdown code fences if present
            if text.startswith("```"):
                text = text.split("```")[1]
                if text.startswith("json"):
                    text = text[4:]
            result = json.loads(text)
            return {
                "success": True,
                "analysis": result.get("analysis", {}),
                "enhanced_prompt": result.get("enhanced_prompt", ""),
                "example": result.get("example", ""),
            }
        except json.JSONDecodeError:
            logger.error("Failed to parse NVIDIA response as JSON")
            return {"success": False, "error": "Failed to parse response"}
        except Exception as e:
            logger.error(f"Prompt enhancement error: {e}")
            return {"success": False, "error": str(e)}

    def enhance_prompt(
        self,
        user_prompt: str,
        context: Optional[str] = None,
        persona_hint: Optional[str] = None,
        output_format_hint: Optional[str] = None,
    ) -> Dict[str, Any]:
        import asyncio

        return asyncio.get_event_loop().run_until_complete(
            self.enhance_prompt_async(user_prompt, context, persona_hint, output_format_hint)
        )

    def batch_enhance_prompts(
        self,
        prompts: List[str],
        context: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        return [self.enhance_prompt(p, context) for p in prompts]

    @staticmethod
    def _build_request(
        user_prompt: str,
        context: Optional[str],
        persona_hint: Optional[str],
        output_format_hint: Optional[str],
    ) -> str:
        parts = [f"Enhance this prompt: {user_prompt}"]
        if context:
            parts.append(f"Context: {context}")
        if persona_hint:
            parts.append(f"Preferred persona: {persona_hint}")
        if output_format_hint:
            parts.append(f"Preferred output format: {output_format_hint}")
        return "\n".join(parts)


_service: Optional[PromptGeneratorService] = None


def get_prompt_generator_service() -> PromptGeneratorService:
    global _service
    if _service is None:
        if not settings.NVIDIA_API_KEY:
            raise ValueError("NVIDIA_API_KEY not configured")
        _service = PromptGeneratorService()
    return _service


async def enhance_rfp_question(
    question: str,
    rfp_context: str,
    user_id: str,
) -> Dict[str, Any]:
    service = get_prompt_generator_service()
    return await service.enhance_prompt_async(
        user_prompt=question,
        context=f"RFP Context: {rfp_context}",
        persona_hint="consultant",
        output_format_hint="structured",
        user_id=user_id,
    )
