import argparse
import json
from pathlib import Path

from .models.api import ChatAPI
from .models.codex import Codex
from .models.openrouter import OpenRouter
from .models.routing import ModelChoice, Models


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


def main() -> None:
    parser = argparse.ArgumentParser(description="Проверка конфигурации моделей без вызова API.")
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
