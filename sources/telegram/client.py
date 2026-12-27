"""TelethonBackend — реальный low-level доступ к Telegram (Telethon, user session).

ВАЖНО:
  - User session (MTProto), НЕ Bot API. Бот не видит личные чаты, подписки, группы и архив.
  - Файл сессии = полный доступ к аккаунту. Только локально, в .gitignore, как секрет.
  - Только чтение. Никаких отправок/вступлений/рассылок.
  - flood_sleep_threshold: при FloodWait Telethon сам подождёт (до порога); большие — пробрасываются.

Это интеграционный слой (реальная сеть/сессия), поэтому он не покрыт юнит-тестами.
Логика маппинга/задержек/фильтра архива протестирована в TelegramSource с фейковым backend.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from core.paths import jobber_home


class TelethonBackend:
    """Обёртка над telethon.TelegramClient с безопасными дефолтами (read-only).

    Только чтение: список диалогов и история. Отметки о прочтении не отправляются.
    """

    def __init__(self, config: dict[str, Any], secrets: dict[str, Any]) -> None:
        self._config = config or {}
        self._secrets = secrets or {}
        self._client = None  # telethon.TelegramClient
        self._peers: dict[int, Any] = {}  # id диалога → input peer из списка
        self._requests = 0

    @property
    def requests(self) -> int:
        return getattr(self._client, "requests", self._requests)

    # --- соединение ---

    async def connect(self, *, interactive: bool = False) -> None:
        """Подключиться. Код и 2FA спрашиваются только при interactive=True (``jobber login``).

        Без этого фоновый запуск с протухшей сессией запрашивал бы код на каждом тике.
        """
        from telethon import TelegramClient

        class CountingClient(TelegramClient):
            requests = 0

            async def __call__(self, request, ordered=False, flood_sleep_threshold=None):
                self.requests += 1
                return await super().__call__(request, ordered, flood_sleep_threshold)

        api_id = self._secrets.get("api_id")
        api_hash = self._secrets.get("api_hash")
        session_name = self._secrets.get("session_name", "jobber")
        if not (api_id and api_hash):
            raise RuntimeError(
                "Нет TG_API_ID/TG_API_HASH в .env. Заполните их (см. /onboard, my.telegram.org)."
            )

        home = jobber_home()
        home.mkdir(parents=True, exist_ok=True)
        # flood_sleep_threshold: короткий FloodWait переждать, длинный пробросить сборщику.
        self._client = CountingClient(
            str(home / session_name), int(api_id), str(api_hash),
            flood_sleep_threshold=120, receive_updates=False,
        )
        if interactive:
            await self._client.start(phone=self._secrets.get("phone"))
            return
        await self._client.connect()
        if not await self._client.is_user_authorized():
            await self.close()
            raise RuntimeError("Сессия Telegram не авторизована: выполните `jobber login`.")

    async def close(self) -> None:
        if self._client is not None:
            self._requests = self._client.requests
            await self._client.disconnect()
            self._client = None

    # --- чтение (read-only) ---

    async def iter_dialogs(self, include_archived: bool) -> AsyncIterator[Any]:
        """Диалоги основной папки и (опц.) архива (folder 1). Без folder Telethon отдаёт всё."""
        assert self._client is not None, "Сначала connect()"
        for folder in (0, 1) if include_archived else (0,):
            async for d in self._client.iter_dialogs(folder=folder, ignore_migrated=True):
                self._peers[d.id] = d.input_entity
                yield d

    async def iter_messages(self, dialog_id: int, min_id: int | None) -> AsyncIterator[Any]:
        """С min_id — всё новее него, от старых к новым. Без него (первый проход) — последние
        first_pass.max_messages_per_dialog, от новых к старым.
        """
        assert self._client is not None, "Сначала connect()"
        peer = self._peers.get(dialog_id, dialog_id)
        if min_id is not None:
            async for m in self._client.iter_messages(peer, min_id=min_id, reverse=True):
                yield m
        else:
            cap = int(self._config.get("first_pass", {}).get("max_messages_per_dialog", 300))
            async for m in self._client.iter_messages(peer, limit=cap):
                yield m
