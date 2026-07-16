"""
Advanced Prompt Generator API endpoints.

Provides REST API for AI-powered prompt enhancement integrated with SmartRFP.
Includes token optimization, RBAC enforcement, and usage tracking.
"""

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.rbac import check_permission, require_feature
from app.core.token_optimizer import optimizer
from app.services.prompt_generator import (
    enhance_rfp_question,
    get_prompt_generator_service,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Prompts & Enhancement"])


# ---------------------------------------------------------------------------
# Request/Response Models
# ---------------------------------------------------------------------------


class EnhancePromptRequest(BaseModel):
    """Request to enhance a prompt."""

    prompt: str = Field(..., min_length=10, max_length=5000, description="Prompt to enhance")
    context: Optional[str] = Field(None, max_length=2000, description="Additional context")
    persona_hint: Optional[str] = Field(None, description="Suggested persona: expert, teacher, etc.")
    output_format_hint: Optional[str] = Field(None, description="Suggested format: json, markdown, etc.")


class EnhanceRFPQuestionRequest(BaseModel):
    """Request to enhance an RFP question."""

    question: str = Field(..., min_length=10, max_length=1000, description="RFP question")
    rfp_context: str = Field(..., max_length=5000, description="RFP document context")


class PromptAnalysis(BaseModel):
    """Analysis of a prompt."""

    main_goal: str
    persona: str
    output_format: str
    optimal_length: str
    requirements: List[str]
    improvements: List[str]


class EnhancePromptResponse(BaseModel):
    """Response from prompt enhancement."""

    success: bool
    analysis: Optional[PromptAnalysis] = None
    enhanced_prompt: str
    example: Optional[str] = None
    token_usage: Dict[str, int]
    error: Optional[str] = None


class TokenEstimate(BaseModel):
    """Token cost estimate."""

    input_tokens: int
    output_tokens: int
    total_tokens: int
    estimated_cost: float
    use_caching: bool


class TokenBudgetResponse(BaseModel):
    """Current token budget status."""

    tokens_used_this_month: int
    tokens_remaining: int
    max_tokens_per_month: int
    plan_tier: str
    can_enhance_prompts: bool


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post(
    "/enhance-prompt",
    response_model=EnhancePromptResponse,
    summary="Enhance a prompt using AI",
    responses={
        200: {"description": "Prompt successfully enhanced"},
        400: {"description": "Invalid prompt or bad request"},
        403: {"description": "Feature not available in your plan"},
        429: {"description": "Token budget exceeded"},
    },
)
async def enhance_prompt(
    req: EnhancePromptRequest,
    _: Any = Depends(require_feature("ai_features_enabled")),
):
    """
    Enhance a prompt using AI-powered analysis.

    The prompt enhancement analyzes your prompt to extract:
    - Core goal and objective
    - Recommended persona/expertise
    - Optimal output format
    - Key requirements
    - Improvement suggestions
    - Example output

    Returns enhanced prompt ready to use with your LLM.

    **RBAC:** Requires `ai_features_enabled` plan feature.
    **Token Budget:** Consumes tokens based on prompt length.
    """
    user_id = None

    try:
        service = get_prompt_generator_service()

        # Check if feature is available
        if not check_permission(user, "use_ai_features"):
            raise HTTPException(status_code=403, detail="AI features not available in your plan")

        # Enhance the prompt
        result = service.enhance_prompt(
            user_prompt=req.prompt,
            context=req.context,
            persona_hint=req.persona_hint,
            output_format_hint=req.output_format_hint,
        )

        if not result.get("success"):
            raise HTTPException(status_code=400, detail=result.get("error", "Prompt enhancement failed"))

        # Record token usage
        tokens = result.get("token_usage", {})
        if user_id:
            optimizer.record_api_call(
                user_id,
                tokens.get("input", 0),
                tokens.get("output", 0),
            )

        return EnhancePromptResponse(
            success=True,
            analysis=result.get("analysis"),
            enhanced_prompt=result.get("enhanced_prompt", ""),
            example=result.get("example"),
            token_usage=tokens,
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Prompt enhancement error: {e}")
        raise HTTPException(status_code=500, detail="Prompt enhancement failed")


@router.post(
    "/enhance-rfp-question",
    response_model=EnhancePromptResponse,
    summary="Enhance an RFP question",
    responses={
        200: {"description": "Question successfully enhanced"},
        403: {"description": "Feature not available"},
        429: {"description": "Token budget exceeded"},
    },
)
async def enhance_rfp_question_endpoint(
    req: EnhanceRFPQuestionRequest,
    _: Any = Depends(require_feature("ai_features_enabled")),
):
    """
    Enhance an RFP question with context awareness.

    Optimizes RFP questions by:
    - Analyzing question clarity and specificity
    - Considering RFP document context
    - Recommending consultant/expert persona
    - Suggesting structured output format
    - Providing example responses

    **RBAC:** Requires AI features enabled.
    **Token Budget:** Checks remaining tokens before processing.
    """
    user_id = None or ""

    try:
        # Check feature access
        if not check_permission(user, "use_ai_features"):
            raise HTTPException(status_code=403, detail="Feature not available")

        # Enhance RFP question
        result = await enhance_rfp_question(
            question=req.question,
            rfp_context=req.rfp_context,
            user_id=user_id,
        )

        if not result.get("success"):
            raise HTTPException(status_code=400, detail=result.get("error", "Enhancement failed"))

        tokens = result.get("token_usage", {})
        return EnhancePromptResponse(
            success=True,
            analysis=result.get("analysis"),
            enhanced_prompt=result.get("enhanced_prompt", ""),
            example=result.get("example"),
            token_usage=tokens,
        )

    except HTTPException:
        raise
    except ValueError as e:
        # Token budget exceeded
        logger.error(f"Rate limit error: {e}")
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    except Exception as e:
        logger.error(f"RFP question enhancement error: {e}")
        raise HTTPException(status_code=500, detail="Enhancement failed")


@router.get(
    "/token-estimate",
    response_model=TokenEstimate,
    summary="Estimate tokens for a prompt",
)
async def estimate_tokens(
    prompt: str,
):
    """
    Estimate token cost for enhancing a prompt.

    Returns:
    - Input tokens (for the prompt)
    - Output tokens (estimated)
    - Total cost in API pricing
    - Recommendation for prompt caching

    Useful for checking cost before enhancement.
    """
    try:
        estimate = optimizer.estimate_api_call(prompt)
        return TokenEstimate(**estimate)
    except Exception as e:
        logger.error(f"Token estimation error: {e}")
        raise HTTPException(status_code=400, detail="Could not estimate tokens")


@router.get(
    "/token-budget",
    response_model=TokenBudgetResponse,
    summary="Get current token budget status",
)
async def get_token_budget():
    """
    View current token usage and remaining budget.

    Shows:
    - Tokens used this month
    - Tokens remaining
    - Plan tier and max tokens
    - Whether AI features can be used

    Monthly budget resets on the 1st of each month.
    """
    user_id = None or ""
    tokens_remaining = optimizer.budget.get_remaining(user_id)
    max_tokens = optimizer.budget.max_tokens

    return TokenBudgetResponse(
        tokens_used_this_month=max_tokens - tokens_remaining,
        tokens_remaining=tokens_remaining,
        max_tokens_per_month=max_tokens,
        plan_tier="free",
        can_enhance_prompts=tokens_remaining > 500,  # Minimum tokens needed
    )


@router.post(
    "/batch-enhance-prompts",
    summary="Enhance multiple prompts (batch operation)",
    responses={
        200: {"description": "Prompts enhanced"},
        403: {"description": "Feature not available"},
    },
)
async def batch_enhance_prompts(
    prompts: List[str],
    _: Any = Depends(require_feature("ai_features_enabled")),
):
    """
    Enhance multiple prompts in batch mode.

    More efficient for processing multiple prompts together.
    All prompts must be 10-5000 characters.

    **Limits:** Maximum 10 prompts per request.
    """
    if len(prompts) > 10:
        raise HTTPException(status_code=400, detail="Maximum 10 prompts per batch")

    try:
        service = get_prompt_generator_service()
        results = service.batch_enhance_prompts(prompts)
        return {
            "success": True,
            "count": len(results),
            "results": results,
        }
    except Exception as e:
        logger.error(f"Batch enhancement error: {e}")
        raise HTTPException(status_code=500, detail="Batch enhancement failed")


