from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from bot_whatsapp.store import Store
from bot_whatsapp.webhook import create_app
from bot_whatsapp.whatsapp import WhatsAppClient
from tests.helpers import (
    FakeAI,
    FakePost,
    build_payload,
    contacts_for,
    make_config,
    sign,
    text_message,
)

SENDER = "79991234567"
SECRET = "test-secret"


class WebhookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = make_config(Path(self.tmp.name))
        self.store = Store(self.config.db_path)
        self.ai = FakeAI("Групповое занятие стоит 1 500 рублей.")
        self.post = FakePost()
        self.client = WhatsAppClient(self.config, http_post=self.post)
        self.app = create_app(
            self.config,
            store=self.store,
            ai=self.ai,
            client=self.client,
            process_inline=True,
        )
        self.http = self.app.test_client()

    # ---------- Вспомогательное ----------
    def _post_signed(self, payload: dict, secret: str = SECRET, signature: str | None = None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if signature is not None:
            headers["X-Hub-Signature-256"] = signature
        elif secret is not None:
            headers["X-Hub-Signature-256"] = sign(secret, body)
        return self.http.post("/webhook", data=body, headers=headers)

    def _text_payload(self, text: str = "Сколько стоит занятие?", message_id: str = "wamid.text.1", sender: str = SENDER) -> dict:
        return build_payload(
            messages=[text_message(sender=sender, text=text, message_id=message_id)],
            contacts=contacts_for((sender, "Иван")),
        )

    # ---------- GET: проверка вебхука ----------
    def test_get_verification_success(self) -> None:
        resp = self.http.get(
            "/webhook?hub.mode=subscribe&hub.verify_token=verify-me&hub.challenge=abc123"
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_data(as_text=True), "abc123")

    def test_get_verification_wrong_token_or_mode(self) -> None:
        bad_token = self.http.get(
            "/webhook?hub.mode=subscribe&hub.verify_token=wrong&hub.challenge=abc123"
        )
        self.assertEqual(bad_token.status_code, 403)
        bad_mode = self.http.get(
            "/webhook?hub.mode=unsubscribe&hub.verify_token=verify-me&hub.challenge=abc123"
        )
        self.assertEqual(bad_mode.status_code, 403)
        missing = self.http.get("/webhook")
        self.assertEqual(missing.status_code, 403)

    # ---------- POST: основной сценарий ----------
    def test_valid_message_is_answered_and_stored(self) -> None:
        resp = self._post_signed(self._text_payload())
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_data(as_text=True), "EVENT_RECEIVED")
        self.assertTrue(resp.content_type.startswith("text/plain"))

        self.assertEqual(len(self.ai.calls), 1)
        self.assertEqual(
            self.ai.calls[0]["messages"], [{"role": "user", "content": "Сколько стоит занятие?"}]
        )
        self.assertEqual(len(self.post.calls), 1)
        call = self.post.calls[0]
        self.assertEqual(call["payload"]["to"], SENDER)
        body = call["payload"]["text"]["body"]
        self.assertIn("Здравствуйте!", body)
        self.assertIn("Групповое занятие стоит 1 500 рублей.", body)

        history = self.store.history(SENDER)
        self.assertEqual([m["role"] for m in history], ["user", "assistant"])

    def test_invalid_signature_rejected(self) -> None:
        resp = self._post_signed(self._text_payload(), signature="sha256=" + "0" * 64)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.get_data(as_text=True), "invalid signature")
        self.assertEqual(self.post.calls, [])
        self.assertEqual(self.ai.calls, [])
        self.assertEqual(self.store.history(SENDER), [])

    def test_missing_signature_rejected_when_secret_set(self) -> None:
        resp = self._post_signed(self._text_payload(), secret=None)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(self.ai.calls, [])

    def test_invalid_json_with_valid_signature_returns_400(self) -> None:
        body = b"{not json"
        resp = self.http.post(
            "/webhook",
            data=body,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": sign(SECRET, body)},
        )
        self.assertEqual(resp.status_code, 400)

    def test_unsigned_webhook_allowed_only_without_app_secret(self) -> None:
        config = make_config(Path(self.tmp.name), app_secret="")
        store = Store(config.db_path)
        ai = FakeAI("Ответ без подписи.")
        post = FakePost()
        app = create_app(
            config, store=store, ai=ai, client=WhatsAppClient(config, http_post=post), process_inline=True
        )
        http = app.test_client()
        body = json.dumps(self._text_payload(), ensure_ascii=False).encode("utf-8")
        resp = http.post("/webhook", data=body, headers={"Content-Type": "application/json"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(ai.calls), 1)
        self.assertEqual(len(post.calls), 1)

    def test_duplicate_message_id_is_processed_once(self) -> None:
        payload = self._text_payload(message_id="wamid.dup")
        self.assertEqual(self._post_signed(payload).status_code, 200)
        self.assertEqual(self._post_signed(payload).status_code, 200)
        self.assertEqual(len(self.ai.calls), 1)
        self.assertEqual(len(self.post.calls), 1)

    def test_two_messages_in_one_payload_are_both_processed(self) -> None:
        payload = build_payload(
            messages=[
                text_message(text="Сколько стоит занятие?", message_id="wamid.two.1"),
                text_message(text="Когда вы работаете?", message_id="wamid.two.2"),
            ],
            contacts=contacts_for((SENDER, "Иван")),
        )
        self.assertEqual(self._post_signed(payload).status_code, 200)
        self.assertEqual(len(self.ai.calls), 2)
        self.assertEqual(len(self.post.calls), 2)

    def test_non_text_message_gets_polite_reply(self) -> None:
        image_msg = {
            "from": SENDER,
            "id": "wamid.image.1",
            "timestamp": "1766550000",
            "type": "image",
            "image": {"id": "media-1", "mime_type": "image/jpeg"},
        }
        payload = build_payload(messages=[image_msg], contacts=contacts_for((SENDER, "Иван")))
        self.assertEqual(self._post_signed(payload).status_code, 200)
        self.assertEqual(self.ai.calls, [])
        self.assertEqual(len(self.post.calls), 1)
        body = self.post.calls[0]["payload"]["text"]["body"]
        self.assertIn("только на текстовые сообщения", body)
        self.assertIn("оператор", body)

    def test_interactive_button_reply_is_treated_as_text(self) -> None:
        button_msg = {
            "from": SENDER,
            "id": "wamid.btn.1",
            "timestamp": "1766550000",
            "type": "interactive",
            "interactive": {
                "type": "button_reply",
                "button_reply": {"id": "price", "title": "Сколько стоит занятие?"},
            },
        }
        payload = build_payload(messages=[button_msg])
        self.assertEqual(self._post_signed(payload).status_code, 200)
        self.assertEqual(len(self.ai.calls), 1)
        self.assertEqual(
            self.ai.calls[0]["messages"][-1]["content"], "Сколько стоит занятие?"
        )

    def test_handoff_and_resume_over_webhook(self) -> None:
        first = self._post_signed(self._text_payload(text="оператор", message_id="wamid.h.1"))
        self.assertEqual(first.status_code, 200)
        self.assertEqual(len(self.post.calls), 1)
        self.assertIn("живому специалисту", self.post.calls[0]["payload"]["text"]["body"])
        self.assertTrue(self.store.is_handoff(SENDER))

        # В режиме оператора сообщение сохраняется, но ответ не отправляется.
        second = self._post_signed(self._text_payload(text="Помогите с оплатой", message_id="wamid.h.2"))
        self.assertEqual(second.status_code, 200)
        self.assertEqual(len(self.post.calls), 1)
        self.assertEqual(self.ai.calls, [])
        self.assertEqual(self.store.history(SENDER)[-1]["content"], "Помогите с оплатой")

        third = self._post_signed(self._text_payload(text="бот", message_id="wamid.h.3"))
        self.assertEqual(third.status_code, 200)
        self.assertEqual(len(self.post.calls), 2)
        self.assertIn("снова на связи", self.post.calls[1]["payload"]["text"]["body"])
        self.assertFalse(self.store.is_handoff(SENDER))

    def test_status_only_payload_returns_200_without_actions(self) -> None:
        payload = build_payload(
            statuses=[{"id": "wamid.out", "status": "read", "timestamp": "1", "recipient_id": SENDER}]
        )
        resp = self._post_signed(payload)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.ai.calls, [])
        self.assertEqual(self.post.calls, [])

    def test_allowed_numbers_whitelist(self) -> None:
        config = make_config(
            Path(self.tmp.name), allowed_numbers={"79990000000"}, data_dir=Path(self.tmp.name) / "wl"
        )
        store = Store(config.db_path)
        ai = FakeAI("Ответ.")
        post = FakePost()
        app = create_app(
            config, store=store, ai=ai, client=WhatsAppClient(config, http_post=post), process_inline=True
        )
        http = app.test_client()

        def post_payload(sender: str, message_id: str):
            payload = build_payload(
                messages=[text_message(sender=sender, message_id=message_id)],
                contacts=contacts_for((sender, "Иван")),
            )
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            return http.post(
                "/webhook",
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "X-Hub-Signature-256": sign(SECRET, body),
                },
            )

        self.assertEqual(post_payload(SENDER, "wamid.wl.1").status_code, 200)
        self.assertEqual(ai.calls, [])
        self.assertEqual(post.calls, [])

        self.assertEqual(post_payload("79990000000", "wamid.wl.2").status_code, 200)
        self.assertEqual(len(ai.calls), 1)
        self.assertEqual(len(post.calls), 1)
        self.assertEqual(post.calls[0]["payload"]["to"], "79990000000")

    def test_whatsapp_not_configured_still_builds_reply_in_store(self) -> None:
        config = make_config(Path(self.tmp.name), whatsapp_token="", data_dir=Path(self.tmp.name) / "nc")
        store = Store(config.db_path)
        ai = FakeAI("Ответ в лог.")
        post = FakePost()
        app = create_app(
            config, store=store, ai=ai, client=WhatsAppClient(config, http_post=post), process_inline=True
        )
        http = app.test_client()
        body = json.dumps(self._text_payload(), ensure_ascii=False).encode("utf-8")
        resp = http.post(
            "/webhook",
            data=body,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": sign(SECRET, body)},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(ai.calls), 1)
        self.assertEqual(post.calls, [])
        self.assertEqual([m["role"] for m in store.history(SENDER)], ["user", "assistant"])

    def test_healthz(self) -> None:
        resp = self.http.get("/healthz")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json(), {"status": "ok"})

    def test_background_processing_returns_fast_and_sends_later(self) -> None:
        config = make_config(Path(self.tmp.name), data_dir=Path(self.tmp.name) / "bg")
        store = Store(config.db_path)
        ai = FakeAI("Фоновый ответ.")
        post = FakePost()
        app = create_app(
            config, store=store, ai=ai, client=WhatsAppClient(config, http_post=post), process_inline=False
        )
        http = app.test_client()
        body = json.dumps(self._text_payload(), ensure_ascii=False).encode("utf-8")
        resp = http.post(
            "/webhook",
            data=body,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": sign(SECRET, body)},
        )
        self.assertEqual(resp.status_code, 200)
        deadline = time.time() + 3
        while not post.calls and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(post.calls), 1)
        self.assertEqual(post.calls[0]["payload"]["to"], SENDER)
        body = post.calls[0]["payload"]["text"]["body"]
        self.assertIn("Фоновый ответ.", body)
        self.assertTrue(body.startswith("Здравствуйте!"))


if __name__ == "__main__":
    unittest.main()
