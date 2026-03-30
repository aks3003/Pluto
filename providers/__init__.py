"""Pluto AI provider module."""
from .base import AIProvider, AIResponse, ProviderCapabilities, ToolCall


def get_provider(settings) -> AIProvider:
    """Factory: create the right provider based on settings."""
    provider_name = settings.ai_provider

    if provider_name == "mistral":
        from .mistral_provider import MistralProvider
        return MistralProvider(settings)
    elif provider_name == "openai":
        from .openai_provider import OpenAIProvider
        return OpenAIProvider(settings)
    elif provider_name == "ollama":
        from .ollama_provider import OllamaProvider
        return OllamaProvider(settings)
    else:
        raise ValueError(f"Unknown AI provider: {provider_name}")
