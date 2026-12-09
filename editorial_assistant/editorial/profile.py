from pathlib import Path
import re

from ..validate import validate_registry


def load_guidance(root: Path, registry: dict) -> dict:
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

    guidance = {name: read(root / f"{name}.md") for name in ("voice", "research", "review", "image")}
    guidance["channel_voice"] = {
        channel: "\n\n".join(filter(None, (
            extra("formats", settings["type"], "voice.md"),
            extra("channels", channel, "voice.md"),
        )))
        for channel, settings in registry["channels"].items()
    }
    guidance["preset_image"] = {}
    for preset, settings in registry["presets"].items():
        channels = settings["channels"]
        detail = extra("presets", preset, "image.md")
        if not detail and len(channels) == 1:
            detail = extra("channels", channels[0], "image.md")
        guidance["preset_image"][preset] = "\n\n".join(filter(None, (guidance["image"], detail)))
    return guidance
