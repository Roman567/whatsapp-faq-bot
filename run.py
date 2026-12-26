#!/usr/bin/env python3
"""Запуск AI FAQ-бота для WhatsApp Cloud API.

Команды:
  python run.py web [--host HOST] [--port PORT]        — сервер вебхука для Meta
  python run.py simulate [ТЕКСТ] [--phone НОМЕР]       — проверка диалога без WhatsApp
  python run.py check                                  — проверить настройки и доступы
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

try:
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env")
except ImportError:  # python-dotenv не обязателен, если переменные заданы в окружении
    pass

from bot_whatsapp.ai import AIClient  # noqa: E402
from bot_whatsapp.bot import FaqBot  # noqa: E402
from bot_whatsapp.config import DEFAULT_VERIFY_TOKEN, Config  # noqa: E402
from bot_whatsapp.knowledge import load_knowledge, split_faq_entries  # noqa: E402
from bot_whatsapp.phones import normalize_phone  # noqa: E402
from bot_whatsapp.store import Store  # noqa: E402
from bot_whatsapp.webhook import create_app  # noqa: E402
from bot_whatsapp.whatsapp import WhatsAppClient, WhatsAppError  # noqa: E402


def setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def cmd_web(args, config: Config) -> int:
    config.web_host = args.host or config.web_host
    config.web_port = args.port or config.web_port

    knowledge = load_knowledge(config.knowledge_path)
    if not knowledge:
        print(
            f"ВНИМАНИЕ: база знаний не найдена или пуста: {config.knowledge_path}\n"
            "Бот будет отвечать «не знаю» и предлагать оператора."
        )

    app = create_app(config)
    shown_host = "127.0.0.1" if config.web_host in ("0.0.0.0", "::") else config.web_host
    url = f"http://{shown_host}:{config.web_port}/webhook"
    print()
    print(f"  AI FAQ-бот WhatsApp: {url}")
    print(f"  База знаний: {config.knowledge_path}")
    print(f"  Ответы: {'ИИ · ' + config.llm_model if config.ai_enabled else 'офлайн-поиск по базе (LLM_API_KEY не задан)'}")
    if config.whatsapp_configured:
        print(
            "  WhatsApp: настроен · "
            f"phone_number_id={config.phone_number_id} · "
            f"подпись вебхука {'проверяется' if config.app_secret else 'НЕ проверяется (задайте WHATSAPP_APP_SECRET!)'}"
        )
    else:
        print(
            "  WhatsApp: не настроен — входящие можно слать curl-запросом на /webhook, "
            "но ответы в WhatsApp не отправляются.\n"
            "  Для реального подключения заполните WHATSAPP_TOKEN, WHATSAPP_PHONE_NUMBER_ID, "
            "WHATSAPP_APP_SECRET в .env."
        )
    print("  Для локальной проверки логики без сервера: python run.py simulate \"ваш вопрос\"")
    print("  Остановить сервер — Ctrl+C.")
    print()
    app.run(
        host=config.web_host,
        port=config.web_port,
        debug=False,
        threaded=True,
        use_reloader=False,
    )
    return 0


def cmd_simulate(args, config: Config) -> int:
    store = Store(config.db_path)
    ai = AIClient(config)
    bot = FaqBot(config, store, ai=ai)
    phone = normalize_phone(args.phone) or "demo"

    if args.reset:
        store.clear_history(phone)
        print("История диалога очищена.")

    knowledge = load_knowledge(config.knowledge_path)
    print(f"  База знаний: {config.knowledge_path}")
    print(f"  Разделов: {len(split_faq_entries(knowledge))}")
    print(
        "  Ответы: "
        + (
            f"ИИ · {config.llm_model} ({config.llm_base_url})"
            if config.ai_enabled
            else "офлайн-поиск по базе (LLM_API_KEY не задан)"
        )
    )
    print(f"  Диалог: {phone}")
    print()

    if args.text:
        question = " ".join(args.text).strip()
        reply = bot.handle(phone, question, name="Локальный пользователь")
        print(f"Вы: {question}")
        print(f"Бот: {reply if reply else '(режим оператора — автоответ не отправляется)'}")
        return 0

    if not sys.stdin.isatty():
        print('Укажите вопрос аргументом: python run.py simulate "Сколько стоит занятие?"')
        return 2

    print("Пишите реплики и нажимайте Enter. Выход — «выход».\n")
    try:
        while True:
            try:
                line = input("Вы: ").strip()
            except EOFError:
                print()
                break
            if not line:
                continue
            if line.lower() in ("выход", "quit", "exit"):
                break
            reply = bot.handle(phone, line, name="Локальный пользователь")
            print(f"Бот: {reply if reply else '(режим оператора — автоответ не отправляется)'}\n")
    except KeyboardInterrupt:
        print("\nДиалог остановлен.")
    return 0


def cmd_check(args, config: Config) -> int:
    print("Проверка настроек AI FAQ-бота WhatsApp\n")
    ok = True

    print(f"Бот: {config.bot_name}")
    knowledge = load_knowledge(config.knowledge_path)
    entries = split_faq_entries(knowledge)
    print(f"База знаний: {config.knowledge_path}")
    if knowledge:
        print(f"  разделов: {len(entries)}, символов: {len(knowledge)}")
    else:
        ok = False
        print("  ОШИБКА: файл не найден или пуст — заполните базу знаний.")

    if config.ai_enabled:
        print(f"Обработчик вопросов: ИИ · {config.llm_model} · {config.llm_base_url}")
        print(f"  ключ ИИ: {config.masked(config.llm_api_key)}")
    else:
        print("Обработчик вопросов: офлайн-поиск по базе (LLM_API_KEY не задан)")

    store = Store(config.db_path)
    stats = store.stats()
    print(
        f"Диалоги: {config.db_path}\n"
        f"  сообщений: {stats['messages']}, собеседников: {stats['conversations']}, "
        f"в режиме оператора: {stats['handoffs']}"
    )

    print("\nWhatsApp Cloud API:")
    if config.whatsapp_configured:
        print(f"  phone_number_id: {config.phone_number_id}")
        print(f"  токен: {config.masked(config.whatsapp_token)}")
        if config.waba_id:
            print(f"  WABA ID: {config.waba_id}")
        if config.app_secret:
            print("  app secret: задан (подпись вебхука проверяется)")
        else:
            print("  app secret: НЕ ЗАДАН — вебхук не сможет проверять подпись!")
        if config.verify_token == DEFAULT_VERIFY_TOKEN:
            print("  verify token: стоит значение по умолчанию — замените на своё")
        else:
            print("  verify token: задан")
        try:
            info = WhatsAppClient(config).get_business_info()
            name = info.get("verified_name", "?")
            number = info.get("display_phone_number", "?")
            print(f"  Связь с API: ОК · {name} · {number}")
        except WhatsAppError as exc:
            ok = False
            print(f"  Связь с API: ОШИБКА · {exc}")
    else:
        print("  не настроен — реальные сообщения не отправляются.")
        print(
            "  Для подключения заполните в .env WHATSAPP_TOKEN, WHATSAPP_PHONE_NUMBER_ID "
            "и WHATSAPP_APP_SECRET."
        )
        print('  Локальная проверка уже работает: python run.py simulate "Сколько стоит занятие?"')

    if config.allowed_numbers:
        print(f"\nБелый список номеров: {len(config.allowed_numbers)} номер(ов)")
    else:
        print("\nБелый список номеров: пуст (отвечает всем)")

    print()
    if ok:
        if config.whatsapp_configured and config.app_secret:
            print("Итог: всё готово к запуску вебхука (python run.py web).")
        else:
            print(
                "Итог: локальный режим готов (python run.py simulate). "
                "Для WhatsApp осталось заполнить доступы Meta."
            )
    else:
        print("Итог: есть ошибки — смотрите выше.")
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AI FAQ-бот для WhatsApp Cloud API")
    parser.add_argument("-v", "--verbose", action="store_true", help="подробные логи")
    sub = parser.add_subparsers(dest="command", required=True)

    web = sub.add_parser("web", help="запустить сервер вебхука")
    web.add_argument("--host", help="адрес (по умолчанию WEB_HOST)")
    web.add_argument("--port", type=int, help="порт (по умолчанию WEB_PORT)")
    web.set_defaults(func=cmd_web)

    sim = sub.add_parser("simulate", help="проверить диалог без WhatsApp")
    sim.add_argument("text", nargs="*", help="вопрос одной строкой; без него — интерактивный чат")
    sim.add_argument("--phone", default="demo", help="условный номер собеседника (по умолчанию demo)")
    sim.add_argument("--reset", action="store_true", help="очистить историю этого собеседника")
    sim.set_defaults(func=cmd_simulate)

    check = sub.add_parser("check", help="проверить настройки и доступы")
    check.set_defaults(func=cmd_check)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging(args.verbose)
    config = Config.from_env(BASE_DIR)
    return int(args.func(args, config) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
