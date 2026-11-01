"""Настройки VoiceMind Meet. Всё задаётся переменными окружения с префиксом VM_."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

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

    viewer_password: str = _env("VIEWER_PASSWORD", "")
    max_upload_bytes: int = int(_env("MAX_UPLOAD_BYTES", "536870912"))
    deployment_name: str = _env("DEPLOYMENT_NAME", "Рабочее пространство")[:100]
    public_url: str = _env("PUBLIC_URL", "").strip().rstrip('/')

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

    auth_header: str = _env("AUTH_HEADER", "").strip()
    trusted_proxies: tuple[str, ...] = field(default_factory=lambda: tuple(
        h.strip() for h in _env("TRUSTED_PROXIES", "").split(",") if h.strip()))
    cookie_secure: str = _env("COOKIE_SECURE", "auto")
    metrics_token: str = _env("METRICS_TOKEN", "")
    create_per_minute: int = int(_env("CREATE_PER_MINUTE", "6"))
    max_body: int = int(_env("MAX_BODY", "131072"))
    retention_days: float = float(_env("RETENTION_DAYS", "30"))
    audio_retention_days: float = float(_env("AUDIO_RETENTION_DAYS", "7"))
    keep_audio: bool = True
    log_format: str = _env("LOG_FORMAT", "json")
    log_level: str = _env("LOG_LEVEL", "INFO")
    shutdown_timeout: float = float(_env("SHUTDOWN_TIMEOUT", "20"))
    join_timeout: float = float(_env("JOIN_TIMEOUT", "300"))
    max_meeting_seconds: int = int(_env("MAX_MEETING_SECONDS", "14400"))
    max_participants: int = int(_env("MAX_PARTICIPANTS", "24"))
    min_disk_bytes: int = int(_env("MIN_DISK_BYTES", "1073741824"))
    notes_concurrency: int = 1
    backup_dir: Path = field(default_factory=lambda: Path(_env("BACKUP_DIR", str(ROOT / "backups"))))
    backup_key_file: Path = field(default_factory=lambda: Path(_env("BACKUP_KEY_FILE", str(ROOT / ".secrets" / "backup.key"))))

    def __post_init__(self):
        if self.public_url:
            url = urlsplit(self.public_url)
            if (url.scheme != 'https' or not url.hostname or url.username or url.password or
                url.path or url.query or url.fragment or any(c.isspace() for c in self.public_url) or
                url.hostname in ('localhost', '127.0.0.1', '::1')):
                raise ValueError('VM_PUBLIC_URL должен быть HTTPS-адресом установки без пути, пароля и параметров')
        if self.viewer_password and (not self.password or self.viewer_password == self.password):
            raise ValueError("VM_VIEWER_PASSWORD требует отдельный VM_PASSWORD и должен отличаться от него")
        if not 1 <= self.max_participants <= 200 or not 60 <= self.max_meeting_seconds <= 86400:
            raise ValueError("Некорректные лимиты длительности или участников")
        if not 4096 <= self.max_upload_bytes <= 2 * 1024 ** 3 or self.llm_ctx_tokens < 4096:
            raise ValueError("Некорректный лимит загрузки или контекст модели")
        if self.max_meetings < 1 or self.max_pending < 1 or not self.allowed_hosts:
            raise ValueError("VM_MAX_MEETINGS, VM_MAX_PENDING и VM_ALLOWED_HOSTS должны быть заданы корректно")
        if self.host not in ("127.0.0.1", "::1", "localhost") and not (self.password or self.auth_header):
            raise ValueError("Для доступа из сети нужен VM_PASSWORD или VM_AUTH_HEADER")
        if self.retention_days < 0 or self.audio_retention_days < 0 or self.max_body < 4096:
            raise ValueError("Некорректные параметры хранения/размера запроса")

    @property
    def inference_is_local(self) -> bool:
        """Desktop must distinguish a local API from actually local model endpoints."""
        for value in (self.whisper_url, self.llm_url):
            try:
                endpoint = urlsplit(value)
                if (endpoint.scheme not in ('http', 'https') or endpoint.username or endpoint.password or
                        endpoint.hostname not in ('127.0.0.1', '::1', 'localhost')):
                    return False
            except ValueError:
                return False
        return True

    @property
    def vad_model(self) -> Path:
        return self.models_dir / "silero_vad.onnx"

    @property
    def meetings_dir(self) -> Path:
        return self.data_dir / "meetings"


settings = Settings()
