# Установка на второй Mac (всегда включённый)

Jobber собирает вакансии сам, без LLM. Разбирает их Claude на любом Mac командой `/jobs`.
Код ставится в `~/jobber-app`: **не** в Documents, Desktop или Downloads, туда launchd не пускают.

Пока PR не влит, после `git clone` выполните `git -C ~/jobber-app checkout feat/inbox-collector-admin`.

## 1. Программы

```bash
brew install git node python@3.12
python3.12 --version && node --version          # проверка: обе версии напечатаны
```

## 2. Код и окружение

```bash
git clone https://github.com/nurs3it/jobber ~/jobber-app
node ~/jobber-app/bin/jobber.js setup
~/.jobber/bin/jobber state                       # проверка: JSON с counts
```

## 3. Настройки и резюме с первого Mac

Выполнить **на первом Mac** (вместо `mac2` ваш ssh-хост; на втором включите «Удалённый вход»):

```bash
scp ~/.jobber/config.yaml mac2:.jobber/config.yaml
scp ~/.jobber/profile/cv.md mac2:.jobber/profile/cv.md
ssh mac2 '~/.jobber/bin/jobber profile' | head -20   # проверка: видно резюме и фильтры
```

Старый `config.yaml` подходит: новые настройки берутся из дефолтов.
**Файл `*.session` не копировать**: одну сессию с двух адресов Telegram может аннулировать.

## 4. Ключи и новый вход в Telegram (на втором Mac)

```bash
nano ~/.jobber/.env                              # TG_API_ID, TG_API_HASH, TG_PHONE
~/.jobber/bin/jobber login                       # код из Telegram и пароль 2FA
```

Проверка: «Логин успешен». Ключи те же, сессия новая.

## 5. Замер и первый обход

Курсоры лежат в базе. Чтобы второй Mac не поднимал уже разобранное, можно перенести и её
(`scp ~/.jobber/storage/jobber.db mac2:.jobber/storage/`, когда на первом Mac ничего не сканирует).
Без неё первый проход берёт `first_pass.depth_days` дней.

```bash
~/.jobber/bin/jobber bench                       # без записи: секунды, запросы, открытые чаты
~/.jobber/bin/jobber collect                     # настоящий проход (первый может идти долго)
~/.jobber/bin/jobber inbox list --limit 5        # проверка: появились вакансии
```

## 6. Не давать Mac засыпать

```bash
sudo pmset -c sleep 0 autorestart 1
pmset -g | grep -E " sleep|autorestart"          # проверка: sleep 0
```

Включите автоматический вход пользователя (Системные настройки, «Пользователи и группы»):
LaunchAgent работает только при выполненном входе. С FileVault после перезагрузки нужно войти вручную.

## 7. Расписание

Из терминала самого Mac (не по SSH):

```bash
~/.jobber/bin/jobber scheduler on
~/.jobber/bin/jobber scheduler status            # проверка: installed и loaded true
sleep 90; ~/.jobber/bin/jobber state             # проверка: свежий finished_at
```

Интервалы меняются в админке без переустановки. Выключить: `scheduler off`.
Лог: `~/.jobber/logs/collector.log`.

## 8. Админка

На втором Mac: `~/.jobber/bin/jobber admin`. С первого:

```bash
ssh -t -L 8765:127.0.0.1:8765 mac2 '~/.jobber/bin/jobber admin'
```

Откройте напечатанную ссылку `http://127.0.0.1:8765/?token=…` целиком: без токена админка не
пускает. Ссылка одноразовая: для нового браузера или после потери cookie перезапустите команду.
Если пробросили другой локальный порт, замените порт в ссылке.

## 9. Разбор с первого Mac

Скопируйте `~/jobber-app/.claude/commands/jobs.md` в `~/.claude/commands/` на первом Mac
(или выполните там `jobber setup` новой версии) и в Claude Code: `/jobs mac2`.

## LinkedIn (по желанию)

Настройте на LinkedIn письма Job Alerts, в почте создайте пароль приложения, впишите
`LINKEDIN_IMAP_USER` и `LINKEDIN_IMAP_PASSWORD` (админка, «Секреты») и включите источник в настройках.
Письма читаются только на чтение, в сам LinkedIn jobber не заходит.

## Обновить и удалить

```bash
git -C ~/jobber-app checkout main && git -C ~/jobber-app pull
node ~/jobber-app/bin/jobber.js setup            # после этого: scheduler on ещё раз
node ~/jobber-app/bin/jobber.js remove           # снимает агент и venv; --purge удаляет и данные
rm -rf ~/jobber-app
```

Не выполняйте `jobber update` на этой установке: он ставит глобальный npm-пакет по последнему тегу
рядом с клоном.
