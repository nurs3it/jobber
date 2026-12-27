"""Реестр источников вакансий.

Собирает включённые в config.yaml источники и отдаёт их ядру как список `JobSource`.
Включение/выключение — через секцию `sources` в config.yaml.

"""

from __future__ import annotations

from typing import Any

from core.config import load_secrets
from core.interfaces import JobSource


def build_sources(config: dict[str, Any], secrets: dict[str, Any] | None = None) -> list[JobSource]:
    """Вернуть список включённых источников по конфигу.

    Telegram — с реальным TelethonBackend, доски вакансий — WebSource, LinkedIn — письма по IMAP.
    """
    sources: list[JobSource] = []
    enabled = config.get("sources", {})
    secrets = secrets if secrets is not None else load_secrets()

    if enabled.get("telegram", {}).get("enabled"):
        from sources.telegram.client import TelethonBackend
        from sources.telegram.source import TelegramSource

        backend = TelethonBackend(config, secrets)
        sources.append(TelegramSource(config, backend=backend))

    from sources.web.source import SITES, WebSource

    sources.extend(WebSource(name, config) for name in SITES
                   if enabled.get(name, {}).get("enabled"))

    if enabled.get("linkedin", {}).get("enabled"):
        from sources.linkedin.source import LinkedInSource

        sources.append(LinkedInSource(config))

    if enabled.get("webboards", {}).get("enabled"):
        from sources.webboards.source import WebBoardsSource

        sources.append(WebBoardsSource(config))

    return sources
