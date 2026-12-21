from datetime import date, timedelta
from email.utils import formatdate
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
import json
import unittest
from unittest.mock import patch

from editorial_assistant.collectors.base import Candidate, NewsArticle
from editorial_assistant.collectors.experts import ExpertFeed
from editorial_assistant.collectors.serpapi import SerpApiSearch
from editorial_assistant.collectors.yandex import SearchError, SearchRateLimited
from editorial_assistant.editorial.news import ForeignWebSearch, InternationalNews
from editorial_assistant.editorial.store import EditorialStore
from editorial_assistant.telegram.bot import EditorBot
from test_serpapi import Response
from test_telegram_bot import FakeTelegram, ImmediateExecutor


TOPIC = "этикет в самолёте"
TODAY = date.today().isoformat()


class NewsFixture:
    def __init__(self):
        self.requests = []

    def news(self, query, language, country, days):
        self.requests.append((query, language, country, days))
        return {
            "en": [NewsArticle("https://example.com/a", "Middle seat armrests", "Air News", TODAY),
                   NewsArticle("https://example.org/a", "Airplane headphones controversy", "Travel News", TODAY),
                   NewsArticle("https://example.ru/r", "Третий случай", "Russian News", TODAY)],
            "fr": [NewsArticle("https://example.fr/a", "Les accoudoirs en avion", "Journal", TODAY)],
            "es": [NewsArticle("https://example.es/a", "Una copia del artículo", "Revista", TODAY)],
        }[language]


class ModelsFixture:
    def __init__(self):
        self.articles = []

    def complete(self, role, instruction, material):
        data = json.loads(material)
        if "languages" in data:
            assert data["topic"] == TOPIC
            return json.dumps({"en": "airplane etiquette", "fr": "politesse en avion", "es": "etiqueta en el avión"})
        if "articles" in data:
            self.articles = data["articles"]
            ids = {article["url"]: article["id"] for article in self.articles}
            if data["mode"] == "experts":
                return json.dumps([{
                    "title": "Эксперт о подлокотниках", "summary": "Автор разбирает спор о месте в самолёте.",
                    "angle": "Как договориться о подлокотнике?", "russian_query": "эксперт подлокотники самолёт",
                    "items": [0], "independent": [0],
                }])
            return json.dumps([{
                "title": "Спор о подлокотниках в самолёте", "summary": "В салоне вновь обсуждают среднее кресло.",
                "angle": "Как договориться о подлокотнике?", "russian_query": "рейс среднее кресло подлокотники",
                "items": [ids[url] for url in ("https://example.com/a", "https://example.fr/a", "https://example.es/a")],
                "independent": [ids[url] for url in ("https://example.com/a", "https://example.fr/a")],
            }, {
                "title": "Пассажиры спорят о наушниках", "summary": "Пассажиры обсуждают громкий звук в салоне.",
                "angle": "Как попросить выключить звук?", "russian_query": "рейс спор наушники",
                "items": [ids["https://example.org/a"]], "independent": [ids["https://example.org/a"]],
            }])
        return json.dumps({key: [entry["id"] for entry in card["search_results"]
                                 if card["title"] == "Пассажиры спорят о наушниках"] for key, card in data.items()})


class YandexFixture:
    def __init__(self):
        self.queries = []

    def collect(self, query, *, freshness_days):
        self.queries.append((query, freshness_days))
        if "наушники" in query:
            return [Candidate("https://example.ru/1", "Спор о наушниках на том же рейсе"),
                    Candidate("https://example.com/2", "В РФ рассказали о споре на рейсе")]
        return [Candidate("https://example.ru/other", "Спор о багаже на другом рейсе")]


class InternationalNewsTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.google, self.yandex, self.models = NewsFixture(), YandexFixture(), ModelsFixture()
        self.search = InternationalNews(self.google, self.yandex, self.models, self.root / "experts.json")

    def test_telegram_airplane_etiquette_and_deferred_group(self):
        store = EditorialStore(self.root / "bot.sqlite3")
        telegram = FakeTelegram()
        bot = EditorBot(telegram, store, None, {}, [42], TOPIC, international_news=self.search)
        self.addCleanup(bot.close)
        bot.executor.shutdown()
        bot.executor = ImmediateExecutor()
        update = {"update_id": 1, "message": {"chat": {"id": 42, "type": "private"},
                                               "from": {"id": 42}, "text": f"/news {TOPIC}"}}
        bot.handle(update)
        self.assertEqual({call[1] for call in self.google.requests}, {"en", "fr", "es"})
        self.assertTrue(all(window == 180 for _, window in self.yandex.queries))
        self.assertNotIn("https://example.ru/r", [item["url"] for item in self.models.articles])
        self.assertIn("Исключены сюжеты", "\n".join(message[1] for message in telegram.messages))
        card_text = telegram.messages[-1][1]
        self.assertIn("Спор о подлокотниках в самолёте", card_text)
        self.assertIn("после объединения перепечаток — 2", card_text)
        self.assertIn("совпадений в проверенной выдаче не найдено", card_text)
        event, = store.latest()
        store.decide(event["id"], event["stamp"], "deferred")
        store.new_batch(2, "старый поиск", [Candidate("https://example.net/regular", "Общий поиск")])
        self.assertEqual(store.latest()[0]["title"], "Общий поиск")
        bot.handle({**update, "update_id": 3})
        self.assertEqual(store.latest()[0]["id"], event["id"])
        self.assertEqual(len(store.news_card(event["id"]).related), 3)

    def test_popular_and_archive_filter(self):
        result = self.search.collect(TOPIC, "popular")
        self.assertEqual(len(result.cards), 1)
        self.assertEqual(len(self.yandex.queries), 1)
        archive = [{"title": "Другой заголовок", "urls": ["https://example.fr/a?utm_source=test"]}]
        self.assertEqual(self.search.collect(TOPIC, "popular", archive).cards, [])

    def test_ordinary_google_search_translates_filters_and_persists_annotations(self):
        class Search:
            language = "en"

            def collect(self, query):
                self.query = query
                return [Candidate("https://example.ru/r", "Русская новость", annotation="Описание"),
                        Candidate("https://example.com/ru", "Русскоязычная статья", annotation="Описание"),
                        Candidate("https://example.com/r", "Russian publisher in English", annotation="Description"),
                        Candidate("https://example.net/a", "Cabin etiquette", annotation="Advice about shared armrests")]

        class Models:
            def complete(self, role, instruction, data):
                payload = json.loads(data)
                if "language" in payload:
                    return '{"query":"airplane etiquette"}'
                assert [item["url"] for item in payload["results"]] == ["https://example.com/r", "https://example.net/a"]
                assert payload["results"][1]["snippet"] == "Advice about shared armrests"
                return json.dumps([{"id": 1, "title": "Этикет в салоне", "summary": "Советы о том, как делить подлокотник."}])

        google = Search()
        search = ForeignWebSearch(google, Models())
        store = EditorialStore(self.root / "web.sqlite3")
        store.new_batch(1, "old", [Candidate("https://example.ru/old", "Старая новость")])
        old, = store.latest()
        store.decide(old["id"], old["stamp"], "deferred")
        telegram = FakeTelegram()
        bot = EditorBot(telegram, store, None, {"google": search}, [42], TOPIC)
        self.addCleanup(bot.close)
        bot.executor.shutdown()
        bot.executor = ImmediateExecutor()
        self.assertEqual(store.latest(), [])
        update = {"update_id": 2, "message": {"chat": {"id": 42, "type": "private"},
                                               "from": {"id": 42}, "text": f"/search {TOPIC}"}}
        bot.handle(update)
        self.assertEqual(google.query, "airplane etiquette")
        event, = store.latest()
        self.assertEqual(event["url"], "https://example.net/a")
        self.assertIn("Советы о том, как делить подлокотник.", telegram.messages[-1][1])
        self.assertEqual(EditorialStore(self.root / "web.sqlite3").search_annotation(event["id"]),
                         "Советы о том, как делить подлокотник.")
        store.decide(event["id"], event["stamp"], "deferred")
        bot.handle({**update, "update_id": 3})
        self.assertEqual([item["id"] for item in store.latest()], [event["id"]])
        self.assertEqual(store.event(old["id"])["state"], "deferred")

    def test_missing_yandex_evidence_is_not_a_clean_card(self):
        with patch.object(self.yandex, "collect", side_effect=SearchError("Сервис недоступен.")):
            with self.assertRaisesRegex(SearchError, "Яндекс не смог"):
                self.search.collect(TOPIC, "news")

    @patch("editorial_assistant.editorial.news.sleep")
    def test_yandex_rate_limit_retries_once(self, wait):
        with patch.object(self.yandex, "collect", side_effect=[SearchRateLimited(), []]) as lookup:
            self.assertEqual(len(self.search.collect(TOPIC, "popular").cards), 1)
        self.assertEqual(lookup.call_count, 2)
        wait.assert_called_once()

    @patch("editorial_assistant.collectors.experts.api_opener")
    def test_expert_feed_and_russian_card(self, opener):
        published = formatdate(time(), usegmt=True)
        xml = f"""<rss><channel><item><title>Airplane etiquette</title>
            <link>https://example.net/etiquette</link><pubDate>{published}</pubDate>
            </item><item><title>Old guide</title><link>https://example.net/old</link>
            <pubDate>Mon, 01 Jan 2024 01:00:00 GMT</pubDate></item>
            <item><title>Other domain</title><link>https://other.example.org/a</link>
            <pubDate>{published}</pubDate></item></channel></rss>"""
        opener.return_value.open.side_effect = lambda *args, **kwargs: Response(xml.encode())
        self.search.experts_path.write_text('[{"name":"Test Expert","rss":"https://example.net/feed"}]')
        result = self.search.collect(TOPIC, "experts")
        self.assertEqual([card.title for card in result.cards], ["Эксперт о подлокотниках"])
        self.assertEqual([card.source for card in result.cards], ["Test Expert"])
        self.assertEqual(self.google.requests, [])

    @patch("editorial_assistant.collectors.serpapi.api_opener")
    def test_google_news_group_and_freshness(self, opener):
        old = (date.today() - timedelta(days=15)).isoformat()
        body = {"news_results": [{"stories": [
            {"title": "Fresh", "link": "https://example.com/fresh", "source": {"name": "Media"}, "iso_date": TODAY},
            {"title": "Old", "link": "https://example.com/old", "source": {"name": "Media"}, "iso_date": old},
        ]}]}
        opener.return_value.open.return_value = Response(json.dumps(body).encode())
        articles = SerpApiSearch("fixture").news("airplane etiquette", "en", "us", 14)
        self.assertEqual([article.title for article in articles], ["Fresh"])
        request = opener.return_value.open.call_args.args[0]
        self.assertIn("engine=google_news", request.full_url)
        self.assertIn("when%3A14d", request.full_url)
