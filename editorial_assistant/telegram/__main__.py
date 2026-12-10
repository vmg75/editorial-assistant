import argparse
import json
import logging
import os
from pathlib import Path
from time import sleep

from ..collectors.yandex import YandexSearch
from ..collectors.serpapi import SerpApiSearch
from ..configure import load_models
from ..editorial.orchestrator import Orchestrator
from ..editorial.profile import load_guidance
from ..editorial.store import EditorialStore
from .api import Telegram, TelegramError
from .bot import EditorBot
from .env import load_env


LOGGER = logging.getLogger(__name__)


def poll(bot, telegram):
    offset = 0
    while True:
        try:
            for update in telegram.updates(offset):
                try:
                    bot.handle(update)
                except TelegramError as error:
                    LOGGER.warning("Ответ пользователю не дошёл (%s).", error.status)
                offset = update["update_id"] + 1
        except TelegramError as error:
            if error.status in {401, 403, 409}:
                raise
            LOGGER.warning("Повтор получения обновлений Telegram (%s).", error.status)
            sleep(min(60, max(2, error.delay)))


def main():
    parser = argparse.ArgumentParser(description="Запуск редакционного бота в личном Telegram-чате.")
    parser.add_argument("--database", type=Path, default=Path("data/editorial.sqlite3"))
    parser.add_argument("--models", type=Path, default=Path("config/models.json"))
    parser.add_argument("--channels", type=Path, default=Path("config/channels.json"))
    parser.add_argument("--editorial", type=Path, default=Path("config/editorial"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--check", action="store_true", help="Проверить локальные конфиги и базу.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        channels = json.loads(args.channels.read_text(encoding="utf-8"))
        guidance = load_guidance(args.editorial, channels)
        workflow = Orchestrator(load_models(args.models), channels, guidance=guidance)
        store = EditorialStore(args.database)
        if args.check:
            print("Конфигурация и база Telegram-бота готовы.")
            return
        load_env(args.env_file)
        search_provider = os.environ.get("EDITORIAL_SEARCH_PROVIDER", "yandex").lower()
        provider_keys = {"yandex": ("YANDEX_SEARCH_API_KEY", "YANDEX_SEARCH_FOLDER_ID"),
                         "google": ("SERPAPI_API_KEY",)}
        if search_provider not in provider_keys:
            raise ValueError("EDITORIAL_SEARCH_PROVIDER должен быть yandex или google.")
        required = ("EDITORIAL_BOT_TOKEN", "EDITORIAL_EDITOR_IDS") + provider_keys[search_provider]
        missing = [name for name in required if not os.environ.get(name)]
        if missing:
            raise ValueError("Задай переменные окружения: " + ", ".join(missing))
        try:
            editors = {int(part.strip()) for part in os.environ["EDITORIAL_EDITOR_IDS"].split(",")}
            if not editors or min(editors) <= 0:
                raise ValueError
        except ValueError:
            raise ValueError("EDITORIAL_EDITOR_IDS должен содержать Telegram ID через запятую.") from None
        telegram = Telegram(os.environ["EDITORIAL_BOT_TOKEN"])
        expected_id = os.environ.get("EDITORIAL_BOT_ID", "")
        if expected_id:
            if not expected_id.isascii() or not expected_id.isdecimal() or int(expected_id) <= 0:
                raise ValueError("EDITORIAL_BOT_ID должен быть положительным числом.")
            if telegram.call("getMe", {}).get("id") != int(expected_id):
                raise ValueError("Токен принадлежит другому Telegram-боту.")
        if search_provider == "google":
            search = SerpApiSearch(os.environ["SERPAPI_API_KEY"],
                                   language=os.environ.get("SERPAPI_LANGUAGE", "en"),
                                   country=os.environ.get("SERPAPI_COUNTRY", "us"),
                                   proxy=os.environ.get("EDITORIAL_SEARCH_SOCKS_PROXY", ""))
        else:
            search = YandexSearch(os.environ["YANDEX_SEARCH_API_KEY"], os.environ["YANDEX_SEARCH_FOLDER_ID"])
        bot = EditorBot(
            telegram, store, workflow, {search_provider: search}, editors,
            os.environ.get("EDITORIAL_SEARCH_QUERY", "новости правила этикета поведение общественные места"),
        )
        try:
            poll(bot, telegram)
        finally:
            bot.close()
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError, TelegramError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
