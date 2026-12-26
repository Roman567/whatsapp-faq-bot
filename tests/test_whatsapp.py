from __future__ import annotations

import hashlib
import hmac
import tempfile
import unittest
from pathlib import Path

import requests

from bot_whatsapp.config import Config
from bot_whatsapp.whatsapp import (
    WhatsAppClient,
    WhatsAppError,
    parse_webhook,
    split_message,
    verify_signature,
)
from tests.helpers import (
    FakeGet,
    FakePost,
    build_payload,
    contacts_for,
    make_config,
    sign,
    text_message,
)


class SignatureTests(unittest.TestCase):
    def test_valid_signature(self) -> None:
        body = b'{"hello":"world"}'
        signature = sign("secret", body)
        self.assertTrue(verify_signature("secret", body, signature))

    def test_invalid_cases(self) -> None:
        body = b'{"hello":"world"}'
        valid = sign("secret", body)
        self.assertFalse(verify_signature("other-secret", body, valid))
        self.assertFalse(verify_signature("secret", body + b" ", valid))
        self.assertFalse(verify_signature("secret", body, None))
        self.assertFalse(verify_signature("secret", body, ""))
        self.assertFalse(verify_signature("secret", body, valid.replace("sha256=", "")))
        self.assertFalse(verify_signature("secret", body, "sha256=deadbeef"))
        self.assertFalse(verify_signature("", body, valid))
        self.assertFalse(verify_signature("secret", body, "SHA256=" + valid[7:]))

    def test_independent_hmac(self) -> None:
        body = b"payload"
        expected = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
        self.assertTrue(verify_signature("secret", body, expected))


