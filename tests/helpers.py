"""Общие помощники тестов: временный конфиг, фейковые ИИ и транспорт."""
from __future__ import annotations

import hashlib
import hmac
from pathlib import Path
from typing import Any

from bot_whatsapp.config import Config

BASE_DIR = Path(__file__).resolve().parent.parent
DEMO_KNOWLEDGE = (BASE_DIR / "knowledge" / "FAQ.md").read_text(encoding="utf-8")


def make_config(tmp_dir: Path, **overrides: Any) -> Config:
    params: dict[str, Any] = {
        "base_dir": BASE_DIR,
        "data_dir": Path(tmp_dir) / "data",
        "whatsapp_token": "test-token",
        "phone_number_id": "1234567890",
        "app_secret": "test-secret",
        "verify_token": "verify-me",
        "knowledge_file": str(BASE_DIR / "knowledge" / "FAQ.md"),
        "operator_contact": "@mayak_admin",
        "bot_name": "Ассистент «Маяк»",
        "llm_api_key": "",
    }
    params.update(overrides)
    return Config(**params)


class FakeAI:
    def __init__(
        self,
        answer_text: str = "Ответ ИИ.",
        available: bool = True,
        error: Exception | None = None,
    ):
        self.answer_text = answer_text
        self._available = available
        self.error = error
        self.calls: list[dict[str, Any]] = []

    @property
    def available(self) -> bool:
        return self._available

    def answer(self, system_prompt: str, messages: list[dict[str, str]]) -> str | None:
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "messages": [dict(message) for message in messages],
            }
        )
        if self.error:
            raise self.error
        return self.answer_text


class FakePost:
    def __init__(self, response: dict[str, Any] | None = None, error: Exception | None = None):
        self.response = response or {"messages": [{"id": "wamid.out"}]}
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self, url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int
    ) -> dict[str, Any]:
        self.calls.append({"url": url, "payload": payload, "headers": headers, "timeout": timeout})
        if self.error:
            raise self.error
        return self.response


class FakeGet:
    def __init__(self, response: dict[str, Any] | None = None, error: Exception | None = None):
        self.response = response or {
            "display_phone_number": "15550000000",
            "verified_name": "Demo Business",
            "quality_rating": "GREEN",
        }
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def __call__(self, url: str, headers: dict[str, str], timeout: int) -> dict[str, Any]:
        self.calls.append({"url": url, "headers": headers, "timeout": timeout})
        if self.error:
            raise self.error
        return self.response


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def text_message(
    sender: str = "79991234567",
    text: str = "Сколько стоит занятие?",
    message_id: str = "wamid.text.1",
    timestamp: str = "1766550000",
) -> dict[str, Any]:
    return {
        "from": sender,
        "id": message_id,
        "timestamp": timestamp,
        "text": {"body": text},
        "type": "text",
    }


def build_payload(
    messages: list[dict[str, Any]] | None = None,
    statuses: list[dict[str, Any]] | None = None,
    contacts: list[dict[str, Any]] | None = None,
    phone_number_id: str = "1234567890",
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "messaging_product": "whatsapp",
        "metadata": {
            "display_phone_number": "15550000000",
            "phone_number_id": phone_number_id,
        },
    }
    if contacts is not None:
        value["contacts"] = contacts
    if messages is not None:
        value["messages"] = messages
    if statuses is not None:
        value["statuses"] = statuses
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba-1",
                "changes": [{"field": "messages", "value": value}],
            }
        ],
    }


def contacts_for(*items: tuple[str, str]) -> list[dict[str, Any]]:
    return [
        {"profile": {"name": name}, "wa_id": wa_id}
        for wa_id, name in items
    ]
