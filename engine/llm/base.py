"""The one interface every AI model sits behind, so models can be swapped."""

from __future__ import annotations

from typing import Protocol


class LLMError(Exception):
    """An AI model problem with a plain-English message that is safe to show the user."""

    def __init__(self, code: str, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after = retry_after


class LLM(Protocol):
    model: str

    def generate(self, prompt: str, *, temperature: float = 0.0, max_output_tokens: int = 1024) -> str: ...


class FakeLLM:
    """Test double: returns canned replies and records prompts. Never touches the network."""

    def __init__(self, replies: list[str] | None = None, model: str = "fake-model") -> None:
        self.model = model
        self.replies = list(replies or ["OK"])
        self.prompts: list[str] = []

    def generate(self, prompt: str, *, temperature: float = 0.0, max_output_tokens: int = 1024) -> str:
        self.prompts.append(prompt)
        if len(self.replies) > 1:
            return self.replies.pop(0)
        return self.replies[0]
