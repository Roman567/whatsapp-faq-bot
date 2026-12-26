"""Клиент WhatsApp Cloud API, проверка подписи и разбор вебхуков."""
from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from typing import Any, Callable

import requests

from .config import Config
from .phones import normalize_phone

DEFAULT_TIMEOUT = 15
MAX_TEXT_LEN = 4000

PostFn = Callable[[str, dict[str, Any], dict[str, str], int], dict[str, Any]]
GetFn = Callable[[str, dict[str, str], int], dict[str, Any]]


class WhatsAppError(RuntimeError):
    """Ошибка WhatsApp Cloud API или отсутствие настроек."""


def verify_signature(app_secret: str, raw_body: bytes, signature_header: str | None) -> bool:
    """Проверяет заголовок X-Hub-Signature-256 (HMAC-SHA256 от сырого тела)."""
    if not app_secret or not signature_header:
        return False
    header = signature_header.strip()
    if not header.startswith("sha256="):
        return False
    digest = hmac.new(app_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    expected = f"sha256={digest}"
    return hmac.compare_digest(expected, header)


@dataclass
class IncomingMessage:
    message_id: str
    sender: str
    name: str
    type: str
    text: str
    timestamp: str
    phone_number_id: str = ""

    @property
    def supported(self) -> bool:
        """Текст, кнопка или пункт списка — то, что бот умеет понимать."""
        return bool(self.text)


@dataclass
class StatusUpdate:
    message_id: str
    status: str
    recipient: str
    timestamp: str
    phone_number_id: str = ""


def _extract_text(msg: dict[str, Any]) -> str:
    mtype = str(msg.get("type") or "")
    if mtype == "text":
        return str((msg.get("text") or {}).get("body") or "").strip()
    if mtype == "button":
        return str((msg.get("button") or {}).get("text") or "").strip()
    if mtype == "interactive":
        interactive = msg.get("interactive") or {}
        if isinstance(interactive, dict):
            for key in ("button_reply", "list_reply"):
                reply = interactive.get(key)
                if isinstance(reply, dict):
                    title = str(reply.get("title") or "").strip()
                    if title:
                        return title
    return ""


def parse_webhook(payload: Any) -> tuple[list[IncomingMessage], list[StatusUpdate]]:
    """Разбирает payload вебхука Meta на входящие сообщения и статусы доставки."""
    messages: list[IncomingMessage] = []
    statuses: list[StatusUpdate] = []
    if not isinstance(payload, dict) or payload.get("object") != "whatsapp_business_account":
        return messages, statuses
    for entry in payload.get("entry") or []:
        if not isinstance(entry, dict):
            continue
        for change in entry.get("changes") or []:
            if not isinstance(change, dict):
                continue
            value = change.get("value") or {}
            if not isinstance(value, dict):
                continue
            metadata = value.get("metadata") or {}
            phone_id = str(metadata.get("phone_number_id") or "")

            names: dict[str, str] = {}
            for contact in value.get("contacts") or []:
                if not isinstance(contact, dict):
                    continue
                wa_id = normalize_phone(str(contact.get("wa_id") or ""))
                profile = contact.get("profile") or {}
                if wa_id and isinstance(profile, dict):
                    names[wa_id] = str(profile.get("name") or "").strip()

            for msg in value.get("messages") or []:
                if not isinstance(msg, dict):
                    continue
                mtype = str(msg.get("type") or "")
                # Реакции и системные события не требуют ответа бота.
                if mtype in ("reaction", "system"):
                    continue
                sender = normalize_phone(str(msg.get("from") or ""))
                text = _extract_text(msg)
                messages.append(
                    IncomingMessage(
                        message_id=str(msg.get("id") or ""),
                        sender=sender,
                        name=names.get(sender, ""),
                        type=mtype or ("text" if text else "unknown"),
                        text=text,
                        timestamp=str(msg.get("timestamp") or ""),
                        phone_number_id=phone_id,
                    )
                )

            for status in value.get("statuses") or []:
                if not isinstance(status, dict):
                    continue
                statuses.append(
                    StatusUpdate(
                        message_id=str(status.get("id") or ""),
                        status=str(status.get("status") or ""),
                        recipient=normalize_phone(str(status.get("recipient_id") or "")),
                        timestamp=str(status.get("timestamp") or ""),
                        phone_number_id=phone_id,
                    )
                )
    return messages, statuses


def split_message(text: str, limit: int = MAX_TEXT_LEN) -> list[str]:
    """Режет длинный ответ на части не длиннее limit символов."""
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    rest = text
    while len(rest) > limit:
        cut = rest.rfind("\n\n", 0, limit + 1)
        if cut < limit // 2:
            cut = rest.rfind("\n", 0, limit + 1)
        if cut < limit // 2:
            cut = rest.rfind(" ", 0, limit + 1)
        if cut < limit // 2:
            cut = limit
        chunk = rest[:cut].rstrip()
        if chunk:
            chunks.append(chunk)
        rest = rest[cut:].lstrip()
    if rest:
        chunks.append(rest)
    return chunks


class WhatsAppClient:
    """Отправка сообщений и служебные запросы к Graph API."""

    def __init__(
        self,
        config: Config,
        http_post: PostFn | None = None,
        http_get: GetFn | None = None,
        timeout: int = DEFAULT_TIMEOUT,
    ):
        self.config = config
        self.timeout = timeout
        self._post_fn = http_post or self._default_post
        self._get_fn = http_get or self._default_get

    @property
    def configured(self) -> bool:
        return self.config.whatsapp_configured

    # ---------- Транспорт ----------
    @staticmethod
    def _parse_response(resp: requests.Response) -> dict[str, Any]:
        try:
            data = resp.json()
        except ValueError:
            data = None
        if resp.status_code >= 400:
            detail = ""
            if isinstance(data, dict):
                error = data.get("error") or {}
                if isinstance(error, dict):
                    detail = str(error.get("message") or "")
                    code = error.get("code")
                    if code is not None:
                        detail = f"{detail} (код {code})" if detail else f"код {code}"
            raise WhatsAppError(
                f"WhatsApp API HTTP {resp.status_code}: {detail or resp.text[:200]}"
            )
        return data if isinstance(data, dict) else {}

    def _default_post(
        self, url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int
    ) -> dict[str, Any]:
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=timeout)
        except requests.RequestException as exc:
            raise WhatsAppError(f"Нет связи с WhatsApp API: {exc}") from exc
        return self._parse_response(resp)

    def _default_get(
        self, url: str, headers: dict[str, str], timeout: int
    ) -> dict[str, Any]:
        try:
            resp = requests.get(url, headers=headers, timeout=timeout)
        except requests.RequestException as exc:
            raise WhatsAppError(f"Нет связи с WhatsApp API: {exc}") from exc
        return self._parse_response(resp)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.config.whatsapp_token}",
            "Content-Type": "application/json",
        }

    def _messages_url(self) -> str:
        return (
            f"https://graph.facebook.com/{self.config.graph_version}/"
            f"{self.config.phone_number_id}/messages"
        )

    # ---------- Публичные методы ----------
    def send_text(self, to: str, text: str) -> list[dict[str, Any]]:
        """Отправляет текст (при необходимости несколькими частями)."""
        if not self.configured:
            raise WhatsAppError(
                "WhatsApp не настроен: задайте WHATSAPP_TOKEN и WHATSAPP_PHONE_NUMBER_ID"
            )
        recipient = normalize_phone(to)
        if not recipient:
            raise WhatsAppError("Пустой номер получателя")
        chunks = split_message(text)
        if not chunks:
            return []
        results: list[dict[str, Any]] = []
        for chunk in chunks:
            payload = {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": recipient,
                "type": "text",
                "text": {"preview_url": False, "body": chunk},
            }
            results.append(
                self._post_fn(self._messages_url(), payload, self._headers(), self.timeout)
            )
        return results

    def get_business_info(self) -> dict[str, Any]:
        """Проверка токена и номера: GET /{phone_number_id}."""
        if not self.configured:
            raise WhatsAppError(
                "WhatsApp не настроен: задайте WHATSAPP_TOKEN и WHATSAPP_PHONE_NUMBER_ID"
            )
        url = (
            f"https://graph.facebook.com/{self.config.graph_version}/"
            f"{self.config.phone_number_id}"
            "?fields=display_phone_number,verified_name,quality_rating"
        )
        return self._get_fn(url, self._headers(), self.timeout)