class ParseWebhookTests(unittest.TestCase):
    def test_text_message_with_contact(self) -> None:
        payload = build_payload(
            messages=[text_message(message_id="wamid.abc")],
            contacts=contacts_for(("79991234567", "Иван")),
        )
        messages, statuses = parse_webhook(payload)
        self.assertEqual(statuses, [])
        self.assertEqual(len(messages), 1)
        msg = messages[0]
        self.assertEqual(msg.message_id, "wamid.abc")
        self.assertEqual(msg.sender, "79991234567")
        self.assertEqual(msg.name, "Иван")
        self.assertEqual(msg.type, "text")
        self.assertEqual(msg.text, "Сколько стоит занятие?")
        self.assertEqual(msg.timestamp, "1766550000")
        self.assertEqual(msg.phone_number_id, "1234567890")
        self.assertTrue(msg.supported)

    def test_interactive_button_and_list_replies(self) -> None:
        button_msg = {
            "from": "79991234567",
            "id": "wamid.btn",
            "timestamp": "1",
            "type": "interactive",
            "interactive": {
                "type": "button_reply",
                "button_reply": {"id": "price", "title": "Узнать цену"},
            },
        }
        list_msg = {
            "from": "79991234567",
            "id": "wamid.list",
            "timestamp": "2",
            "type": "interactive",
            "interactive": {
                "type": "list_reply",
                "list_reply": {"id": "row1", "title": "Математика"},
            },
        }
        quick_reply = {
            "from": "79991234567",
            "id": "wamid.quick",
            "timestamp": "3",
            "type": "button",
            "button": {"text": "Да", "payload": "yes"},
        }
        messages, _ = parse_webhook(
            build_payload(messages=[button_msg, list_msg, quick_reply])
        )
        self.assertEqual([m.text for m in messages], ["Узнать цену", "Математика", "Да"])
        self.assertTrue(all(m.supported for m in messages))

    def test_non_text_message_is_unsupported(self) -> None:
        image_msg = {
            "from": "79991234567",
            "id": "wamid.img",
            "timestamp": "1",
            "type": "image",
            "image": {"id": "media-1", "mime_type": "image/jpeg"},
        }
        messages, _ = parse_webhook(build_payload(messages=[image_msg]))
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].type, "image")
        self.assertEqual(messages[0].text, "")
        self.assertFalse(messages[0].supported)

    def test_reaction_and_system_messages_are_ignored(self) -> None:
        reaction = {
            "from": "79991234567",
            "id": "wamid.react",
            "timestamp": "1",
            "type": "reaction",
            "reaction": {"message_id": "wamid.text.1", "emoji": "👍"},
        }
        system = {"from": "79991234567", "id": "wamid.sys", "timestamp": "2", "type": "system"}
        messages, _ = parse_webhook(build_payload(messages=[reaction, system]))
        self.assertEqual(messages, [])

    def test_statuses_are_parsed(self) -> None:
        statuses = [
            {
                "id": "wamid.out.1",
                "status": "delivered",
                "timestamp": "1766550001",
                "recipient_id": "79991234567",
            },
            {
                "id": "wamid.out.2",
                "status": "failed",
                "timestamp": "1766550002",
                "recipient_id": "79991234567",
            },
        ]
        messages, parsed = parse_webhook(build_payload(statuses=statuses))
        self.assertEqual(messages, [])
        self.assertEqual([s.status for s in parsed], ["delivered", "failed"])
        self.assertEqual(parsed[0].message_id, "wamid.out.1")
        self.assertEqual(parsed[0].recipient, "79991234567")
        self.assertEqual(parsed[1].phone_number_id, "1234567890")

    def test_multiple_entries_and_unknown_numbers(self) -> None:
        payload = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "metadata": {"phone_number_id": "111"},
                                "messages": [text_message(sender="79990000001", message_id="m1")],
                            }
                        }
                    ]
                },
                {
                    "changes": [
                        {
                            "value": {
                                "metadata": {"phone_number_id": "222"},
                                "messages": [text_message(sender="79990000002", message_id="m2")],
                            }
                        }
                    ]
                },
            ],
        }
        messages, _ = parse_webhook(payload)
        self.assertEqual([m.sender for m in messages], ["79990000001", "79990000002"])
        self.assertEqual(messages[0].name, "")
        self.assertEqual(messages[1].phone_number_id, "222")

    def test_garbage_payloads_return_empty(self) -> None:
        for bad in (None, [], "string", {}, {"object": "page", "entry": []}):
            messages, statuses = parse_webhook(bad)
            self.assertEqual(messages, [])
            self.assertEqual(statuses, [])
        # Ломаные элементы внутри не должны ронять разбор.
        payload = {"object": "whatsapp_business_account", "entry": ["x", {"changes": [None, {"value": "bad"}]}]}
        self.assertEqual(parse_webhook(payload), ([], []))


class SplitMessageTests(unittest.TestCase):
    def test_short_and_empty(self) -> None:
        self.assertEqual(split_message(""), [])
        self.assertEqual(split_message("   "), [])
        self.assertEqual(split_message("Привет"), ["Привет"])
        self.assertEqual(split_message("  Привет  "), ["Привет"])

    def test_prefers_paragraph_boundary(self) -> None:
        text = "A" * 60 + "\n\n" + "B" * 60
        chunks = split_message(text, limit=100)
        self.assertEqual(chunks, ["A" * 60, "B" * 60])

    def test_hard_cut_when_no_spaces(self) -> None:
        chunks = split_message("x" * 250, limit=100)
        self.assertEqual([len(chunk) for chunk in chunks], [100, 100, 50])
        self.assertEqual("".join(chunks), "x" * 250)

    def test_words_are_not_broken_when_possible(self) -> None:
        text = " ".join(["слово"] * 50)
        chunks = split_message(text, limit=40)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= 40 for chunk in chunks))
        self.assertTrue(all(not chunk.startswith(" ") and not chunk.endswith(" ") for chunk in chunks))
        self.assertEqual(" ".join(chunks).split(), text.split())


class WhatsAppClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config: Config = make_config(Path(self.tmp.name), graph_version="v27.0")

    def test_send_text_request_shape(self) -> None:
        post = FakePost()
        client = WhatsAppClient(self.config, http_post=post)
        result = client.send_text("+7 (999) 123-45-67", "Привет!")
        self.assertEqual(result, [{"messages": [{"id": "wamid.out"}]}])
        self.assertEqual(len(post.calls), 1)
        call = post.calls[0]
        self.assertEqual(call["url"], "https://graph.facebook.com/v27.0/1234567890/messages")
        self.assertEqual(call["headers"]["Authorization"], "Bearer test-token")
        self.assertEqual(call["headers"]["Content-Type"], "application/json")
        self.assertEqual(
            call["payload"],
            {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": "79991234567",
                "type": "text",
                "text": {"preview_url": False, "body": "Привет!"},
            },
        )

    def test_send_text_chunks_long_message(self) -> None:
        post = FakePost()
        client = WhatsAppClient(self.config, http_post=post)
        client.send_text("79991234567", "x" * 9000)
        self.assertEqual(len(post.calls), 3)
        self.assertEqual(sum(len(call["payload"]["text"]["body"]) for call in post.calls), 9000)
        self.assertTrue(all(len(call["payload"]["text"]["body"]) <= 4000 for call in post.calls))

    def test_send_text_empty_does_nothing(self) -> None:
        post = FakePost()
        client = WhatsAppClient(self.config, http_post=post)
        self.assertEqual(client.send_text("79991234567", "   "), [])
        self.assertEqual(post.calls, [])

    def test_send_text_requires_configuration(self) -> None:
        config = make_config(Path(self.tmp.name), whatsapp_token="")
        post = FakePost()
        client = WhatsAppClient(config, http_post=post)
        self.assertFalse(client.configured)
        with self.assertRaises(WhatsAppError):
            client.send_text("79991234567", "Привет")
        self.assertEqual(post.calls, [])

    def test_send_text_empty_recipient(self) -> None:
        client = WhatsAppClient(self.config, http_post=FakePost())
        with self.assertRaises(WhatsAppError):
            client.send_text("abc", "Привет")

    def test_transport_error_propagates(self) -> None:
        post = FakePost(error=WhatsAppError("WhatsApp API HTTP 401: Invalid OAuth access token (код 190)"))
        client = WhatsAppClient(self.config, http_post=post)
        with self.assertRaises(WhatsAppError) as ctx:
            client.send_text("79991234567", "Привет")
        self.assertIn("401", str(ctx.exception))

    def test_get_business_info(self) -> None:
        get = FakeGet()
        client = WhatsAppClient(self.config, http_get=get)
        info = client.get_business_info()
        self.assertEqual(info["verified_name"], "Demo Business")
        self.assertEqual(len(get.calls), 1)
        self.assertEqual(
            get.calls[0]["url"],
            "https://graph.facebook.com/v27.0/1234567890"
            "?fields=display_phone_number,verified_name,quality_rating",
        )
        self.assertEqual(get.calls[0]["headers"]["Authorization"], "Bearer test-token")

    def test_get_business_info_requires_configuration(self) -> None:
        config = make_config(Path(self.tmp.name), phone_number_id="")
        client = WhatsAppClient(config, http_get=FakeGet())
        with self.assertRaises(WhatsAppError):
            client.get_business_info()

    def test_parse_response_http_error(self) -> None:
        resp = requests.Response()
        resp.status_code = 400
        resp._content = b'{"error": {"message": "Invalid parameter", "code": 100}}'
        with self.assertRaises(WhatsAppError) as ctx:
            WhatsAppClient._parse_response(resp)
        message = str(ctx.exception)
        self.assertIn("HTTP 400", message)
        self.assertIn("Invalid parameter", message)
        self.assertIn("100", message)

    def test_parse_response_ok_and_non_json_error(self) -> None:
        ok = requests.Response()
        ok.status_code = 200
        ok._content = b'{"messages": [{"id": "wamid.1"}]}'
        self.assertEqual(WhatsAppClient._parse_response(ok), {"messages": [{"id": "wamid.1"}]})

        bad = requests.Response()
        bad.status_code = 502
        bad._content = b"<html>Bad gateway</html>"
        with self.assertRaises(WhatsAppError) as ctx:
            WhatsAppClient._parse_response(bad)
        self.assertIn("HTTP 502", str(ctx.exception))
        self.assertIn("Bad gateway", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
