"""Storm AI OpenAI LLM Provider Integration.

Provides production-grade OpenAI language model integration with explicit model configuration,
request timeouts, robust error categorization, secret redaction, and seamless integration
with Stanford STORM and Co-STORM engine configurations.
"""

import contextvars
import logging
import os
import re
from typing import Any, Dict, List, Optional, Union

from openai import AsyncOpenAI, OpenAI
from openai import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AuthenticationError as OpenAIAuthError,
    RateLimitError as OpenAIRateLimitError,
)

from app.core.config import settings
from app.core.exceptions import (
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderError,
    ProviderQuotaError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)

logger = logging.getLogger("storm_ai.providers.openai")

_API_KEY_PATTERN = re.compile(r"sk-[a-zA-Z0-9_-]{15,}")


def sanitize_text(text: str) -> str:
    """Mask potential OpenAI API keys from strings to prevent accidental leakage in logs."""
    if not text:
        return ""
    return _API_KEY_PATTERN.sub("[REDACTED_OPENAI_KEY]", str(text))


class OpenAIProvider:
    """Production OpenAI Language Model Provider."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        temperature: Optional[float] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = 0,
        allow_live_execution: Optional[bool] = None,
    ):
        raw_key = api_key or settings.OPENAI_API_KEY or os.getenv("OPENAI_API_KEY")
        self._api_key = raw_key.strip() if raw_key else None
        self.model = model or settings.OPENAI_MODEL or "gpt-4o-mini"
        self.temperature = temperature if temperature is not None else settings.OPENAI_TEMPERATURE
        self.timeout = timeout if timeout is not None else settings.OPENAI_REQUEST_TIMEOUT
        self.max_retries = max_retries if max_retries is not None else 0
        self.allow_live_execution = (
            bool(settings.ALLOW_REAL_PROVIDER_EXECUTION)
            if allow_live_execution is None
            else bool(allow_live_execution)
        )

        self._client: Optional[OpenAI] = None
        self._async_client: Optional[AsyncOpenAI] = None
        self._usage_var: contextvars.ContextVar[Optional[Dict[str, Any]]] = contextvars.ContextVar(
            f"openai_usage_{id(self)}", default=None
        )

    def _record_response_usage(self, response: Any) -> None:
        """Capture provider-reported token usage scoped safely to the current thread/task context."""
        usage = getattr(response, "usage", None)
        if usage is None:
            self._usage_var.set(None)
            return
        prompt_tokens = getattr(usage, "prompt_tokens", None)
        completion_tokens = getattr(usage, "completion_tokens", None)
        total_tokens = getattr(usage, "total_tokens", None)
        if isinstance(prompt_tokens, bool) or not isinstance(prompt_tokens, int):
            prompt_tokens = None
        if isinstance(completion_tokens, bool) or not isinstance(completion_tokens, int):
            completion_tokens = None
        if isinstance(total_tokens, bool) or not isinstance(total_tokens, int):
            total_tokens = (
                (prompt_tokens + completion_tokens)
                if prompt_tokens is not None and completion_tokens is not None
                else None
            )
        if prompt_tokens is None and completion_tokens is None:
            self._usage_var.set(None)
            return
        self._usage_var.set({
            "input_tokens": prompt_tokens,
            "output_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "usage_known": prompt_tokens is not None and completion_tokens is not None,
        })

    def get_last_usage(self) -> Optional[Dict[str, Any]]:
        """Return token usage captured from the most recent completion in this execution context."""
        return self._usage_var.get()

    def __repr__(self) -> str:
        masked = f"...{self._api_key[-4:]}" if self._api_key and len(self._api_key) > 4 else "NOT_SET"
        return f"<OpenAIProvider model={self.model!r} key={masked!r} timeout={self.timeout} max_retries={self.max_retries}>"

    @property
    def is_configured(self) -> bool:
        """Check whether an API key has been supplied."""
        return bool(self._api_key)

    def _require_configured(self) -> None:
        if not self.is_configured:
            raise ProviderConfigurationError(
                "OpenAI API key is not configured. Please set OPENAI_API_KEY in the environment."
            )

    def _require_live_execution_authorized(self) -> None:
        if settings.STORM_MOCK_ENGINE or not self.allow_live_execution:
            raise ProviderConfigurationError("Real provider execution is not authorized for this process.")

    def get_client(self) -> OpenAI:
        """Lazy-initialize synchronous OpenAI client with explicit timeout and retry policy."""
        self._require_configured()
        self._require_live_execution_authorized()
        if self._client is None:
            self._client = OpenAI(
                api_key=self._api_key,
                timeout=self.timeout,
                max_retries=self.max_retries,
            )
        return self._client

    def get_async_client(self) -> AsyncOpenAI:
        """Lazy-initialize asynchronous OpenAI client with explicit timeout and retry policy."""
        self._require_configured()
        self._require_live_execution_authorized()
        if self._async_client is None:
            self._async_client = AsyncOpenAI(
                api_key=self._api_key,
                timeout=self.timeout,
                max_retries=self.max_retries,
            )
        return self._async_client

    def validate_credentials(self) -> Dict[str, Any]:
        """Validate API key credentials by issuing a lightweight API call.

        Returns:
            Dict containing validation status and accessible model metadata.
        Raises:
            ProviderAuthenticationError, ProviderQuotaError, ProviderTimeoutError, etc.
        """
        client = self.get_client()
        try:
            # Fast lightweight verification: list models
            models_page = client.models.list()
            accessible_ids = [m.id for m in models_page]
            logger.info("OpenAI credentials validated successfully. Found %d models.", len(accessible_ids))
            return {
                "valid": True,
                "configured_model": self.model,
                "model_count": len(accessible_ids),
                "model_available": self.model in accessible_ids,
            }
        except Exception as exc:
            self._handle_openai_exception(exc)

    def generate_text(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        max_tokens: int = 1000,
        model: Optional[str] = None,
        temperature: Optional[float] = None,
        max_retries: Optional[int] = None,
    ) -> str:
        """Generate text completion synchronously with timeout, per-call retry isolation, and error mapping."""
        client = self.get_client()
        if max_retries is not None and hasattr(client, "with_options"):
            client = client.with_options(max_retries=max(0, int(max_retries)))
        messages: List[Dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        target_model = model or self.model
        temp = temperature if temperature is not None else self.temperature

        try:
            self._usage_var.set(None)
            response = client.chat.completions.create(
                model=target_model,
                messages=messages,
                max_tokens=max_tokens,
                temperature=temp,
            )
            self._record_response_usage(response)
            choice = response.choices[0]
            return choice.message.content or ""
        except Exception as exc:
            self._handle_openai_exception(exc)

    async def generate_text_async(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        max_tokens: int = 1000,
        model: Optional[str] = None,
        temperature: Optional[float] = None,
        max_retries: Optional[int] = None,
    ) -> str:
        """Generate text completion asynchronously with timeout, per-call retry isolation, and error mapping."""
        async_client = self.get_async_client()
        if max_retries is not None and hasattr(async_client, "with_options"):
            async_client = async_client.with_options(max_retries=max(0, int(max_retries)))
        messages: List[Dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        target_model = model or self.model
        temp = temperature if temperature is not None else self.temperature

        try:
            self._usage_var.set(None)
            response = await async_client.chat.completions.create(
                model=target_model,
                messages=messages,
                max_tokens=max_tokens,
                temperature=temp,
            )
            self._record_response_usage(response)
            choice = response.choices[0]
            return choice.message.content or ""
        except Exception as exc:
            self._handle_openai_exception(exc)

    def _handle_openai_exception(self, exc: Exception) -> None:
        """Map raw OpenAI exceptions to sanitized domain exceptions."""
        raw_msg = sanitize_text(str(exc))
        lower_msg = raw_msg.lower()

        if isinstance(exc, OpenAIAuthError):
            logger.error("OpenAI authentication failure: %s", raw_msg)
            raise ProviderAuthenticationError(f"OpenAI authentication failed: {raw_msg}") from exc

        if isinstance(exc, OpenAIRateLimitError):
            if "quota" in lower_msg or "credit" in lower_msg or "billing" in lower_msg:
                logger.error("OpenAI quota exhausted: %s", raw_msg)
                raise ProviderQuotaError(
                    f"OpenAI API quota exceeded: {raw_msg}. Please check your account credits."
                ) from exc
            logger.error("OpenAI rate limit exceeded: %s", raw_msg)
            raise ProviderRateLimitError(f"OpenAI rate limit exceeded: {raw_msg}") from exc

        if isinstance(exc, APITimeoutError):
            logger.error("OpenAI request timed out after %0.1fs: %s", self.timeout, raw_msg)
            raise ProviderTimeoutError(f"OpenAI request timed out after {self.timeout}s: {raw_msg}") from exc

        if isinstance(exc, APIConnectionError):
            logger.error("OpenAI connection failed: %s", raw_msg)
            raise ProviderConnectionError(f"OpenAI connection error: {raw_msg}") from exc

        if isinstance(exc, APIError):
            logger.error("OpenAI API error: %s", raw_msg)
            raise ProviderError(f"OpenAI API error: {raw_msg}") from exc

        # Litellm-wrapped rate limit error check
        if "insufficient_quota" in lower_msg or "credit_balance_exhausted" in lower_msg:
            raise ProviderQuotaError(f"OpenAI quota exhausted: {raw_msg}") from exc

        logger.error("Unexpected OpenAI execution error: %s", raw_msg)
        raise ProviderError(f"OpenAI execution error: {raw_msg}") from exc
