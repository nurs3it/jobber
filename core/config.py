"""Загрузчик конфигурации: config.yaml + .env.

Единственная точка чтения настроек. Остальной код берёт конфиг отсюда, а не парсит YAML сам.
Секреты приходят из .env (через python-dotenv), настройки поведения — из config.yaml.

ИНВАРИАНТ: секреты (TG_API_HASH, сессия) никогда не логируются и не попадают в дайджест.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from core.paths import PACKAGE_ROOT, config_path, env_path, jobber_home

# Обратная совместимость: ROOT раньше указывал на корень кода.
ROOT = PACKAGE_ROOT
CONFIG_PATH = config_path()


def load_config(path: Path | None = None) -> dict[str, Any]:
    """Прочитать config.yaml (из JOBBER_HOME) поверх упакованных дефолтов.

    Слияние по ключам: config.yaml от старой версии получает новые настройки сам.
    Списки и значения пользователя заменяют дефолтные целиком.
    """
    path = path or config_path()
    default = PACKAGE_ROOT / "config.yaml"
    user = _read_yaml(path)
    if Path(path).resolve() == default.resolve():
        return user
    return _merge(_read_yaml(default), user)


def _read_yaml(path: Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def save_config(updates: dict[str, Any], path: Path | None = None) -> Path:
    """Записать значения по путям вида ``sources.telegram.enabled``.

    Комментарии и порядок сохраняются (ruamel.yaml). Запись атомарная, прежний файл
    остаётся рядом как config.yaml.bak.
    """
    from ruamel.yaml import YAML

    path = Path(path) if path is not None else jobber_home() / "config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    source = path if path.exists() else PACKAGE_ROOT / "config.yaml"
    rt = YAML()
    rt.preserve_quotes = True
    rt.width = 4096
    rt.indent(mapping=2, sequence=4, offset=2)
    with open(source, encoding="utf-8") as f:
        doc = rt.load(f) or {}
    for dotted, value in updates.items():
        node = doc
        *parents, leaf = dotted.split(".")
        for key in parents:
            if not isinstance(node.get(key), dict):
                node[key] = {}
            node = node[key]
        node[leaf] = value
    if path.exists():
        path.with_name(path.name + ".bak").write_bytes(path.read_bytes())
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        rt.dump(doc, f)
    tmp.replace(path)
    return path


def load_secrets() -> dict[str, str | None]:
    """Прочитать секреты из .env. НЕ логировать возвращаемое значение."""
    load_dotenv(env_path())
    return {
        "api_id": os.getenv("TG_API_ID"),
        "api_hash": os.getenv("TG_API_HASH"),
        "phone": os.getenv("TG_PHONE"),
        "session_name": os.getenv("TG_SESSION_NAME", "jobber"),
        "anthropic_api_key": os.getenv("ANTHROPIC_API_KEY"),
    }


def update_env(updates: dict[str, str], path: Path | None = None) -> Path:
    """Записать/обновить ключи в .env, сохраняя остальные строки и комментарии.

    Существующие ключи обновляются на месте; новые — дописываются в конец.
    Создаёт файл, если его нет. Возвращает путь.

    ⚠️ Значения — секреты. Не логировать содержимое и не печатать в чат.
    """
    path = Path(path) if path is not None else jobber_home() / ".env"
    if any("\n" in v or "\r" in v for v in updates.values()):
        raise ValueError("значение секрета не может содержать перенос строки")
    path.parent.mkdir(parents=True, exist_ok=True)
    remaining = dict(updates)

    lines: list[str] = []
    if path.exists():
        lines = path.read_text(encoding="utf-8").splitlines()

    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in remaining:
                out.append(f"{key}={remaining.pop(key)}")
                continue
        out.append(line)

    for key, value in remaining.items():
        out.append(f"{key}={value}")

    path.touch(mode=0o600, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path


def vault_dir(config: dict[str, Any]) -> Path:
    """Абсолютный путь к подпапке дайджеста внутри Obsidian vault.

    Относительный vault_path резолвится относительно JOBBER_HOME (пользовательские данные).
    """
    digest = config.get("digest", {})
    base = Path(digest.get("vault_path", "./vault"))
    if not base.is_absolute():
        base = jobber_home() / base
    return base / digest.get("subfolder", "Jobber")
