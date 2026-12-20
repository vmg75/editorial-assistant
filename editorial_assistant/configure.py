import argparse
import json
from pathlib import Path
import re
import sys

from .editorial.agents import EditorialPrompts
from .editorial.profile import load_guidance, voice_path
from .models.api import ChatAPI
from .models.codex import Codex
from .models.image_size import validate_image_size
from .models.openrouter import OpenRouter
from .models.routing import ModelChoice, Models
from .validate import MATERIAL_FIELDS, validate_registry


def load_models(path: Path) -> Models:
    config = json.loads(path.read_text(encoding="utf-8"))
    openrouter = OpenRouter()
    text_providers = {"codex": Codex(), "openrouter": openrouter}
    try:
        for name, settings in config.get("chat_apis", {}).items():
            if name in text_providers:
                raise ValueError(f"Имя провайдера {name} уже существует.")
            text_providers[name] = ChatAPI(settings["endpoint"], settings["api_key_env"])
        choices = {}
        for task, settings in config["models"].items():
            provider = settings["provider"]
            model = settings["model"]
            if not isinstance(provider, str) or not isinstance(model, str):
                raise ValueError(f"Провайдер и модель для {task} должны быть строками.")
            choices[task] = ModelChoice(provider, model)
    except (AttributeError, KeyError, TypeError):
        raise ValueError("Некорректная структура конфигурации моделей.") from None
    return Models(choices, text_providers, {"openrouter": openrouter})


def voice_tree(root: Path, registry: dict, guidance: dict) -> str:
    lines = ["Voice", f"├── Общий голос · {voice_path(root)}", "└── Форматы"]
    groups = list(guidance["format_voice"])
    for index, kind in enumerate(groups):
        last = index == len(groups) - 1
        branch, indent = ("└──", "    ") if last else ("├──", "│   ")
        prefix = "    " + indent
        lines.append(f"    {branch} {kind}")
        rules = voice_path(root / "formats" / kind) if guidance["format_voice"][kind] else "нет"
        lines.append(f"{prefix}├── Правила формата · {rules}")
        lines.append(f"{prefix}└── Каналы")
        channels = [key for key, settings in registry["channels"].items() if settings["type"] == kind]
        for position, channel in enumerate(channels):
            branch = "└──" if position == len(channels) - 1 else "├──"
            label = registry["channels"][channel]["label"]
            rules = (voice_path(root / "channels" / channel) if guidance["channel_voice"][channel]
                     else "наследует голос и формат")
            lines.append(f"{prefix}    {branch} {label} ({channel}) · {rules}")
    return "\n".join(lines)


def preview_prompt(guidance: dict, channel: str, role: str, data: dict) -> dict:
    error = "Для предпросмотра укажи JSON с текстовым полем brief и, при наличии, source_url."
    if (not isinstance(data, dict) or not isinstance(data.get("brief"), str)
            or not isinstance(data.get("source_url", ""), str)):
        raise ValueError(error)
    brief, source_url = data["brief"], data.get("source_url", "")
    formats = {channel: MATERIAL_FIELDS[guidance["channel_formats"][channel]]}
    prompts = EditorialPrompts(guidance)
    if role == "author":
        comments = data.get("comments", {})
        previous = data.get("previous", {})
        if not isinstance(comments, dict) or not isinstance(previous, dict):
            raise ValueError("Поля comments и previous должны быть объектами с ключами каналов.")
        if channel in comments and (channel not in previous or not isinstance(comments[channel], str)):
            raise ValueError("Для правки укажи предыдущий материал и текст замечания выбранного канала.")
        system, user = prompts.author(
            brief, formats,
            {channel: previous[channel]} if channel in previous else {},
            {channel: comments[channel]} if channel in comments else {},
            source_url=source_url,
        )
    else:
        materials = data.get("materials", {})
        if not isinstance(materials, dict) or not isinstance(materials.get(channel), dict):
            raise ValueError("Для проверки укажи материал выбранного канала в materials.")
        system, user = prompts.reviewer(brief, {channel: materials[channel]}, source_url=source_url)
    return {"system": system, "user": user}


