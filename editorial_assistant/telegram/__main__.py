import argparse
import json
import logging
import os
from pathlib import Path
from time import sleep

from ..collectors.serpapi import SerpApiSearch
from ..collectors.yandex import SearchError, YandexSearch
from ..configure import load_models
from ..editorial.news import ForeignWebSearch, InternationalNews, NEWS_LABELS, describe_card
from ..editorial.orchestrator import Orchestrator
from ..editorial.profile import load_guidance
from ..editorial.schedule import ScheduleSettings
from ..editorial.source import AlternativeSources
from ..editorial.store import EditorialStore
from ..models.base import ModelError
from .api import Telegram, TelegramError
from .bot import EditorBot
from .env import load_env


LOGGER = logging.getLogger(__name__)


def search_collectors():
    collectors = {}
    if os.environ.get("YANDEX_SEARCH_API_KEY") and os.environ.get("YANDEX_SEARCH_FOLDER_ID"):
        collectors["yandex"] = YandexSearch(os.environ["YANDEX_SEARCH_API_KEY"], os.environ["YANDEX_SEARCH_FOLDER_ID"])
    if os.environ.get("SERPAPI_API_KEY"):
        collectors["google"] = SerpApiSearch(
            os.environ["SERPAPI_API_KEY"], language=os.environ.get("SERPAPI_LANGUAGE", "en"),
            country=os.environ.get("SERPAPI_COUNTRY", "us"), proxy=os.environ.get("EDITORIAL_SEARCH_SOCKS_PROXY", ""),
        )
    return collectors


def poll(bot, telegram):
    offset = 0
    while True:
        bot.tick_schedule()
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
    parser.add_argument("--schedule", type=Path, help="JSON настроек расписания; по умолчанию рядом с channels.json.")
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--check", action="store_true", help="Проверить локальные конфиги и базу.")
    parser.add_argument("--preview-news", nargs=2, metavar=("РЕЖИМ", "ТЕМА"),
                        help="Напечатать пробную подборку без записи в базу и отправки в Telegram.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        channels = json.loads(args.channels.read_text(encoding="utf-8"))
        schedule = ScheduleSettings(args.schedule or args.channels.with_name("schedule.json"))
        schedule.load()
        models = load_models(args.models)
        guidance = load_guidance(args.editorial, channels, image_model=models.choices["image"].model)
        workflow = Orchestrator(models, channels, guidance=guidance)
        if args.check:
            EditorialStore(args.database)
            print("Конфигурация и база Telegram-бота готовы.")
            return
        load_env(args.env_file)
        collectors = search_collectors()
        experts_path = args.models.with_name("experts.json")
        international = InternationalNews(collectors.get("google"), models,
                                           experts_path if experts_path.is_file() else Path("examples/experts.json"),
                                           expert_proxy=os.environ.get("EDITORIAL_SEARCH_SOCKS_PROXY", ""),
                                           locales=os.environ.get("EDITORIAL_NEWS_EDITIONS", ""))
        if args.preview_news:
            mode, topic = args.preview_news
            if mode not in NEWS_LABELS or not topic.strip() or len(topic) > 330:
                raise ValueError("Укажи режим news, experts или popular и тему до 330 символов.")
            result = international.collect(topic, mode, max_search_requests=schedule.load().max_search_requests)
            for notice in result.notices:
                print(notice)
            print("\n\n".join(describe_card(card) for card in result.cards[:3]) or "Подходящих карточек нет.")
            return

        store = EditorialStore(args.database)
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
        try:
            telegram.set_commands()
        except TelegramError as error:
            LOGGER.warning("Не удалось обновить список команд Telegram (%s).", error.status)
        expected_id = os.environ.get("EDITORIAL_BOT_ID", "")
        if expected_id:
            if not expected_id.isascii() or not expected_id.isdecimal() or int(expected_id) <= 0:
                raise ValueError("EDITORIAL_BOT_ID должен быть положительным числом.")
            if telegram.call("getMe", {}).get("id") != int(expected_id):
                raise ValueError("Токен принадлежит другому Telegram-боту.")
        search = collectors[search_provider]
        if search_provider == "google":
            LOGGER.info("Поиск /search: Google, язык %s, регион %s, зарубежные источники.", search.language, search.country)
            search = ForeignWebSearch(search, models)
        else:
            LOGGER.info("Поиск /search: Яндекс.")
        bot = EditorBot(
            telegram, store, workflow, {search_provider: search}, editors,
            os.environ.get("EDITORIAL_SEARCH_QUERY", "новости правила этикета поведение общественные места"),
            international_news=international,
            alternative_sources=AlternativeSources(collectors.get("google"), collectors.get("yandex"), models),
            schedule=schedule,
        )
        try:
            bot.recover_schedule()
            poll(bot, telegram)
        finally:
            bot.close()
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError, ModelError, SearchError, TelegramError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
