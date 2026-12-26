"""Настройки бота из переменных окружения (.env)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .phones import normalize_phone

DEFAULT_VERIFY_TOKEN = "change-me-verify-token"
DEFAULT_GREETING = (
    "Здравствуйте! Я {bot_name}. Задайте вопрос — отвечу по базе знаний. "
    "Если понадобится живой специалист, напишите «оператор»."
)


def _env_int(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = (os.environ.get(name) or "").strip().replace(",", ".")
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def parse_numbers(raw: str) -> set[str]:
    """Список номеров через запятую/точку с запятой → множество цифр."""
    numbers: set[str] = set()
    for chunk in (raw or "").replace(";", ",").replace("\n", ",").split(","):
        normalized = normalize_phone(chunk)
        if normalized:
            numbers.add(normalized)
    return numbers


@dataclass
class Config:
    base_dir: Path
    data_dir: Path

    # ---------- WhatsApp Cloud API ----------
    whatsapp_token: str = ""
    phone_number_id: str = ""
    waba_id: str = ""
    app_secret: str = ""
    verify_token: str = DEFAULT_VERIFY_TOKEN
    graph_version: str = "v27.0"
    allowed_numbers: set[str] = field(default_factory=set)

    # ---------- Бот ----------
    bot_name: str = "Ассистент"
    greeting: str = ""
    operator_contact: str = ""
    knowledge_file: str = "knowledge/FAQ.md"
    max_history_messages: int = 12
    max_knowledge_chars: int = 12000

    # ---------- ИИ (OpenAI-совместимый API) ----------
    llm_api_key: str = ""
    llm_base_url: str = "https://routerai.ru/api/v1"
    llm_model: str = "deepseek/deepseek-v4.1-flash-1214"
    llm_timeout: int = 60
    llm_temperature: float = 0.2
    llm_max_tokens: int = 500

    # ---------- Вебхук ----------
    web_host: str = "127.0.0.1"
    web_port: int = 8090

    @classmethod
    def from_env(cls, base_dir: Path | None = None) -> "Config":
        base = Path(base_dir or Path(__file__).resolve().parent.parent)
        data_raw = (os.environ.get("DATA_DIR") or "data").strip()
        data_dir = Path(data_raw)
        if not data_dir.is_absolute():
            data_dir = base / data_dir
        return cls(
            base_dir=base,
            data_dir=data_dir,
            whatsapp_token=(
                os.environ.get("WHATSAPP_TOKEN")
                or os.environ.get("WHATSAPP_ACCESS_TOKEN")
                or ""
            ).strip(),
            phone_number_id=(os.environ.get("WHATSAPP_PHONE_NUMBER_ID") or "").strip(),
            waba_id=(os.environ.get("WHATSAPP_WABA_ID") or "").strip(),
            app_secret=(os.environ.get("WHATSAPP_APP_SECRET") or "").strip(),
            verify_token=(os.environ.get("WHATSAPP_VERIFY_TOKEN") or DEFAULT_VERIFY_TOKEN).strip(),
            graph_version=(os.environ.get("WHATSAPP_GRAPH_VERSION") or "v27.0").strip(),
            allowed_numbers=parse_numbers(os.environ.get("ALLOWED_NUMBERS") or ""),
            bot_name=(os.environ.get("BOT_NAME") or "Ассистент").strip(),
            greeting=(os.environ.get("BOT_GREETING") or "").strip(),
            operator_contact=(os.environ.get("OPERATOR_CONTACT") or "").strip(),
            knowledge_file=(os.environ.get("KNOWLEDGE_FILE") or "knowledge/FAQ.md").strip(),
            max_history_messages=max(2, _env_int("MAX_HISTORY_MESSAGES", 12)),
            max_knowledge_chars=max(1000, _env_int("MAX_KNOWLEDGE_CHARS", 12000)),
            llm_api_key=(
                os.environ.get("LLM_API_KEY")
                or os.environ.get("ROUTERAI_API_KEY")
                or ""
            ).strip(),
            llm_base_url=(os.environ.get("LLM_BASE_URL") or "https://routerai.ru/api/v1")
            .strip()
            .rstrip("/"),
            llm_model=(os.environ.get("LLM_MODEL") or "deepseek/deepseek-v4.1-flash-1214").strip(),
            llm_timeout=max(5, _env_int("LLM_TIMEOUT", 60)),
            llm_temperature=_env_float("LLM_TEMPERATURE", 0.2),
            llm_max_tokens=max(50, _env_int("LLM_MAX_TOKENS", 500)),
            web_host=(os.environ.get("WEB_HOST") or "127.0.0.1").strip(),
            web_port=_env_int("WEB_PORT", 8090),
        )

    # ---------- Вычисляемые свойства ----------
    @property
    def ai_enabled(self) -> bool:
        return bool(self.llm_api_key and self.llm_base_url and self.llm_model)

    @property
    def whatsapp_configured(self) -> bool:
        """Хватает ли настроек, чтобы отправлять сообщения через Cloud API."""
        return bool(self.whatsapp_token and self.phone_number_id)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "whatsapp.sqlite3"

    @property
    def knowledge_path(self) -> Path:
        path = Path(self.knowledge_file)
        if not path.is_absolute():
            path = self.base_dir / path
        return path

    @property
    def greeting_text(self) -> str:
        if self.greeting:
            return self.greeting
        return DEFAULT_GREETING.format(bot_name=self.bot_name)

    def is_allowed(self, phone: str) -> bool:
        if not self.allowed_numbers:
            return True
        return normalize_phone(phone) in self.allowed_numbers

    def masked(self, value: str) -> str:
        if not value:
            return ""
        if len(value) <= 8:
            return "•" * len(value)
        return f"{value[:4]}…{value[-4:]}"
