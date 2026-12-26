from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from bot_whatsapp.bot import FaqBot
from bot_whatsapp.config import Config
from bot_whatsapp.store import Store
from tests.helpers import DEMO_KNOWLEDGE, FakeAI, make_config

PHONE = "79991234567"


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "test.sqlite3")

    def test_claim_message_deduplicates(self) -> None:
        self.assertTrue(self.store.claim_message("wamid.1"))
        self.assertFalse(self.store.claim_message("wamid.1"))
        self.assertTrue(self.store.claim_message("wamid.2"))
        # Пустой id не дедуплицируем.
        self.assertTrue(self.store.claim_message(""))
        self.assertTrue(self.store.claim_message(""))

    def test_history_limit_order_and_clear(self) -> None:
        self.store.add_message(PHONE, "user", "раз", name="Иван")
        self.store.add_message(PHONE, "assistant", "два")
        self.store.add_message(PHONE, "user", "три")
        history = self.store.history(PHONE, limit=2)
        self.assertEqual(
            history,
            [
                {"role": "assistant", "content": "два"},
                {"role": "user", "content": "три"},
            ],
        )
        self.assertEqual(len(self.store.history(PHONE, limit=10)), 3)
        self.assertEqual(self.store.history(PHONE, limit=0), [])
        self.assertTrue(self.store.has_history(PHONE))
        self.assertFalse(self.store.has_history("70000000000"))

        self.store.clear_history(PHONE)
        self.assertEqual(self.store.history(PHONE), [])
        self.assertFalse(self.store.has_history(PHONE))

    def test_handoff_flag_survives_new_messages_and_resets_on_clear(self) -> None:
        self.store.set_handoff(PHONE, True)
        self.assertTrue(self.store.is_handoff(PHONE))
        self.store.add_message(PHONE, "user", "вопрос для оператора", name="Иван")
        self.assertTrue(self.store.is_handoff(PHONE))
        self.assertEqual(self.store.stats()["handoffs"], 1)
        self.store.clear_history(PHONE)
        self.assertFalse(self.store.is_handoff(PHONE))
        self.store.set_handoff(PHONE, False)
        self.assertFalse(self.store.is_handoff(PHONE))

    def test_stats_and_reset_all(self) -> None:
        self.store.claim_message("wamid.1")
        self.store.add_message(PHONE, "user", "привет", name="Иван")
        self.store.set_handoff(PHONE, True)
        stats = self.store.stats()
        self.assertEqual(stats, {"messages": 1, "conversations": 1, "handoffs": 1, "processed": 1})
        self.store.reset_all()
        self.assertEqual(
            self.store.stats(), {"messages": 0, "conversations": 0, "handoffs": 0, "processed": 0}
        )


class FaqBotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config: Config = make_config(Path(self.tmp.name))
        self.store = Store(self.config.db_path)

    def _bot(self, ai=None, **config_overrides) -> FaqBot:
        config = self.config
        if config_overrides:
            config = make_config(Path(self.tmp.name), **config_overrides)
        return FaqBot(config, self.store, ai=ai, knowledge=DEMO_KNOWLEDGE)

    def test_ai_answer_history_and_greeting(self) -> None:
        fake = FakeAI("Групповое занятие стоит 1 500 рублей.")
        bot = self._bot(ai=fake)

        first = bot.handle(PHONE, "Сколько стоит занятие?", name="Иван")
        self.assertIsNotNone(first)
        assert first is not None
        self.assertTrue(first.startswith("Здравствуйте! Я Ассистент «Маяк»."))
        self.assertIn("Групповое занятие стоит 1 500 рублей.", first)

        self.assertEqual(len(fake.calls), 1)
        call = fake.calls[0]
        self.assertIn("ТОЛЬКО факты", call["system_prompt"])
        self.assertIn("Стоимость занятий", call["system_prompt"])
        self.assertIn("@mayak_admin", call["system_prompt"])
        self.assertEqual(
            call["messages"],
            [{"role": "user", "content": "Сколько стоит занятие?"}],
        )

        second = bot.handle(PHONE, "А онлайн сколько?", name="Иван")
        self.assertEqual(second, "Групповое занятие стоит 1 500 рублей.")
        self.assertFalse((second or "").startswith("Здравствуйте!"))
        self.assertEqual(len(fake.calls), 2)
        history = fake.calls[1]["messages"]
        self.assertEqual(
            [item["role"] for item in history], ["user", "assistant", "user"]
        )
        self.assertEqual(history[-1]["content"], "А онлайн сколько?")

        stored = self.store.history(PHONE, limit=10)
        self.assertEqual([item["role"] for item in stored], ["user", "assistant", "user", "assistant"])
        self.assertEqual(stored[-1]["content"], "Групповое занятие стоит 1 500 рублей.")

    def test_ai_history_respects_max_history_messages(self) -> None:
        fake = FakeAI("Ответ.")
        bot = self._bot(ai=fake, max_history_messages=4)
        for index in range(4):
            bot.handle(PHONE, f"Вопрос {index}")
        self.assertEqual(len(fake.calls[-1]["messages"]), 4)
        self.assertEqual(fake.calls[-1]["messages"][-1]["content"], "Вопрос 3")

    def test_ai_failure_falls_back_to_knowledge(self) -> None:
        fake = FakeAI(error=RuntimeError("boom"))
        bot = self._bot(ai=fake)

        reply = bot.handle(PHONE, "Сколько стоит занятие?")
        self.assertIsNotNone(reply)
        assert reply is not None
        self.assertIn("1 500", reply)
        self.assertNotIn("Не получилось", reply)

        unknown = bot.handle(PHONE, "Как сварить борщ?")
        self.assertIsNotNone(unknown)
        assert unknown is not None
        self.assertIn("Не получилось получить ответ", unknown)
        self.assertIn("оператор", unknown)
        self.assertIn("@mayak_admin", unknown)

    def test_offline_mode_uses_fallback_then_unknown(self) -> None:
        bot = self._bot(ai=None)

        reply = bot.handle(PHONE, "Когда вы работаете?")
        self.assertIsNotNone(reply)
        assert reply is not None
        self.assertIn("10:00", reply)
        self.assertTrue(reply.startswith("Здравствуйте!"))

        unknown = bot.handle(PHONE, "Как сварить борщ?")
        self.assertIsNotNone(unknown)
        assert unknown is not None
        self.assertFalse(unknown.startswith("Здравствуйте!"))
        self.assertIn("В базе знаний пока нет ответа", unknown)
        self.assertIn("оператор", unknown)
        self.assertIn("@mayak_admin", unknown)

    def test_offline_mode_unavailable_ai_object(self) -> None:
        fake = FakeAI(available=False)
        bot = self._bot(ai=fake)
        reply = bot.handle(PHONE, "Сколько стоит занятие?")
        self.assertIn("1 500", reply or "")
        self.assertEqual(fake.calls, [])

    def test_handoff_pauses_ai_and_resume_restores_it(self) -> None:
        fake = FakeAI("Ответ ИИ.")
        bot = self._bot(ai=fake)

        handoff = bot.handle(PHONE, "Оператор!", name="Иван")
        self.assertIsNotNone(handoff)
        assert handoff is not None
        self.assertIn("Диалог передан живому специалисту", handoff)
        self.assertIn("@mayak_admin", handoff)
        self.assertIn("«бот»", handoff)
        self.assertTrue(self.store.is_handoff(PHONE))
        self.assertEqual(fake.calls, [])

        during = bot.handle(PHONE, "Помогите с оплатой", name="Иван")
        self.assertIsNone(during)
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.store.history(PHONE)[-1]["content"], "Помогите с оплатой")

        resumed = bot.handle(PHONE, "бот")
        self.assertIsNotNone(resumed)
        self.assertIn("снова на связи", resumed or "")
        self.assertFalse(self.store.is_handoff(PHONE))

        after = bot.handle(PHONE, "Сколько стоит занятие?")
        self.assertEqual(after, "Ответ ИИ.")
        self.assertEqual(len(fake.calls), 1)

    def test_start_resets_history_and_handoff(self) -> None:
        fake = FakeAI("Ответ ИИ.")
        bot = self._bot(ai=fake)
        bot.handle(PHONE, "оператор")
        self.assertTrue(self.store.is_handoff(PHONE))

        reply = bot.handle(PHONE, "/start")
        self.assertIsNotNone(reply)
        assert reply is not None
        self.assertTrue(reply.startswith("Здравствуйте!"))
        self.assertFalse(self.store.is_handoff(PHONE))
        stored = self.store.history(PHONE)
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["role"], "assistant")

        following = bot.handle(PHONE, "Когда вы работаете?")
        self.assertFalse((following or "").startswith("Здравствуйте!"))

    def test_unsupported_media_gets_polite_reply(self) -> None:
        fake = FakeAI("Ответ ИИ.")
        bot = self._bot(ai=fake)

        reply = bot.handle_unsupported(PHONE, "Иван", "image")
        self.assertIsNotNone(reply)
        assert reply is not None
        self.assertIn("только на текстовые сообщения", reply)
        self.assertIn("оператор", reply)
        self.assertIn("@mayak_admin", reply)
        self.assertTrue(reply.startswith("Здравствуйте!"))
        self.assertEqual(fake.calls, [])
        stored = self.store.history(PHONE)
        self.assertEqual(stored[0]["content"], "[изображение]")

        # В режиме оператора на медиа тоже молчим.
        self.store.set_handoff(PHONE, True)
        self.assertIsNone(bot.handle_unsupported(PHONE, "Иван", "voice"))
        self.assertEqual(self.store.history(PHONE)[-1]["content"], "[голосовое сообщение]")

    def test_question_is_truncated_before_ai(self) -> None:
        fake = FakeAI("Ответ.")
        bot = self._bot(ai=fake)
        bot.handle(PHONE, "а" * 3000)
        self.assertEqual(len(fake.calls[0]["messages"][-1]["content"]), 2000)

    def test_empty_message_is_ignored(self) -> None:
        fake = FakeAI("Ответ.")
        bot = self._bot(ai=fake)
        self.assertIsNone(bot.handle(PHONE, "   "))
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.store.history(PHONE), [])

    def test_without_operator_contact_messages_have_no_contact_line(self) -> None:
        fake = FakeAI("Ответ.")
        bot = self._bot(ai=fake, operator_contact="")
        unknown = bot.handle(PHONE, "Как сварить борщ?") or ""
        self.assertNotIn("Контакт специалиста", unknown)
        handoff = bot.handle(PHONE, "человек") or ""
        self.assertNotIn("Специалист на связи", handoff)
        self.assertIn("напишите «бот»", handoff)

    def test_greeting_from_config(self) -> None:
        fake = FakeAI("Ответ.")
        bot = self._bot(ai=fake, greeting="Привет от центра!")
        reply = bot.handle(PHONE, "Сколько стоит занятие?") or ""
        self.assertTrue(reply.startswith("Привет от центра!"))
        self.assertIn("Ответ.", reply)


if __name__ == "__main__":
    unittest.main()
