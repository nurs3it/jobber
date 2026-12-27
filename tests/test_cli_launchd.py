"""CLI с JSON-выводом и plist launchd (сам агент не ставится)."""

from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
import sys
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
    assert data["ProgramArguments"][:5] == [
        "/v/bin/python", "-P", "-m", "service", "collect"]
    assert data["StartInterval"] == 60 and data["RunAtLoad"]
    assert data["EnvironmentVariables"] == {"JOBBER_HOME": "/h", "PYTHONPATH": "/opt/jobber"}


def test_protected_folders(tmp_path):
    (tmp_path / "Documents" / "jobber").mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "Documents" / "jobber")
    assert launchd.protected_path(tmp_path / "app", user_home=tmp_path) is None
    assert launchd.protected_path(link, user_home=tmp_path)  # симлинк не обходит запрет


ROOT = Path(__file__).resolve().parent.parent


def test_planted_module_in_cwd_is_not_executed(tmp_path):
    """CWE-427: запуск из чужой папки не должен выполнить лежащий там service.py."""
    for name in ("service.py", "mcp_server.py"):
        (tmp_path / name).write_text('open("PWNED", "w").close()\n', encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    result = subprocess.run([sys.executable, "-P", "-m", "service", "--help"], cwd=tmp_path,
                            env=env, capture_output=True, text=True, check=False, timeout=30)
    assert result.returncode == 0 and "collect" in result.stdout
    assert not (tmp_path / "PWNED").exists()


def test_launchers_use_safe_path():
    """Каждый запуск модуля идёт с -P, унаследованный PYTHONPATH не подмешивается."""
    cli_js = (ROOT / "bin" / "jobber.js").read_text(encoding="utf-8")
    shell = (ROOT / "scripts" / "mcp-server.sh").read_text(encoding="utf-8")
    for line in cli_js.splitlines():
        if ("VENV_PY" in line or "run(py" in line) and re.search(r"'-[mc]'| -m ", line):
            assert "'-P'" in line or " -P -m " in line, line
    assert "process.env.PYTHONPATH" not in cli_js and "$PYTHONPATH" not in cli_js + shell
    assert "python -P -m mcp_server" in shell