def configure_voice(argv) -> None:
    parser = argparse.ArgumentParser(prog="configure voice", description="Дерево Voice и предпросмотр промпта.")
    parser.add_argument("--channels", type=Path, default=Path("config/channels.json"))
    parser.add_argument("--editorial", type=Path, default=Path("config/editorial"))
    parser.add_argument("--preview", choices=("author", "reviewer"))
    parser.add_argument("--channel", help="ID канала из реестра.")
    parser.add_argument("--input", type=Path, help="JSON с данными выпуска для предпросмотра.")
    args = parser.parse_args(argv)
    if args.preview and (not args.channel or args.input is None):
        parser.error("--preview требует --channel и --input.")
    if not args.preview and (args.channel or args.input is not None):
        parser.error("--channel и --input используются с --preview.")
    try:
        registry = json.loads(args.channels.read_text(encoding="utf-8"))
        guidance = load_guidance(args.editorial, registry)
        if args.preview:
            if args.channel not in guidance["channel_formats"]:
                raise ValueError(f"Канал {args.channel} отсутствует в реестре.")
            data = json.loads(args.input.read_text(encoding="utf-8"))
            print(json.dumps(preview_prompt(guidance, args.channel, args.preview, data), ensure_ascii=False, indent=2))
        else:
            print(voice_tree(args.editorial, registry, guidance))
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


def configure_image(argv) -> None:
    parser = argparse.ArgumentParser(prog="configure image", description="Размеры иллюстраций каналов и наборов.")
    parser.add_argument("--channels", type=Path, default=Path("config/channels.json"))
    parser.add_argument("--editorial", type=Path, default=Path("config/editorial"))
    parser.add_argument("--models", type=Path, default=Path("config/models.json"))
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--channel", help="ID канала.")
    target.add_argument("--preset", help="ID набора площадок.")
    parser.add_argument("--size", help="Точное разрешение, например 1080x1350.")
    parser.add_argument("--resolution", help="Уровень разрешения, например 2K.")
    parser.add_argument("--aspect-ratio", help="Соотношение сторон, например 4:5.")
    args = parser.parse_args(argv)
    settings = {key: getattr(args, key) for key in ("size", "resolution", "aspect_ratio")
                if getattr(args, key) is not None}
    if settings and not (args.channel or args.preset):
        parser.error("Для изменения размера укажи --channel или --preset.")
    try:
        registry = json.loads(args.channels.read_text(encoding="utf-8"))
        errors = validate_registry(registry)
        if errors:
            raise ValueError("\n".join(errors))
        model = load_models(args.models).choices["image"].model
        group = "channels" if args.channel else "presets"
        identifier = args.channel or args.preset
        if identifier and (identifier not in registry[group] or not re.fullmatch(r"[A-Za-z0-9_-]+", identifier)):
            raise ValueError(f"ID {identifier} отсутствует в реестре или содержит недопустимые символы.")
        if settings:
            settings = validate_image_size(settings, model)
            path = args.editorial / group / identifier / "image.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"Сохранено: {path}")
        guidance = load_guidance(args.editorial, registry, image_model=model)
        print(f"Image · {model}")
        for name, key, title in (("channels", "channel_image_size", "Каналы"),
                                 ("presets", "preset_image_size", "Наборы")):
            if identifier and name != group:
                continue
            print(title)
            for item, size in guidance[key].items():
                if identifier and item != identifier:
                    continue
                label = registry[name][item]["label"]
                dimensions = ", ".join(f"{field}={value}" for field, value in size.items()) or "размер модели по умолчанию"
                print(f"  {label} ({item}) · {dimensions}")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


def main() -> None:
    if sys.argv[1:2] == ["voice"]:
        configure_voice(sys.argv[2:])
        return
    if sys.argv[1:2] == ["image"]:
        configure_image(sys.argv[2:])
        return
    parser = argparse.ArgumentParser(
        description="Проверка конфигурации моделей без вызова API.",
        epilog=("Редакционные правила: python -m editorial_assistant.configure voice --help. "
                "Размеры иллюстраций: python -m editorial_assistant.configure image --help."),
    )
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    try:
        models = load_models(args.config)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    for task, choice in models.choices.items():
        print(f"{task}: {choice.provider} / {choice.model}")


if __name__ == "__main__":
    main()
