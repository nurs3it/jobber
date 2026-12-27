"""CLI с JSON-выводом и plist launchd (сам агент не ставится)."""

from __future__ import annotations

import json
import plistlib
from pathlib import Path

from service import cli, launchd
from storage.inbox import Inbox


def test_inbox_cli_json(capsys):
    Inbox().commit("habr", "habr", [{"external_id": "cli", "title": "React dev",
                                     "text": "уникальный текст для cli", "status": "new"}],
                   [], None)
    assert cli.main(["inbox", "list", "--status", "new", "--json"]) == 0
    items = json.loads(capsys.readouterr().out)
    item_id = next(i["id"] for i in items if i["external_id"] == "cli")
    assert cli.main(["inbox", "set", str(item_id), "в работе", "--reason", "проверяю"]) == 0
    capsys.readouterr()
    assert cli.main(["inbox", "show", str(item_id)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "in_progress"
    assert cli.main(["inbox", "set", str(item_id), "чушь"]) == 1
    capsys.readouterr()
    assert cli.main(["state", "--json"]) == 0
    assert "counts" in json.loads(capsys.readouterr().out)


def test_plist():
    data = plistlib.loads(launchd.render("/v/bin/python", Path("/opt/jobber"), Path("/h")))
    assert data["ProgramArguments"][:4] == ["/v/bin/python", "-m", "service", "collect"]
    assert data["StartInterval"] == 60 and data["RunAtLoad"]
    assert data["EnvironmentVariables"] == {"JOBBER_HOME": "/h", "PYTHONPATH": "/opt/jobber"}


def test_protected_folders(tmp_path):
    (tmp_path / "Documents" / "jobber").mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "Documents" / "jobber")
    assert launchd.protected_path(tmp_path / "app", user_home=tmp_path) is None
    assert launchd.protected_path(link, user_home=tmp_path)  # симлинк не обходит запрет
