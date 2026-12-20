from pathlib import Path
import json
import re

from ..models.image_size import validate_image_size
from ..validate import validate_registry


_TELEGRAM_LINK = r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/[^\s<>()\[\]\"']+"


def strip_telegram_links(text: str) -> str:
    text = re.sub(rf"\[([^\]\n]+)\]\({_TELEGRAM_LINK}\)", r"\1", text, flags=re.IGNORECASE)
    return re.sub(rf"(?<![\w./-]){_TELEGRAM_LINK}", "[ссылка Telegram удалена]", text,
                  flags=re.IGNORECASE)


def voice_path(directory: Path) -> Path:
    compact = directory / "voice.prompt.md"
    return compact if compact.is_file() else directory / "voice.md"


def load_guidance(root: Path, registry: dict, *, image_model: str = "") -> dict:
    errors = validate_registry(registry)
    if errors:
        raise ValueError("\n".join(errors))

    def read(path: Path, *, optional: bool = False) -> str:
        if optional and not path.is_file():
            return ""
        text = path.read_text(encoding="utf-8").strip()
        if not text:
            raise ValueError(f"Редакционные правила пусты: {path}")
        return text

    def extra(directory: str, name: str, filename: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            return ""
        return read(root / directory / name / filename, optional=True)

    def voice(directory: Path, *, optional: bool = False) -> str:
        return strip_telegram_links(read(voice_path(directory), optional=optional))

    guidance = {name: read(root / f"{name}.md") for name in ("research", "review", "image")}
    guidance["voice"] = voice(root)
    guidance["format_voice"] = {
        kind: voice(root / "formats" / kind, optional=True)
        for kind in dict.fromkeys(settings["type"] for settings in registry["channels"].values())
    }
    guidance["channel_voice"] = {
        channel: voice(root / "channels" / channel, optional=True)
        if re.fullmatch(r"[A-Za-z0-9_-]+", channel) else ""
        for channel in registry["channels"]
    }
    guidance["channel_formats"] = {
        channel: settings["type"] for channel, settings in registry["channels"].items()
    }
    def image_size(directory: Path) -> dict:
        path = directory / "image.json"
        if not path.is_file():
            return {}
        try:
            return validate_image_size(json.loads(path.read_text(encoding="utf-8")), image_model)
        except ValueError as error:
            raise ValueError(f"{path}: {error}") from error

    default_size = image_size(root)
    format_sizes = {
        kind: image_size(root / "formats" / kind) or default_size
        for kind in guidance["format_voice"]
    }
    guidance["channel_image_size"] = {
        channel: (image_size(root / "channels" / channel) or format_sizes[settings["type"]])
        if re.fullmatch(r"[A-Za-z0-9_-]+", channel) else format_sizes[settings["type"]]
        for channel, settings in registry["channels"].items()
    }
    guidance["preset_image"] = {}
    guidance["preset_image_size"] = {}
    for preset, settings in registry["presets"].items():
        channels = settings["channels"]
        detail = extra("presets", preset, "image.md")
        if not detail and len(channels) == 1:
            detail = extra("channels", channels[0], "image.md")
        guidance["preset_image"][preset] = "\n\n".join(filter(None, (guidance["image"], detail)))
        size = image_size(root / "presets" / preset) if re.fullmatch(r"[A-Za-z0-9_-]+", preset) else {}
        channel_sizes = [guidance["channel_image_size"][channel] for channel in channels]
        shared_size = channel_sizes[0] if all(item == channel_sizes[0] for item in channel_sizes) else default_size
        guidance["preset_image_size"][preset] = size or shared_size
    return guidance
