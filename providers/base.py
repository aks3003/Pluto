"""
AI Provider — Abstract Base + Data Types.

Every provider implements this interface. The agent loop
never touches provider-specific APIs directly.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional, Any


@dataclass
class ProviderCapabilities:
    """What this provider can and can't do."""
    max_context_tokens: int = 32000
    max_output_tokens: int = 4096
    supports_json_mode: bool = False
    supports_tool_calls: bool = True
    supports_streaming: bool = False
    tokenizer_name: str = "approximate"    # "tiktoken:gpt-4o" | "mistral" | "approximate"
    cost_per_1k_input: float = 0.0         # USD. 0.0 = free
    cost_per_1k_output: float = 0.0
    requests_per_second: float = 1.0       # For rate limiter


@dataclass
class ToolCall:
    """A single tool call from the LLM."""
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class UsageInfo:
    """Token usage from a single API call."""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


@dataclass
class AIResponse:
    """Normalized response from any provider."""
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: UsageInfo = field(default_factory=UsageInfo)
    raw: Any = None  # Original provider response for debugging


class AIProvider(ABC):
    """
    Abstract base for all AI providers.
    
    The contract:
    - chat_complete() takes messages + tools, returns AIResponse
    - capabilities tells the agent what this provider supports
    - Provider handles its own auth, retries, rate limiting
    """

    def __init__(self, settings):
        self.settings = settings
        self._capabilities: Optional[ProviderCapabilities] = None

    @property
    def capabilities(self) -> ProviderCapabilities:
        """Get provider capabilities. Subclasses set this in __init__."""
        if self._capabilities is None:
            self._capabilities = ProviderCapabilities()
        return self._capabilities

    @abstractmethod
    async def chat_complete(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> AIResponse:
        """
        Send messages to the LLM and get a response.
        
        Args:
            messages: Chat history in OpenAI format [{"role": "...", "content": "..."}]
            tools: Tool schemas in OpenAI format (optional)
            max_tokens: Override max output tokens (optional)
            json_mode: Request JSON output if provider supports it
            
        Returns:
            AIResponse with content, tool_calls, and usage info
        """
        ...

    @abstractmethod
    async def health_check(self) -> bool:
        """Quick check that the provider API is reachable. Returns True if OK."""
        ...

    @property
    def name(self) -> str:
        """Human-readable provider name."""
        return self.__class__.__name__

    def estimate_cost(self, usage: UsageInfo) -> float:
        """Estimate cost in USD for a single API call."""
        caps = self.capabilities
        input_cost = (usage.prompt_tokens / 1000) * caps.cost_per_1k_input
        output_cost = (usage.completion_tokens / 1000) * caps.cost_per_1k_output
        return round(input_cost + output_cost, 6)
