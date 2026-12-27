# service/ — автономный сбор без LLM

**Файлы.** `collector.py` (проход по источникам, замок, FloodWait), `cli.py` (`python -m service`, JSON),
`launchd.py` (агент com.jobber.collector, тик 60 с), `admin.py` + `settings.py` (админка).

**Инварианты.**
- Курсор пишется одной транзакцией с вакансиями (`Inbox.commit`): обрыв ничего не теряет.
- Один файловый замок на всех, кто открывает сессию Telegram.
- Новая настройка в config.yaml → поле в `settings.SECTIONS`.
- Админка пускает только по токену запуска и слушает только 127.0.0.1; чужой текст всегда через `escape`, ссылки через `safe_href`.
- Тесты не трогают `~/.jobber` (JOBBER_HOME подменяется в conftest.py).
