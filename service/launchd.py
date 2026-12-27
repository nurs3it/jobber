"""launchd-агент автосбора (macOS): поставить, снять, статус.

Агент тикает раз в минуту и запускает только источники, у которых подошёл интервал.
Поэтому смена интервалов не требует переустановки, а после сна сбор догоняет сам:
пропущенные тики launchd не накапливает, следующий приходит в течение минуты.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path
from typing import Any

from core.paths import PACKAGE_ROOT, data_dir, jobber_home

LABEL = "com.jobber.collector"
TICK_SECONDS = 60
# launchd-агент не имеет доступа к этим папкам (TCC).
PROTECTED = ("Documents", "Desktop", "Downloads")


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def render(python: str, root: Path, home: Path) -> bytes:
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [python, "-P", "-m", "service", "collect", "--due", "--quiet"],
        "EnvironmentVariables": {"JOBBER_HOME": str(home), "PYTHONPATH": str(root)},
        "WorkingDirectory": str(home),
        "StartInterval": TICK_SECONDS,
        "RunAtLoad": True,
        "ProcessType": "Background",
        "StandardOutPath": str(home / "logs" / "launchd.log"),
        "StandardErrorPath": str(home / "logs" / "launchd.log"),
    })


def protected_path(*paths: Path | str, user_home: Path | None = None) -> Path | None:
    """Первый из путей, лежащий в защищённой папке (с учётом симлинков)."""
    base = (user_home or Path.home()).resolve()
    for path in paths:
        real = Path(path).resolve()
        if any(real.is_relative_to(base / name) for name in PROTECTED):
            return real
    return None


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, check=False)


def _require_mac() -> None:
    if sys.platform != "darwin":
        raise RuntimeError("расписание автосбора поддерживается только на macOS (launchd)")


def install(*, dry_run: bool = False) -> dict[str, Any]:
    _require_mac()
    home = jobber_home().resolve()
    content = render(sys.executable, PACKAGE_ROOT, home)
    if dry_run:
        return {"plist": str(plist_path()), "content": content.decode()}
    bad = protected_path(PACKAGE_ROOT, sys.prefix, home)
    if bad:
        raise RuntimeError(
            f"{bad} лежит в Documents, Desktop или Downloads: launchd туда не пустят. "
            "Установите код вне этих папок (см. .claude/docs/second-mac.md) и повторите.")
    data_dir("logs").mkdir(parents=True, exist_ok=True)
    path = plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    domain = f"gui/{os.getuid()}"
    _launchctl("bootout", f"{domain}/{LABEL}")
    result = _launchctl("bootstrap", domain, str(path))
    if result.returncode != 0:
        raise RuntimeError(
            f"launchctl bootstrap: {result.stderr.strip()} (нужен вход пользователя в систему)")
    return status()


def uninstall() -> dict[str, Any]:
    _require_mac()
    _launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    plist_path().unlink(missing_ok=True)
    return status()


def status() -> dict[str, Any]:
    loaded = sys.platform == "darwin" and _launchctl(
        "print", f"gui/{os.getuid()}/{LABEL}").returncode == 0
    return {"label": LABEL, "installed": plist_path().exists(), "loaded": loaded}
