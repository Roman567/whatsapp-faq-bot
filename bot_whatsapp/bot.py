"""Логика AI FAQ-бота, не зависящая от WhatsApp и веба."""
from __future__ import annotations

import logging
import re
from typing import Protocol

from .config import Config
from .knowledge import FaqEntry, build_system_prompt, fallback_answer, load_knowledge, split_faq_entries
from .phones import normalize_phone
from .store import Store

log = logging.getLogger("bot_whatsapp.bot")

MAX_USER_CHARS = 2000

HANDOFF_TRIGGERS = {
    "оператор",
    "оператору",
    "человек",
    "живой человек",
    "позвать оператора",
    "позовите оператора",
    "передать оператору",
    "передай оператору",
    "соединить с оператором",
    "соедините с оператором",
    "хочу к человеку",
    "хочу к оператору",
    "нужен человек",
    "нужен оператор",
    "позвать человека",
    "позовите человека",
    "/operator",
    "/human",
}
RESUME_TRIGGERS = {
    "бот",
    "вернуться к боту",
    "верни бота",
    "позвать бота",
    "снова бот",
    "стоп оператор",
    "/bot",
}
RESET_TRIGGERS = {"/start", "начать", "старт", "сброс", "заново", "/reset"}

MEDIA_LABELS = {
    "image": "изображение",
    "audio": "аудио",
    "voice": "голосовое сообщение",
    "video": "видео",
    "document": "документ",
    "sticker": "стикер",
    "location": "геолокация",
    "contacts": "контакт",
    "order": "заказ",
    "unknown": "вложение",
}


class AILike(Protocol):
    @property
    def available(self) -> bool: ...

    def answer(self, system_prompt: str, messages: list[dict[str, str]]) -> str | None: ...


def _normalize_command(text: str) -> str:
    value = (text or "").strip().lower().replace("ё", "е")
    value = re.sub(r"\s+", " ", value)
    return value.strip(" .,!?;:—-")


class FaqBot:
    """Обрабатывает сообщение пользователя и возвращает текст ответа.

    Не зависит от транспорта: тот же класс используют вебхук и локальный
    симулятор `python run.py simulate`.
    """

    def __init__(
        self,
        config: Config,
        store: Store,
        ai: AILike | None = None,
        knowledge: str | None = None,
    ):
        self.config = config
        self.store = store
        self.ai = ai
        self._fixed_knowledge = knowledge

    # ---------- Публичные методы ----------
    def handle(self, phone: str, text: str, name: str | None = None) -> str | None:
        """Возвращает ответ бота или None, если отвечать не нужно (режим оператора)."""
        phone = normalize_phone(phone) or phone
        raw = (text or "").strip()
        if not raw:
            return None
        cmd = _normalize_command(raw)

        # 1. Сброс диалога работает всегда, даже в режиме оператора.
        if cmd in RESET_TRIGGERS:
            self.store.clear_history(phone)
            greeting = self.config.greeting_text
            self.store.add_message(phone, "assistant", greeting, name)
            return greeting

        # 2. Возврат к боту из режима оператора.
        if self.store.is_handoff(phone):
            if cmd in RESUME_TRIGGERS:
                self.store.set_handoff(phone, False)
                reply = "Хорошо, я снова на связи. Задайте вопрос."
                self.store.add_message(phone, "assistant", reply, name)
                return reply
            # Пользователь пишет для живого специалиста — молчим, но сохраняем реплику.
            self.store.add_message(phone, "user", raw[:MAX_USER_CHARS], name)
            return None

        # 3. Передача диалога человеку.
        if cmd in HANDOFF_TRIGGERS:
            self.store.add_message(phone, "user", raw[:MAX_USER_CHARS], name)
            self.store.set_handoff(phone, True)
            reply = self._handoff_reply()
            self.store.add_message(phone, "assistant", reply, name)
            return reply

        # 4. Обычный вопрос.
        question = raw[:MAX_USER_CHARS]
        first_contact = not self.store.has_history(phone)
        self.store.add_message(phone, "user", question, name)
        answer = self._answer(phone, question)
        self.store.add_message(phone, "assistant", answer, name)
        if first_contact:
            return f"{self.config.greeting_text}\n\n{answer}"
        return answer

    def handle_unsupported(self, phone: str, name: str | None, msg_type: str) -> str | None:
        """Вежливый ответ на голосовые, фото, документы и прочие не-текстовые сообщения."""
        phone = normalize_phone(phone) or phone
        label = MEDIA_LABELS.get(msg_type or "unknown", "вложение")
        if self.store.is_handoff(phone):
            self.store.add_message(phone, "user", f"[{label}]", name)
            return None
        first_contact = not self.store.has_history(phone)
        self.store.add_message(phone, "user", f"[{label}]", name)
        reply = (
            "Пока я умею отвечать только на текстовые сообщения. "
            "Напишите вопрос текстом, или напишите «оператор» — передам диалог специалисту."
        )
        if self.config.operator_contact:
            reply += f" Контакт специалиста: {self.config.operator_contact}."
        self.store.add_message(phone, "assistant", reply, name)
        if first_contact:
            return f"{self.config.greeting_text}\n\n{reply}"
        return reply

    # ---------- Внутреннее ----------
    def _knowledge_text(self) -> str:
        if self._fixed_knowledge is not None:
            return self._fixed_knowledge
        return load_knowledge(self.config.knowledge_path)

    def _answer(self, phone: str, question: str) -> str:
        knowledge = self._knowledge_text()
        entries = split_faq_entries(knowledge)
        ai_available = bool(self.ai is not None and self.ai.available)

        if ai_available:
            system_prompt = build_system_prompt(self.config, knowledge)
            history = self.store.history(phone, self.config.max_history_messages)
            try:
                answer = self.ai.answer(system_prompt, history)  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001 — сбой ИИ не должен ронять вебхук
                log.exception("ИИ-клиент завершился с ошибкой")
                answer = None
            if answer:
                return answer.strip()
            # ИИ не ответил — пробуем найти ответ по ключевым словам.
            found = fallback_answer(question, entries)
            if found:
                return found
            return self._ai_error_text()

        found = fallback_answer(question, entries)
        if found:
            return found
        return self._unknown_text()

    def _contact_suffix(self) -> str:
        contact = self.config.operator_contact
        return f" Контакт специалиста: {contact}." if contact else ""

    def _handoff_reply(self) -> str:
        reply = "Диалог передан живому специалисту."
        if self.config.operator_contact:
            reply += f" Специалист на связи: {self.config.operator_contact}."
        reply += " Чтобы вернуться к боту, напишите «бот»."
        return reply

    def _unknown_text(self) -> str:
        return (
            "В базе знаний пока нет ответа на этот вопрос. "
            "Напишите «оператор» — передам диалог специалисту."
            f"{self._contact_suffix()}"
        )

    def _ai_error_text(self) -> str:
        return (
            "Не получилось получить ответ. Попробуйте переформулировать вопрос "
            "или напишите «оператор» — передам диалог специалисту."
            f"{self._contact_suffix()}"
        )
