"""ИИ-слой: любой OpenAI-совместимый API (RouterAI, OpenRouter, OpenAI и др.)."""
from __future__ import annotations

import logging
from typing import Any

import requests

from .config import Config

log = logging.getLogger("bot_whatsapp.ai")


class AIClient:
    def __init__(self, config: Config):
        self.config = config

    @property
    def available(self) -> bool:
        return self.config.ai_enabled

    def answer(self, system_prompt: str, messages: list[dict[str, str]]) -> str | None:
        """Возвращает текст ответа или None при ошибке/недоступности ИИ."""
        if not self.available:
            return None
        url = f"{self.config.llm_base_url}/chat/completions"
        payload: dict[str, Any] = {
            "model": self.config.llm_model,
            "messages": [{"role": "system", "content": system_prompt}, *messages],
            "temperature": self.config.llm_temperature,
            "max_tokens": self.config.llm_max_tokens,
        }
        headers = {
            "Authorization": f"Bearer {self.config.llm_api_key}",
            "Content-Type": "application/json",
        }
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=self.config.llm_timeout)
        except requests.RequestException as exc:
            # В тексте исключения нет заголовка Authorization, но ключ на всякий случай маскируем.
            log.warning("ИИ недоступен: %s", self._safe(str(exc)))
            return None
        if resp.status_code >= 400:
            log.warning("ИИ вернул HTTP %s: %s", resp.status_code, self._safe(resp.text[:200]))
            return None
        try:
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            log.warning("Некорректный ответ ИИ: %s", self._safe(str(exc)))
            return None
        if not isinstance(content, str):
            return None
        content = content.strip()
        return content or None

    def _safe(self, text: str) -> str:
        key = self.config.llm_api_key
        if key and key in text:
            text = text.replace(key, "***")
        return text
