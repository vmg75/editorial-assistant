from dataclasses import dataclass
from typing import Protocol


class ModelError(RuntimeError):
    """A provider failed or returned an invalid result."""


@dataclass(frozen=True)
class Illustration:
    content: bytes
    media_type: str | None = None

    def __post_init__(self):
        if self.content.startswith(b"\x89PNG\r\n\x1a\n"):
            actual_type = "image/png"
        elif self.content.startswith(b"\xff\xd8\xff"):
            actual_type = "image/jpeg"
        elif self.content.startswith(b"RIFF") and self.content[8:12] == b"WEBP":
            actual_type = "image/webp"
        else:
            raise ModelError("Получен неподдерживаемый формат иллюстрации.")
        if self.media_type is not None and self.media_type != actual_type:
            raise ModelError("Формат иллюстрации не совпадает с содержимым.")
        object.__setattr__(self, "media_type", actual_type)


class TextProvider(Protocol):
    def complete(self, model: str, instruction: str, material: str) -> str: ...


class ImageProvider(Protocol):
    def illustrate(
        self, model: str, prompt: str, reference: Illustration | None = None, *,
        sizing: dict | None = None,
    ) -> Illustration: ...
