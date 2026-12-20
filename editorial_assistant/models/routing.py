from collections.abc import Mapping
from dataclasses import dataclass

from .base import Illustration, ImageProvider, TextProvider


@dataclass(frozen=True)
class ModelChoice:
    provider: str
    model: str


class Models:
    def __init__(
        self,
        choices: Mapping[str, ModelChoice],
        text_providers: Mapping[str, TextProvider],
        image_providers: Mapping[str, ImageProvider],
    ):
        if set(choices) != {"analysis", "text", "image"}:
            raise ValueError("Нужен выбор модели для analysis, text и image.")
        for task, choice in choices.items():
            providers = image_providers if task == "image" else text_providers
            if choice.provider not in providers or not choice.model.strip():
                raise ValueError(f"Для {task} указана неподходящая модель или провайдер.")
        self.choices = dict(choices)
        self.text_providers = dict(text_providers)
        self.image_providers = dict(image_providers)

    def complete(self, task: str, instruction: str, material: str) -> str:
        choice = self.choices[task]
        return self.text_providers[choice.provider].complete(choice.model, instruction, material)

    def illustrate(self, prompt: str, reference: Illustration | None = None, *, sizing: dict | None = None) -> Illustration:
        choice = self.choices["image"]
        provider = self.image_providers[choice.provider]
        if sizing:
            return provider.illustrate(choice.model, prompt, reference, sizing=sizing)
        return provider.illustrate(choice.model, prompt, reference)
