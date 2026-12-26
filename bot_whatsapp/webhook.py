"""HTTP-вебхук WhatsApp Cloud API (Flask)."""
from __future__ import annotations

import hmac
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from flask import Flask, Response, jsonify, request

from .ai import AIClient
from .bot import FaqBot
from .config import Config
from .phones import mask_phone
from .store import Store
from .whatsapp import (
    IncomingMessage,
    StatusUpdate,
    WhatsAppClient,
    WhatsAppError,
    parse_webhook,
    verify_signature,
)

log = logging.getLogger("bot_whatsapp.webhook")


def create_app(
    config: Config,
    store: Store | None = None,
    ai: Any = None,
    client: WhatsAppClient | None = None,
    bot: FaqBot | None = None,
    process_inline: bool = False,
) -> Flask:
    """Собирает Flask-приложение с вебхуком.

    process_inline=True — обрабатывать сообщения синхронно (для тестов);
    по умолчанию обработка идёт в фоне, чтобы Meta сразу получила 200.
    """
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024

    store = store or Store(config.db_path)
    if ai is None:
        ai = AIClient(config)
    if client is None:
        client = WhatsAppClient(config)
    if bot is None:
        bot = FaqBot(config, store, ai=ai)
    executor = None if process_inline else ThreadPoolExecutor(
        max_workers=4, thread_name_prefix="wa-bot"
    )
    app.extensions["whatsapp_store"] = store
    app.extensions["whatsapp_bot"] = bot

    def process_message(msg: IncomingMessage) -> None:
        try:
            if not msg.sender:
                return
            if msg.text:
                reply = bot.handle(msg.sender, msg.text, name=msg.name or None)
            else:
                reply = bot.handle_unsupported(msg.sender, msg.name or None, msg.type)
            if not reply:
                log.info(
                    "Входящее от %s: автоответ не требуется (режим оператора)",
                    mask_phone(msg.sender),
                )
                return
            if not client.configured:
                log.warning(
                    "WhatsApp не настроен — ответ для %s не отправлен: %s",
                    mask_phone(msg.sender),
                    reply[:120],
                )
                return
            client.send_text(msg.sender, reply)
            log.info("Ответ отправлен %s (%s)", mask_phone(msg.sender), msg.type)
        except WhatsAppError as exc:
            log.error("Не удалось отправить ответ %s: %s", mask_phone(msg.sender), exc)
        except Exception:  # noqa: BLE001 — одно сообщение не должно ронять обработчик
            log.exception("Ошибка обработки сообщения %s", msg.message_id)

    def log_status(status: StatusUpdate) -> None:
        log.info(
            "Статус сообщения %s: %s (получатель %s)",
            status.message_id[-16:] or "—",
            status.status or "?",
            mask_phone(status.recipient),
        )

    @app.route("/webhook", methods=["GET", "POST"])
    def webhook() -> Response:
        if request.method == "GET":
            mode = request.args.get("hub.mode") or ""
            token = request.args.get("hub.verify_token") or ""
            challenge = request.args.get("hub.challenge") or ""
            if mode == "subscribe" and hmac.compare_digest(token, config.verify_token or ""):
                return Response(challenge, status=200, mimetype="text/plain")
            log.warning("Проверка вебхука не пройдена (hub.mode=%r)", mode)
            return Response("forbidden", status=403, mimetype="text/plain")

        # POST: сначала проверяем подпись по сырым байтам тела запроса.
        raw = request.get_data(cache=False, as_text=False)
        signature = request.headers.get("X-Hub-Signature-256", "")
        if config.app_secret:
            if not verify_signature(config.app_secret, raw, signature):
                log.warning("Отклонён вебхук с неверной подписью")
                return Response("invalid signature", status=403, mimetype="text/plain")
        else:
            log.warning(
                "WHATSAPP_APP_SECRET не задан — подпись вебхука не проверяется. "
                "Так можно только при локальной отладке."
            )

        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return Response("invalid json", status=400, mimetype="text/plain")

        messages, statuses = parse_webhook(payload)
        for status in statuses:
            log_status(status)

        for msg in messages:
            if not config.is_allowed(msg.sender):
                log.info(
                    "Номер %s не в белом списке — сообщение пропущено",
                    mask_phone(msg.sender),
                )
                continue
            if not store.claim_message(msg.message_id):
                log.info("Повтор сообщения %s — пропущен", msg.message_id[-16:] or "без id")
                continue
            if executor is None:
                process_message(msg)
            else:
                executor.submit(process_message, msg)

        return Response("EVENT_RECEIVED", status=200, mimetype="text/plain")

    @app.route("/healthz", methods=["GET"])
    def healthz() -> Response:
        return jsonify({"status": "ok"})

    return app
