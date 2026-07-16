"""
Token optimization for Anthropic Claude API calls.

Reduces token usage through:
- Prompt caching for repeated queries
- Response compression and streaming
- Efficient prompt templates
- Token counting before API calls
- Batch processing optimizations

Token estimates (Claude 3.5 Sonnet):
- 1 token ≈ 4 characters (English text)
- Input: $3 per 1M tokens
- Output: $15 per 1M tokens
"""

import hashlib
import logging
from datetime import datetime
from typing import Any, Dict, Optional, Union

logger = logging.getLogger(__name__)


class TokenCounter:
    """Estimate token count for prompts and responses."""

    # Token estimates (empirical from Claude documentation)
    CHARS_PER_TOKEN = 4
    TOKENS_OVERHEAD = 20  # Fixed overhead per message

    @staticmethod
    def count_text(text: str) -> int:
        """Estimate tokens for plain text."""
        if not text:
            return 0
        return max(1, len(text) // TokenCounter.CHARS_PER_TOKEN)

    @staticmethod
    def count_prompt(prompt: str, system_prompt: Optional[str] = None) -> int:
        """Estimate total prompt tokens including system."""
        user_tokens = TokenCounter.count_text(prompt)
        system_tokens = TokenCounter.count_text(system_prompt) if system_prompt else 0
        return user_tokens + system_tokens + TokenCounter.TOKENS_OVERHEAD

    @staticmethod
    def count_response(text: str) -> int:
        """Estimate tokens for response."""
        return max(1, len(text) // TokenCounter.CHARS_PER_TOKEN)

    @staticmethod
    def estimate_cost(input_tokens: int, output_tokens: int, model: str = "claude-3-5-sonnet") -> Dict[str, float]:
        """
        Estimate API cost for a call.

        Pricing (as of 2026):
        - Sonnet: $3/$15 per 1M
        - Opus: $15/$75 per 1M
        """
        pricing = {
            "claude-3-5-sonnet": {"input": 0.003, "output": 0.015},
            "claude-opus": {"input": 0.015, "output": 0.075},
            "claude-3-haiku": {"input": 0.00080, "output": 0.0024},
        }
        rates = pricing.get(model, pricing["claude-3-5-sonnet"])
        return {
            "input_cost": (input_tokens / 1_000_000) * rates["input"],
            "output_cost": (output_tokens / 1_000_000) * rates["output"],
            "total_cost": (input_tokens / 1_000_000) * rates["input"] + (output_tokens / 1_000_000) * rates["output"],
        }


class PromptTemplate:
    """Optimized prompt template to reduce token waste."""

    def __init__(self, template: str, cache_enabled: bool = True):
        self.template = template
        self.cache_enabled = cache_enabled
        self._cache: Dict[str, Any] = {}

    def render(self, **kwargs) -> str:
        """Fill template variables efficiently."""
        return self.template.format(**kwargs)

    def get_hash(self, **kwargs) -> str:
        """Hash template rendering for deduplication."""
        rendered = self.render(**kwargs)
        return hashlib.sha256(rendered.encode()).hexdigest()

    def is_cached(self, **kwargs) -> bool:
        """Check if rendering is in cache."""
        if not self.cache_enabled:
            return False
        key = self.get_hash(**kwargs)
        return key in self._cache

    def get_cached(self, **kwargs) -> Optional[str]:
        """Retrieve cached result."""
        if not self.cache_enabled:
            return None
        key = self.get_hash(**kwargs)
        return self._cache.get(key)

    def cache_result(self, result: str, **kwargs) -> None:
        """Cache API result."""
        if not self.cache_enabled:
            return
        key = self.get_hash(**kwargs)
        self._cache[key] = result


# ---------------------------------------------------------------------------
# Optimized RFP Analysis Prompt
# ---------------------------------------------------------------------------

RFP_ANALYSIS_TEMPLATE = PromptTemplate(
    """
Analyze this RFP document and extract key requirements:
DOCUMENT: {rfp_content}

Focus on:
1. Core deliverables
2. Compliance requirements
3. Key deadlines
4. Budget constraints

Provide concise, structured output.
""",
    cache_enabled=True,
)


# ---------------------------------------------------------------------------
# Optimized Template Library
# ---------------------------------------------------------------------------

TEMPLATES = {
    "rfp_analysis": RFP_ANALYSIS_TEMPLATE,
    "question_generation": PromptTemplate(
        """
Generate {count} clarification questions for: {topic}
Context: {context}
Format: List only, no numbering.
""",
        cache_enabled=True,
    ),
    "response_synthesis": PromptTemplate(
        """
Synthesize responses from:
{responses}
Focus: {focus_areas}
Length: {max_words} words max.
""",
        cache_enabled=True,
    ),
}


class TokenBudget:
    """Track and enforce token budgets per user/organization."""

    def __init__(self, max_tokens_per_month: int, monthly_reset_day: int = 1):
        self.max_tokens = max_tokens_per_month
        self.reset_day = monthly_reset_day
        self._usage: Dict[str, Dict[str, Union[int, datetime]]] = {}

    def reset_if_needed(self, user_id: str) -> None:
        """Reset monthly budget on reset day."""
        now = datetime.now()
        if now.day == self.reset_day:
            if user_id in self._usage:
                last_reset = self._usage[user_id].get("last_reset")
                if last_reset and isinstance(last_reset, datetime):
                    if (now - last_reset).days >= 30:
                        self._usage[user_id]["tokens_used"] = 0
                        self._usage[user_id]["last_reset"] = now

    def can_use(self, user_id: str, tokens_needed: int) -> bool:
        """Check if user has remaining budget."""
        self.reset_if_needed(user_id)
        if user_id not in self._usage:
            self._usage[user_id] = {"tokens_used": 0, "last_reset": datetime.now()}
        used = self._usage[user_id].get("tokens_used", 0)
        if isinstance(used, int):
            return (used + tokens_needed) <= self.max_tokens
        return tokens_needed <= self.max_tokens

    def record_usage(self, user_id: str, tokens_used: int) -> None:
        """Record token usage."""
        if user_id not in self._usage:
            self._usage[user_id] = {"tokens_used": 0, "last_reset": datetime.now()}
        current = self._usage[user_id].get("tokens_used", 0)
        if isinstance(current, int):
            self._usage[user_id]["tokens_used"] = current + tokens_used

    def get_remaining(self, user_id: str) -> int:
        """Get remaining tokens for this month."""
        self.reset_if_needed(user_id)
        if user_id not in self._usage:
            return self.max_tokens
        used = self._usage[user_id].get("tokens_used", 0)
        if isinstance(used, int):
            return max(0, self.max_tokens - used)
        return self.max_tokens


class TokenOptimizer:
    """Main token optimization coordinator."""

    def __init__(self, max_tokens_per_month: int = 100_000):
        self.counter = TokenCounter()
        self.budget = TokenBudget(max_tokens_per_month)

    def should_use_prompt_caching(self, prompt: str) -> bool:
        """
        Determine if prompt should use Claude's native caching.
        Use caching if prompt is >1024 tokens (minimum for caching).
        """
        tokens = self.counter.count_text(prompt)
        return tokens > 1024

    def compress_response(self, response: str, max_length: int = 500) -> str:
        """Compress response to essential information."""
        if len(response) <= max_length:
            return response
        # Remove extra whitespace and truncate
        compressed = " ".join(response.split())
        return compressed[:max_length] + "..." if len(compressed) > max_length else compressed

    def estimate_api_call(
        self, prompt: str, system: Optional[str] = None, expected_output_tokens: int = 500
    ) -> Dict[str, Any]:
        """Estimate cost and tokens for an API call."""
        input_tokens = self.counter.count_prompt(prompt, system)
        output_tokens = expected_output_tokens
        cost = self.counter.estimate_cost(input_tokens, output_tokens)
        return {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
            "estimated_cost": cost["total_cost"],
            "use_caching": self.should_use_prompt_caching(prompt),
        }

    def optimize_request(self, user_id: str, prompt: str, system: Optional[str] = None) -> Dict[str, Any]:
        """Optimize request before sending to API."""
        estimate = self.estimate_api_call(prompt, system)

        # Check budget
        can_proceed = self.budget.can_use(user_id, estimate["total_tokens"])
        remaining = self.budget.get_remaining(user_id)

        return {
            **estimate,
            "can_proceed": can_proceed,
            "tokens_remaining": remaining,
            "optimization": {
                "use_caching": estimate["use_caching"],
                "compress_output": estimate["output_tokens"] > 2000,
                "stream": estimate["output_tokens"] > 5000,
            },
        }

    def record_api_call(self, user_id: str, input_tokens: int, output_tokens: int) -> None:
        """Record actual API usage."""
        total = input_tokens + output_tokens
        self.budget.record_usage(user_id, total)
        logger.info(f"Recorded {total} tokens for user {user_id}")


# Global optimizer instance
optimizer = TokenOptimizer()
