"""WSGI-точка входа для gunicorn/хостинга: gunicorn wsgi:app."""
from __future__ import annotations

from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

from bot_whatsapp.config import Config  # noqa: E402
from bot_whatsapp.webhook import create_app  # noqa: E402

app = create_app(Config.from_env())
