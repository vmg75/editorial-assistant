"""Проверка структуры выпуска, адаптированная из Контент-завода."""
import argparse
import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit


MATERIAL_FIELDS = {
    "telegram": ("content",),
    "vk": ("content",),
    "site": ("slug", "title", "summary", "body"),
}


def present(value):
    return isinstance(value, str) and bool(value.strip())


def valid_url(value):
    if not present(value):
        return False
    try:
        url = urlsplit(value)
        return url.scheme in {"https", "http"} and bool(url.hostname)
    except ValueError:
        return False


def validate_registry(registry):
    if not isinstance(registry, dict):
        return ["Настройки каналов должны быть объектом"]
    channels, presets = registry.get("channels"), registry.get("presets")
    if not isinstance(channels, dict) or not channels or not isinstance(presets, dict) or not presets:
        return ["Нужны непустые объекты channels и presets"]
    errors = []
    for key, channel in channels.items():
        if (
            not present(key) or not isinstance(channel, dict)
            or not isinstance(channel.get("type"), str) or channel["type"] not in MATERIAL_FIELDS
            or not present(channel.get("label"))
        ):
            errors.append(f"Некорректный канал {key}")
    for key, preset in presets.items():
        ids = preset.get("channels") if isinstance(preset, dict) else None
        if (
            not present(key) or not isinstance(ids, list) or not ids
            or any(not present(item) or item not in channels for item in ids)
            or len(set(ids)) != len(ids) or not present(preset.get("label"))
        ):
            errors.append(f"Некорректный набор каналов {key}")
    return errors


def validate_release_header(draft):
    if not isinstance(draft, dict):
        return ["Выпуск должен быть объектом"]
    errors = []
    if draft.get("schema_version") != "editorial-release/v1":
        errors.append("Неизвестная версия формата")
    if not present(draft.get("event_id")) or type(draft.get("revision")) is not int or draft["revision"] < 1:
        errors.append("Нужны идентификатор события и положительный номер версии")
    source = draft.get("source")
    if not isinstance(source, dict) or not present(source.get("title")) or not valid_url(source.get("url")):
        errors.append("Укажи название и ссылку источника")
    else:
        published = source.get("published_at")
        try:
            if published is not None:
                date.fromisoformat(published)
        except (TypeError, ValueError):
            errors.append("Дата источника должна быть датой ISO или null")
    return errors


def validate_release(draft, registry):
    errors = validate_registry(registry)
    if errors:
        return errors
    errors = validate_release_header(draft)
    if not isinstance(draft, dict):
        return errors
    preset = draft.get("preset")
    if not present(preset) or preset not in registry["presets"]:
        return errors + ["Неизвестный набор каналов"]
    materials = draft.get("materials")
    if not isinstance(materials, dict) or set(materials) != set(registry["presets"][preset]["channels"]):
        return errors + ["Материалы должны точно соответствовать выбранным каналам"]
    for key, material in materials.items():
        kind = registry["channels"][key]["type"]
        fields = MATERIAL_FIELDS[kind]
        if not isinstance(material, dict) or any(not present(material.get(field)) for field in fields):
            errors.append(f"{key}: отсутствуют поля " + ", ".join(fields))
            continue
        if kind == "site" and not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", material["slug"]):
            errors.append(f"{key}: некорректный slug")
        if any(
            marker in material[field].lower()
            for field in fields
            for marker in ("[уточнить]", "[todo]", "заполнить здесь")
        ):
            errors.append(f"{key}: остались незаполненные маркеры")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("--channels", type=Path, default=Path("examples/channels.json"))
    args = parser.parse_args()
    try:
        draft = json.loads(args.release.read_text(encoding="utf-8"))
        registry = json.loads(args.channels.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        parser.exit(1, f"Ошибка чтения JSON: {error}\n")
    errors = validate_release(draft, registry)
    if errors:
        parser.exit(1, "\n".join(errors) + "\n")
    print("Структура выпуска и набор каналов корректны.")


if __name__ == "__main__":
    main()
