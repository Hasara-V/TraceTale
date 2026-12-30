"""Answer cache: identical requests reuse the saved answer, to stay within free-tier limits."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from engine.llm.base import LLM


class KeyedCache:
    """Saved answers looked up by an explicit key (for example model, question and table versions)."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def _path(self, key: dict) -> Path:
        text = json.dumps(key, sort_keys=True, ensure_ascii=False)
        return self.folder / f"{hashlib.sha256(text.encode('utf-8')).hexdigest()}.json"

    def get(self, key: dict) -> str | None:
        path = self._path(key)
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))["answer"]

    def put(self, key: dict, answer: str) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self._path(key)
        tmp = path.with_suffix(".part")
        tmp.write_text(json.dumps({"key": key, "answer": answer}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)


class CachedLLM:
    def __init__(self, inner: LLM, folder: Path) -> None:
        self.inner = inner
        self.model = inner.model
        self.folder = folder
        self.hits = 0

    def _path(self, prompt: str, temperature: float, max_output_tokens: int) -> Path:
        key = json.dumps(
            {"model": self.model, "prompt": prompt, "t": temperature, "max": max_output_tokens},
            sort_keys=True,
        )
        return self.folder / f"{hashlib.sha256(key.encode('utf-8')).hexdigest()}.json"

    def generate(self, prompt: str, *, temperature: float = 0.0, max_output_tokens: int = 1024) -> str:
        path = self._path(prompt, temperature, max_output_tokens)
        if path.exists():
            self.hits += 1
            return json.loads(path.read_text(encoding="utf-8"))["answer"]
        answer = self.inner.generate(prompt, temperature=temperature, max_output_tokens=max_output_tokens)
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        tmp.write_text(json.dumps({"model": self.model, "answer": answer}), encoding="utf-8")
        tmp.replace(path)
        return answer
