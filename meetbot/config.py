"""Настройки VoiceMind Meet. Всё задаётся переменными окружения с префиксом VM_."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env(name: str, default: str) -> str:
    return os.environ.get(f"VM_{name}", default)


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", str(ROOT / "data"))))
    models_dir: Path = field(default_factory=lambda: Path(_env("MODELS_DIR", str(ROOT / "models"))))

    host: str = _env("HOST", "127.0.0.1")
    port: int = int(_env("PORT", "8700"))

    whisper_url: str = _env("WHISPER_URL", "http://127.0.0.1:8178")
    llm_url: str = _env("LLM_URL", "http://127.0.0.1:8179")

    # Как бот называется в созвоне. Имя само сообщает участникам, что идёт протокол.
    bot_name: str = _env("BOT_NAME", "VoiceMind · протокол")
    # Сообщение в чат созвона при входе бота. Пустая строка — не писать.
    join_message: str = _env(
        "JOIN_MESSAGE",
        "Здравствуйте! Я VoiceMind: расшифровываю встречу и готовлю протокол. "
        "Запись обрабатывается локально, на сервере компании.",
    )
    headless: bool = _env("HEADLESS", "1") != "0"
    # Пароль на веб-интерфейс (логин любой). Пусто — без пароля, только для локальной машины.
    password: str = _env("PASSWORD", "")

    # Явно перечисляйте доверенные серверы, в том числе внутренний Jitsi компании.
    allowed_hosts: tuple[str, ...] = field(default_factory=lambda: tuple(
        h.strip().lower() for h in _env("ALLOWED_HOSTS", "meet.ffmuc.net,meet.jit.si").split(",") if h.strip()))
    resource_hosts: tuple[str, ...] = field(default_factory=lambda: tuple(
        h.strip().lower() for h in _env("RESOURCE_HOSTS", "web-cdn.jitsi.net").split(",") if h.strip()))
    max_meetings: int = int(_env("MAX_MEETINGS", "2"))
    max_pending: int = int(_env("MAX_PENDING", "96"))

    # Распознавание
    language: str = _env("LANGUAGE", "ru")
    beam_size: int = int(_env("BEAM_SIZE", "5"))
    # Показывать текст, пока человек ещё говорит (дороже для сервера распознавания).
    live_partials: bool = _env("LIVE_PARTIALS", "1") != "0"

    # Протокол
    llm_ctx_tokens: int = int(_env("LLM_CTX", "32768"))

    def __post_init__(self):
        if self.max_meetings < 1 or self.max_pending < 1 or not self.allowed_hosts:
            raise ValueError("VM_MAX_MEETINGS, VM_MAX_PENDING и VM_ALLOWED_HOSTS должны быть заданы корректно")

    @property
    def vad_model(self) -> Path:
        return self.models_dir / "silero_vad.onnx"

    @property
    def meetings_dir(self) -> Path:
        return self.data_dir / "meetings"


settings = Settings()
