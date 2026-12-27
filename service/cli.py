"""CLI сборщика. Вывод всегда JSON, чтобы опрашивать второй Mac по SSH без открытых портов:

    ssh mac2 '~/.jobber/bin/jobber inbox list --json'
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from core.config import load_config
from core.profile import DEFAULT_CV_PATH
from service import collector, launchd
from storage.inbox import STATUSES, Inbox


def _emit(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def state(config: dict[str, Any]) -> dict[str, Any]:
    inbox = Inbox()
    return {
        "schedule": {"enabled": config.get("schedule", {}).get("enabled", True),
                     **launchd.status()},
        "sources": inbox.runs(),
        "counts": inbox.counts(),
    }


def profile(config: dict[str, Any]) -> dict[str, Any]:
    """Всё, что нужно для оценки и писем. Секретов здесь нет."""
    cv = DEFAULT_CV_PATH.read_text(encoding="utf-8") if DEFAULT_CV_PATH.exists() else None
    keys = ("profile", "filters", "scoring", "cover_letter")
    return {"cv": cv, **{k: config.get(k) for k in keys}}


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="вывод всегда JSON")
    parser = argparse.ArgumentParser(prog="jobber")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("collect", parents=[common], help="один проход сбора")
    p.add_argument("--source")
    p.add_argument("--due", action="store_true", help="только те, у кого подошёл интервал")
    p.add_argument("--dry-run", action="store_true", help="ничего не писать в базу")
    p.add_argument("--quiet", action="store_true")

    p = sub.add_parser("bench", parents=[common],
                       help="замер обхода Telegram без записи в базу")
    p.add_argument("--source", default="telegram")

    p = sub.add_parser("inbox", help="инбокс вакансий")
    inbox = p.add_subparsers(dest="action", required=True)
    q = inbox.add_parser("list", parents=[common])
    q.add_argument("--status", default="new", help=f"{', '.join(STATUSES)} или all")
    q.add_argument("--limit", type=int, default=100)
    q = inbox.add_parser("show", parents=[common])
    q.add_argument("id", type=int)
    q = inbox.add_parser("set", parents=[common])
    q.add_argument("id", type=int)
    q.add_argument("status")
    q.add_argument("--reason")

    sub.add_parser("state", parents=[common], help="состояние последнего обхода")
    sub.add_parser("profile", parents=[common], help="cv.md и настройки для писем")
    p = sub.add_parser("scheduler", aliases=["collector"], parents=[common],
                       help="launchd-агент автосбора")
    p.add_argument("action", choices=["on", "off", "status"])
    p.add_argument("--dry-run", action="store_true", help="показать plist, не ставить")
    p = sub.add_parser("admin", help="локальная админка на 127.0.0.1")
    p.add_argument("--port", type=int)
    sub.add_parser("login", help="вход в Telegram (код и 2FA вводятся здесь)")
    return parser


def _run(args: argparse.Namespace) -> int:
    config = load_config()
    if args.cmd == "collect":
        result = collector.run_sync(
            config=config, only=args.source, due=args.due, dry_run=args.dry_run)
        result["new"] = [
            {k: i.get(k) for k in ("id", "source", "title", "company", "link")}
            for i in result["new"]]
        if not args.quiet:
            _emit(result)
        return 0
    if args.cmd == "bench":
        result = collector.run_sync(config=config, only=args.source, dry_run=True)
        result["new"] = len(result["new"])
        _emit(result)
        return 0
    if args.cmd == "inbox":
        box = Inbox()
        if args.action == "list":
            _emit(box.list(args.status, args.limit))
        elif args.action == "show":
            item = box.get(args.id)
            _emit(item or {"error": "нет такой вакансии"})
            return 0 if item else 1
        else:
            ok = box.set_status(args.id, args.status, args.reason)
            _emit({"ok": ok, "id": args.id})
            return 0 if ok else 1
        return 0
    if args.cmd == "state":
        _emit(state(config))
        return 0
    if args.cmd == "profile":
        _emit(profile(config))
        return 0
    if args.cmd in ("scheduler", "collector"):
        if args.action == "on":
            _emit(launchd.install(dry_run=args.dry_run))
        elif args.action == "off":
            _emit(launchd.uninstall())
        else:
            _emit(launchd.status())
        return 0
    if args.cmd == "admin":
        from service.admin import serve

        serve(args.port or int(config.get("admin", {}).get("port", 8765)))
        return 0
    from sources.telegram.__main__ import main as telegram_main

    return telegram_main(["login"])


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _run(args)
    except (RuntimeError, ValueError, OSError) as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False), file=sys.stderr)
        return 1
