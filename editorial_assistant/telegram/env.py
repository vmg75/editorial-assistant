import os
from pathlib import Path
import re
import shlex


def load_env(path: Path) -> None:
    """Read literal assignments. An explicitly exported variable takes precedence."""
    if not path.exists():
        return
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except UnicodeError:
        raise ValueError("Файл настроек должен быть в кодировке UTF-8.") from None
    settings = {}
    for number, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, raw = line.removeprefix("export ").partition("=")
        name = name.strip()
        try:
            values = shlex.split(raw, comments=True)
            if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) or len(values) > 1:
                raise ValueError
        except ValueError:
            raise ValueError(f"Некорректная настройка в строке {number}.") from None
        settings[name] = values[0] if values else ""
    for name, value in settings.items():
        os.environ.setdefault(name, value)
