"""Model selection."""

from __future__ import annotations

from langchain_core.language_models import BaseChatModel

from firebreak.llm.offline import OfflineModel
from firebreak.settings import Settings

__all__ = ["OfflineModel", "get_model"]


def get_model(settings: Settings) -> BaseChatModel:
    """The offline model, or any provider LangChain supports, chosen by ``FIREBREAK_MODEL``."""
    if settings.model == "offline":
        return OfflineModel(think_time=settings.offline_think_time)
    from langchain.chat_models import init_chat_model

    model: BaseChatModel = init_chat_model(settings.model, max_tokens=settings.max_tokens)
    return model
