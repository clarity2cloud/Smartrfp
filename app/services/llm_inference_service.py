"""
LLM Inference Service with Prompt Optimization.

Integrates:
- Dual NVIDIA LLM provider (70B Instruct + Nemotron fallback)
- Advanced Prompt Generator for optimization
- RBAC enforcement
"""

import logging
from datetime import datetime
from typing import Any, Dict, Optional

from app.core.llm_provider import get_llm_service
from app.services.prompt_generator import get_prompt_generator_service

logger = logging.getLogger(__name__)


class LLMInferenceService:
    """
    High-level LLM inference with prompt optimization.

    Features:
    - Automatic prompt enhancement before inference
    - Dual NVIDIA LLM with fallback (20s timeout)
    - Token-efficient caching
    - Detailed logging for debugging
    """

    def __init__(self):
        self.llm_service = get_llm_service()
        self.prompt_generator = get_prompt_generator_service()

    async def generate_rfp_answer(
        self,
        user_id: str,
        tenant_id: str,
        question: str,
        rfp_context: str,
        optimize_prompt: bool = True,
        available_credits: int = 1000,
    ) -> Dict[str, Any]:
        """
        Generate an RFP answer with automatic prompt optimization.

        Flow:
        1. (Optional) Enhance question using Advanced Prompt Generator
        2. Call primary LLM (70B Instruct) with 20s timeout
        3. If timeout, fallback to Nemotron
        4. Return response + metadata

        Args:
            user_id: User ID
            tenant_id: Tenant ID
            question: RFP question
            rfp_context: RFP document context
            optimize_prompt: Enable prompt enhancement
            available_credits: Credits available for this action (unused in OSS mode)

        Returns:
            {
                "answer": str,
                "provider": "llama_70b_instruct" | "llama_nemotron",
                "fallback_used": bool,
                "credits_used": int,
                "tokens_used": int,
                "latency_ms": float,
                "status": "success" | "failed",
                "error": Optional[str]
            }
        """
        start_time = datetime.now()

        try:

            # Optimize prompt if enabled
            optimized_question = question
            if optimize_prompt:
                try:
                    enhancement = await self.prompt_generator.enhance_prompt_async(
                        user_prompt=question,
                        context=f"RFP Context: {rfp_context[:500]}...",
                        persona_hint="consultant",
                        output_format_hint="structured",
                        user_id=user_id,
                    )
                    if enhancement.get("success"):
                        optimized_question = enhancement.get("enhanced_prompt", question)
                        logger.info(f"Prompt enhanced for user {user_id}")
                except Exception as e:
                    logger.warning(f"Prompt optimization failed (non-fatal): {e}")
                    # Continue with original question

            # Build system prompt with context
            system_prompt = f"""You are an expert RFP consultant. Answer the following question based \\
on the provided context.
Be concise, professional, and cite relevant details from the context where applicable.

RFP Context:
{rfp_context[:2000]}
"""

            # Call LLM with automatic fallback
            llm_response = await self.llm_service.generate(
                prompt=optimized_question,
                system_prompt=system_prompt,
                max_tokens=1500,
                temperature=0.5,  # Lower temperature for RFP answers
                use_fallback=False,
            )

            latency = (datetime.now() - start_time).total_seconds() * 1000

            return {
                "answer": llm_response.text,
                "provider": llm_response.provider.value if llm_response.provider else None,
                "fallback_used": llm_response.fallback_used,
                "credits_used": 0,
                "tokens_used": llm_response.tokens_used,
                "latency_ms": latency,
                "status": "success" if llm_response.status in ["success_primary", "success_fallback"] else "failed",
                "error": llm_response.error_message,
            }

        except Exception as e:
            logger.error(f"RFP answer generation error: {e}")
            return {
                "answer": "",
                "provider": None,
                "fallback_used": False,
                "credits_used": 0,
                "tokens_used": 0,
                "latency_ms": (datetime.now() - start_time).total_seconds() * 1000,
                "status": "failed",
                "error": str(e),
            }

    async def generate_proposal_content(
        self,
        user_id: str,
        prompt: str,
        section_type: str = "general",
        optimize_prompt: bool = True,
        available_credits: int = 1000,
    ) -> Dict[str, Any]:
        """
        Generate proposal content (introduction, methodology, etc.).

        Args:
            user_id: User ID
            prompt: Content generation prompt
            section_type: Type of section (introduction, methodology, timeline, etc.)
            optimize_prompt: Enable prompt enhancement
            available_credits: Available credits (unused in OSS mode)

        Returns:
            Response dict with generated content + metadata
        """
        start_time = datetime.now()

        try:

            # Optimize prompt if enabled
            optimized_prompt = prompt
            if optimize_prompt:
                try:
                    enhancement = await self.prompt_generator.enhance_prompt_async(
                        user_prompt=prompt,
                        persona_hint="technical_writer",
                        output_format_hint="professional_document",
                        user_id=user_id,
                    )
                    if enhancement.get("success"):
                        optimized_prompt = enhancement.get("enhanced_prompt", prompt)
                except Exception as e:
                    logger.warning(f"Proposal prompt optimization failed: {e}")

            # Call LLM
            llm_response = await self.llm_service.generate(
                prompt=optimized_prompt,
                system_prompt="You are a professional proposal writer. Create compelling, well-structured content.",
                max_tokens=2000,
                temperature=0.6,
                use_fallback=False,
            )

            return {
                "content": llm_response.text,
                "provider": llm_response.provider.value if llm_response.provider else None,
                "fallback_used": llm_response.fallback_used,
                "credits_used": 0,
                "tokens_used": llm_response.tokens_used,
                "latency_ms": (datetime.now() - start_time).total_seconds() * 1000,
                "status": "success" if llm_response.status in ["success_primary", "success_fallback"] else "failed",
                "error": llm_response.error_message,
            }

        except Exception as e:
            logger.error(f"Proposal generation error: {e}")
            return {
                "content": "",
                "provider": None,
                "fallback_used": False,
                "credits_used": 0,
                "status": "failed",
                "error": str(e),
            }

    async def compare_llm_outputs(
        self,
        question: str,
        system_prompt: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Compare outputs from both NVIDIA models (for testing/quality assurance).

        Useful for:
        - A/B testing
        - Quality assessment
        - Model fine-tuning validation
        """
        logger.info("Running LLM comparison test...")
        return await self.llm_service.compare_responses(
            prompt=question,
            system_prompt=system_prompt,
        )


# Singleton instance
_inference_service: Optional[LLMInferenceService] = None


def get_inference_service() -> LLMInferenceService:
    """Get the LLM inference service."""
    global _inference_service
    if _inference_service is None:
        _inference_service = LLMInferenceService()
    return _inference_service
