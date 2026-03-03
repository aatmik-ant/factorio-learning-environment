import os
import logging

from openai import AsyncOpenAI
from anthropic import AsyncAnthropic
from tenacity import retry, wait_exponential, stop_after_attempt, before_sleep_log

from fle.agents.llm.metrics import timing_tracker, track_timing_async
from fle.agents.llm.utils import (
    merge_contiguous_messages,
    remove_whitespace_blocks,
)


# Lazy import to avoid circular dependencies
def _get_api_key_manager():
    """Lazy import for API key manager to avoid circular imports."""
    try:
        from fle.eval.infra.api_key_manager import get_api_key_manager

        return get_api_key_manager
    except ImportError:
        return None


API_KEY_MANAGER_AVAILABLE = True  # Assume available, handle at runtime


class APIFactory:
    # Provider configurations
    PROVIDERS = {
        "open-router": {
            "base_url": "https://openrouter.ai/api/v1",
            "api_key_env": "OPEN_ROUTER_API_KEY",
            "key_manager_provider": "open-router",
            "model_transform": lambda m: m.replace("open-router-", "")
            if m.startswith("open-router-")
            else m,
        },
        "claude": {
            "base_url": "https://api.anthropic.com/v1",
            "api_key_env": "ANTHROPIC_API_KEY",
            "key_manager_provider": "anthropic",
        },
        "deepseek": {
            "base_url": "https://api.deepseek.com",
            "api_key_env": "DEEPSEEK_API_KEY",
            "key_manager_provider": "deepseek",
        },
        "gemini": {
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
            "api_key_env": "GEMINI_API_KEY",
            "key_manager_provider": "gemini",
        },
        "together": {
            "base_url": "https://api.together.xyz/v1",
            "api_key_env": "TOGETHER_API_KEY",
            "key_manager_provider": "together",
        },
        "openai": {
            "base_url": "https://api.openai.com/v1",
            "api_key_env": "OPENAI_API_KEY",
            "key_manager_provider": "openai",
        },
        "ollama": {
            "base_url": os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1"),
            "api_key_env": "OLLAMA_API_KEY",  # Ollama doesn't need a key, but API requires one
            "key_manager_provider": "ollama",
            "model_transform": lambda m: m.replace("ollama-", "", 1)
            if m.startswith("ollama-")
            else m,
        },
    }

    def __init__(self, model: str, beam: int = 1, api_key_config_file: str = None):
        """Initialize APIFactory

        Args:
            model: Model name to use
            beam: Beam size for sampling
            api_key_config_file: Optional path to API key config file
        """
        self.model = model
        self.beam = beam
        self.api_key_config_file = (
            api_key_config_file  # Store for child process reinitialization
        )
        self.api_key_manager = None

    def _get_provider_config(self, model: str) -> dict:
        """Get provider config based on model name

        Models with '/' in the name (e.g., 'anthropic/claude-sonnet-4')
        are OpenRouter models and should use OpenRouter API.
        """
        # Check if this is an OpenRouter model (contains '/')
        if "/" in model:
            return self.PROVIDERS["open-router"]

        # Otherwise, check for provider prefixes (must be at start of model name)
        for provider, config in self.PROVIDERS.items():
            if model.startswith(provider):
                return config
        # Default to Anthropic API for unknown model names
        return self.PROVIDERS["claude"]

    def _get_api_key(self, provider_config: dict) -> str:
        """Get API key with rotation if available

        Args:
            provider_config: Provider configuration dictionary

        Returns:
            API key string
        """
        # Try key manager first if available (reinitialize if needed due to multiprocessing)
        if "key_manager_provider" in provider_config:
            key_manager_provider = provider_config["key_manager_provider"]

            # Reinitialize API key manager in child process if needed
            if not self.api_key_manager:
                try:
                    config_file = (
                        self.api_key_config_file
                        or os.getenv("FLE_API_KEY_CONFIG_FILE")
                        or os.getenv("API_KEY_CONFIG_FILE")
                    )
                    if config_file:
                        get_api_key_manager_func = _get_api_key_manager()
                        if get_api_key_manager_func:
                            self.api_key_manager = get_api_key_manager_func(config_file)
                            logging.info(
                                f"Reinitialized API key manager in child process: {config_file}"
                            )
                except Exception as e:
                    logging.warning(
                        f"Failed to reinitialize API key manager in child process: {e}"
                    )

            if self.api_key_manager:
                rotated_key = self.api_key_manager.get_key(key_manager_provider)
                if rotated_key:
                    logging.debug(f"Using rotated key for {key_manager_provider}")
                    return rotated_key

        # Fallback to environment variable
        env_var = provider_config["api_key_env"]
        env_key = os.getenv(env_var)

        if env_key:
            logging.debug(f"Using environment key from {env_var}")
            return env_key

        # Ollama doesn't require an API key, but the OpenAI client needs something
        if env_var == "OLLAMA_API_KEY":
            return "ollama"

        raise ValueError(
            f"No API key available for provider. "
            f"Set {env_var} or configure key manager."
        )

    def _mark_key_result(
        self,
        provider_config: dict,
        api_key: str,
        success: bool,
        error: Exception = None,
    ):
        """Mark the result of using an API key

        Args:
            provider_config: Provider configuration
            api_key: The API key that was used
            success: Whether the API call was successful
            error: Error that occurred (if any)
        """
        if self.api_key_manager and "key_manager_provider" in provider_config:
            key_manager_provider = provider_config["key_manager_provider"]

            if success:
                self.api_key_manager.mark_key_success(key_manager_provider, api_key)
            elif error:
                self.api_key_manager.mark_key_error(
                    key_manager_provider, api_key, error
                )

    @track_timing_async("llm_api_call")
    @retry(wait=wait_exponential(multiplier=2, min=2, max=15), stop=stop_after_attempt(20), before_sleep=before_sleep_log(logging.getLogger(__name__), logging.WARNING))
    async def acall(self, **kwargs):
        model_to_use = kwargs.get("model", self.model)
        messages = kwargs.get("messages", [])

        # Get provider config
        provider_config = self._get_provider_config(model_to_use)

        # Apply model transform if specified
        if "model_transform" in provider_config:
            model_to_use = provider_config["model_transform"](model_to_use)

        # Prepare messages for text-only LLMs
        messages = remove_whitespace_blocks(messages)
        messages = merge_contiguous_messages(messages)

        # Get API key with rotation
        api_key = self._get_api_key(provider_config)

        # Use native Anthropic SDK for claude provider
        use_anthropic_native = provider_config.get("base_url", "").startswith("https://api.anthropic.com")

        if use_anthropic_native:
            kwargs_clean = {k: v for k, v in kwargs.items() if k not in ("messages", "model")}
            return await self._acall_anthropic(model_to_use, messages, api_key, provider_config, **kwargs_clean)

        # Create OpenAI-compatible client for other providers
        client = AsyncOpenAI(
            base_url=provider_config["base_url"],
            api_key=api_key,
            max_retries=0,  # We handle retries ourselves
        )

        try:
            # Build the API call parameters
            api_params = {
                "model": model_to_use,
                "messages": messages,
                "max_tokens": kwargs.get("max_tokens", 256),
                "temperature": kwargs.get("temperature", 0.3),
                "logit_bias": kwargs.get("logit_bias"),
                "n": kwargs.get("n_samples"),
                "stop": kwargs.get("stop_sequences"),
                "presence_penalty": kwargs.get("presence_penalty"),
                "frequency_penalty": kwargs.get("frequency_penalty"),
                "stream": False,
            }

            # Remove None values to avoid API errors
            api_params = {k: v for k, v in api_params.items() if v is not None}

            # Standard API call for all providers
            response = await client.chat.completions.create(**api_params)
            # Mark key as successful
            self._mark_key_result(provider_config, api_key, success=True)

            # Track reasoning tokens if available
            if hasattr(response, "usage") and hasattr(
                response.usage, "reasoning_tokens"
            ):
                async with timing_tracker.track_async(
                    "reasoning",
                    model=model_to_use,
                    tokens=response.usage.reasoning_tokens,
                ):
                    pass

            return response

        except Exception as e:
            # Mark key as having an error
            self._mark_key_result(provider_config, api_key, success=False, error=e)
            # Re-raise the exception to trigger retry mechanism
            raise

    async def _acall_anthropic(self, model, messages, api_key, provider_config, **kwargs):
        """Call the native Anthropic Messages API."""
        # Handle [1m] suffix (1M context window via beta header)
        betas = []
        if model.endswith("[1m]"):
            model = model[:-4]
            betas.append("context-1m-2025-08-07")
        # Enable server-side compaction (automatic context summarization)
        betas.append("compact-2026-01-12")
        client = AsyncAnthropic(api_key=api_key)
        kwargs.pop("messages", None)

        # Extract system message from messages list
        system_prompt = ""
        user_messages = []
        for msg in messages:
            if msg.get("role") == "system":
                system_prompt = msg.get("content", "")
            else:
                # If content is a list (native Anthropic content blocks, e.g. with
                # compaction blocks from prior responses), pass through unchanged.
                # Otherwise it's a string.
                user_messages.append({"role": msg["role"], "content": msg["content"]})

        try:
            api_params = {
                "model": model,
                "messages": user_messages,
                "max_tokens": kwargs.get("max_tokens", 4096),
                "temperature": kwargs.get("temperature", 0.3),
                # Server-side compaction: summarize when approaching ~700k tokens
                # (leaves headroom on 1M context). Custom instructions focus on
                # what matters for Factorio factory building.
                "context_management": {
                    "edits": [{
                        "type": "compact_20260112",
                        "trigger": {"type": "input_tokens", "value": 700000},
                        "instructions": (
                            "Summarize the Factorio factory-building history. "
                            "Preserve: (1) ALL entity positions you've placed (assemblers, chemical plants, pipes, inserters, chests, poles), "
                            "(2) which recipes are set on which machines, (3) the plan/TODO for what to build next, "
                            "(4) key issues/bugs encountered and their solutions, (5) current stockpile amounts of key items. "
                            "Use bullet points. Wrap in <summary></summary>."
                        ),
                    }]
                },
            }
            if system_prompt:
                # Prompt caching: cache the system prompt (29k+ tokens of API docs).
                # Read cost is 10x cheaper than normal input. Cache persists 5 minutes.
                api_params["system"] = [{
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"},
                }]
            # Also cache everything except the last user message (the fresh observation).
            # Max 4 cache_control blocks allowed — we use 2: system prompt + second-to-last msg.
            # IMPORTANT: strip cache_control from ALL messages first (they accumulate from
            # prior turns since we round-trip raw content blocks).
            def _strip_cache_control(content):
                if isinstance(content, list):
                    return [
                        {k: v for k, v in b.items() if k != "cache_control"}
                        if isinstance(b, dict) else b
                        for b in content
                    ]
                return content
            for m in user_messages:
                m["content"] = _strip_cache_control(m["content"])
            # Now add ONE cache breakpoint on the second-to-last message
            if len(user_messages) >= 2:
                second_last = user_messages[-2]
                content = second_last["content"]
                if isinstance(content, str):
                    user_messages[-2] = {
                        "role": second_last["role"],
                        "content": [{"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}],
                    }
                elif isinstance(content, list) and content:
                    content[-1] = {**content[-1], "cache_control": {"type": "ephemeral"}}

            logging.info(f"Anthropic API call: model={model}, messages={len(user_messages)}, max_tokens={api_params.get('max_tokens')}")
            response = await client.beta.messages.create(betas=betas, **api_params)
            usage = response.usage
            cache_info = ""
            if hasattr(usage, 'cache_creation_input_tokens') and usage.cache_creation_input_tokens:
                cache_info += f" +cache_write={usage.cache_creation_input_tokens}"
            if hasattr(usage, 'cache_read_input_tokens') and usage.cache_read_input_tokens:
                cache_info += f" +cache_read={usage.cache_read_input_tokens}"
            logging.info(f"Anthropic API response: {usage.input_tokens}in/{usage.output_tokens}out{cache_info}")
            if hasattr(usage, 'iterations') and usage.iterations:
                for it in usage.iterations:
                    if getattr(it, 'type', None) == 'compaction':
                        logging.info(f"  COMPACTION fired: {it.input_tokens}in → summary {it.output_tokens}out")
            self._mark_key_result(provider_config, api_key, success=True)

            # Extract text and preserve raw content blocks (including any compaction block).
            # The compaction block MUST be passed back on next request for context to be
            # properly truncated server-side.
            text_content = ""
            raw_content_blocks = []
            for block in response.content:
                # Serialize each block to a dict so it can round-trip through JSON/pydantic.
                # Use exclude_none=True to drop None fields like 'citations' that the API
                # includes on output but rejects on input ("Extra inputs are not permitted").
                if hasattr(block, 'model_dump'):
                    block_dict = block.model_dump(exclude_none=True)
                else:
                    block_dict = {k: v for k, v in dict(block).items() if v is not None}
                raw_content_blocks.append(block_dict)
                # Compaction blocks have .content not .text; thinking blocks may have
                # .text=None. Guard against None to avoid TypeError in string concat.
                text_val = getattr(block, "text", None)
                if text_val:
                    text_content += text_val

            class _Choice:
                def __init__(self, text):
                    self.message = type("M", (), {"content": text})()
                    self.text = text

            class _Usage:
                def __init__(self, inp, out):
                    self.prompt_tokens = inp
                    self.completion_tokens = out
                    self.input_tokens = inp
                    self.output_tokens = out

            class _Response:
                def __init__(self, choices, usage, raw_content):
                    self.choices = choices
                    self.usage = usage
                    # Native Anthropic content blocks (list of dicts). If this contains
                    # a compaction block, it MUST be used as the assistant content on
                    # the next API call rather than the extracted text.
                    self.anthropic_raw_content = raw_content

            wrapped = _Response(
                choices=[_Choice(text_content)],
                usage=_Usage(response.usage.input_tokens, response.usage.output_tokens),
                raw_content=raw_content_blocks,
            )
            return wrapped

        except Exception as e:
            logging.error(f"Anthropic API error: {type(e).__name__}: {e}")
            self._mark_key_result(provider_config, api_key, success=False, error=e)
            raise
