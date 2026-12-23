from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from email.utils import formatdate
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
import json
import unittest
from unittest.mock import patch

from editorial_assistant.collectors.base import Candidate, NewsArticle
from editorial_assistant.collectors.article import ArticleUnavailable
from editorial_assistant.collectors.gdelt import parse_growth
from editorial_assistant.editorial.resonance import ResonanceSearch, growth_points, trends_change
from editorial_assistant.collectors.experts import ExpertFeed
from editorial_assistant.collectors.serpapi import SerpApiSearch
from editorial_assistant.collectors.yandex import SearchError
from editorial_assistant.editorial.news import ForeignWebSearch, InternationalNews
from editorial_assistant.editorial.store import EditorialStore
from editorial_assistant.editorial.schedule import ScheduleSettings
from editorial_assistant.telegram.bot import EditorBot
from test_serpapi import Response
from test_telegram_bot import FakeTelegram, ImmediateExecutor


TOPIC = "этикет в самолёте"
TODAY = datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()


class NewsFixture:
    def __init__(self):
        self.requests = []
        self.web_requests = []

    def news(self, query, language, country, days):
        self.requests.append((query, language, country, days))
        return {
            "en": [NewsArticle("https://example.com/a", "Middle seat armrests", "Air News", TODAY, story_token="coverage"),
                   NewsArticle("https://example.org/a", "Airplane headphones controversy", "Travel News", TODAY),
                   NewsArticle("https://example.ru/r", "Третий случай", "Russian News", TODAY)],
            "fr": [NewsArticle("https://example.fr/a", "Les accoudoirs en avion", "Journal", TODAY),
                   NewsArticle("https://another.fr/a", "Casque en avion", "France News", TODAY)],
            "es": [NewsArticle("https://example.es/a", "Una copia del artículo", "Revista", TODAY)],
        }.get(language, [])

    def web_news(self, query, language, country, days):
        self.web_requests.append((query, language, country, days))
        return []

    def dated_news(self, query, language, country, days):
        return []

    def rising_queries(self, query, days):
        return []

    def full_coverage(self, token, language, country, days):
        assert token == "coverage"
        return []

    def trends(self, query, days):
        return [{"date": TODAY, "values": [{"extracted_value": 42}]}]


class ArticleFixture:
    def load(self, url):
        return f"Verified independent report about the event from {url}. The video had 120,000 views."


class GdeltFixture:
    def article_list(self, query, days):
        return []

    def growth(self, query, now):
        return {"previous": 10, "current": 20, "url": "https://example.net/metric",
                "start": "start", "middle": "middle", "end": "end", "observed_at": now.isoformat()}


class ModelsFixture:
    def __init__(self):
        self.articles = []

    def complete(self, role, instruction, material):
        data = json.loads(material)
        if "editions" in data:
            assert data["topic"] == TOPIC
            return json.dumps([{"direction": f"Direction {i}", "query": f"query {i}",
                                "language": language, "country": country}
                               for i, (language, country) in enumerate(data["editions"])])
        if "sources" in data:
            sources = []
            armrest = "подлокотниках" in data["event"]
            for item in data["sources"]:
                if not item["text"]:
                    continue
                url = item["url"]
                sources.append({"id": item["id"], "kind": "copy" if url == "https://example.es/a" else "reporting",
                                "group": url, "witness": url, "market": "FR" if url.endswith(".fr/a") else "US"})
            metrics = [{"id": sources[0]["id"], "kind": "views", "value": 120000,
                        "quote": "The video had 120,000 views.", "platform": "YouTube"}] if armrest and sources else []
            return json.dumps({"status": "verified", "title": data["event"],
                               "summary": "В салоне вновь обсуждают нормы поведения.",
                               "angle": "Как договориться с другим пассажиром?",
                               "russian_query": "рейс спор подлокотники" if armrest else "рейс спор наушники",
                               "place": "Франция", "event_on": TODAY, "new_on": TODAY, "fresh_ids": [0],
                               "archive_match": False, "value": 25, "quality": "Два самостоятельных репортажа.",
                               "sources": sources, "metrics": metrics})
        if "articles" in data:
            if "event" in data:
                urls = ("https://example.com/a", "https://example.fr/a", "https://example.es/a") if "подлокотниках" in data["event"] else (
                    "https://example.org/a", "https://another.fr/a")
                return json.dumps([item["id"] for url in urls for item in data["articles"] if item["url"] == url])
            self.articles = data["articles"]
            ids = {article["url"]: article["id"] for article in self.articles}
            if data.get("mode") == "experts":
                return json.dumps([{
                    "title": "Эксперт о подлокотниках", "summary": "Автор разбирает спор о месте в самолёте.",
                    "angle": "Как договориться о подлокотнике?", "russian_query": "эксперт подлокотники самолёт",
                    "items": [0], "independent": [0],
                }])
            clusters = []
            for title, urls in (("Спор о подлокотниках в самолёте", (
                    "https://example.com/a", "https://example.fr/a", "https://example.es/a")),
                                ("Пассажиры спорят о наушниках", ("https://example.org/a", "https://another.fr/a"))):
                clusters.append({"title": title, "items": [ids[url] for url in urls if url in ids],
                                 "local_query": "controverse avion", "language": "fr", "country": "fr",
                                 "english_query": "plane controversy", "entity_query": urls[0],
                                 "social_query": "flight controversy views"})
            return json.dumps(clusters)
        return json.dumps({key: [entry["id"] for entry in card["search_results"]
                                 if card["title"] == "Пассажиры спорят о наушниках"] for key, card in data.items()})


class InternationalNewsTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.google, self.models = NewsFixture(), ModelsFixture()
        self.search = InternationalNews(self.google, self.models, self.root / "experts.json",
                                        article_loader=ArticleFixture(), gdelt=GdeltFixture())

    def test_telegram_airplane_etiquette_and_deferred_group(self):
        store = EditorialStore(self.root / "bot.sqlite3")
        telegram = FakeTelegram()
        schedule = ScheduleSettings(self.root / "schedule.json")
        schedule.update(max_search_requests=100)
        bot = EditorBot(telegram, store, None, {}, [42], TOPIC, international_news=self.search, schedule=schedule)
        self.addCleanup(bot.close)
        bot.executor.shutdown()
        bot.executor = ImmediateExecutor()
        update = {"update_id": 1, "message": {"chat": {"id": 42, "type": "private"},
                                               "from": {"id": 42}, "text": f"/news {TOPIC}"}}
        bot.handle(update)
        self.assertEqual({call[1:3] for call in self.google.requests},
                         {("en", "us"), ("en", "gb"), ("fr", "fr"), ("es", "es"), ("ja", "jp")})
        self.assertTrue(all(call[3] == 7 for call in self.google.requests))
        self.assertTrue(self.google.web_requests)
        self.assertNotIn("https://example.ru/r", [item["url"] for item in self.models.articles])
        self.assertNotIn("российские упоминания", "\n".join(message[1] for message in telegram.messages))
        card_text = next(message[1] for message in telegram.messages if "Спор о подлокотниках в самолёте" in message[1] and message[2])
        self.assertIn("Спор о подлокотниках в самолёте", card_text)
        self.assertIn("Изданий с собственным текстом: 2", card_text)
        self.assertIn("Рейтинг: 76.2%", card_text)
        self.assertIn("Выбрать", [button["text"] for row in telegram.messages[-1][2] for button in row])
        self.assertNotIn("Яндекс", card_text)
        event = store.latest()[0]
        store.decide(event["id"], event["stamp"], "deferred")
        store.new_batch(2, "старый поиск", [Candidate("https://example.net/regular", "Общий поиск")])
        self.assertEqual(store.latest()[0]["title"], "Общий поиск")
        bot.handle({**update, "update_id": 3})
        self.assertEqual(store.latest()[0]["id"], event["id"])
        self.assertEqual(len(store.news_card(event["id"]).related), 3)
        batch = store.latest()[0]
        report = EditorialStore(self.root / "bot.sqlite3").news_run(batch["offered_in"])
        self.assertEqual(report["selection"], ["https://example.com/a", "https://example.org/a"])
        self.assertEqual(report["run"]["timezone"], "Europe/Moscow")
        self.assertTrue(any(query["provider"] == "Google News Full Coverage" for query in report["queries"]))

    def test_control_search_normalizes_full_country_names_and_alternate(self):
        search = ResonanceSearch(self.search, ArticleFixture(), GdeltFixture())
        cluster = {"title": "Transport for London", "language": "EN", "country": "United Kingdom",
                   "local_query": "TfL etiquette", "english_query": "TfL etiquette",
                   "entity_query": "TfL Tube", "social_query": "TfL reactions",
                   "alternate_language": "FR", "alternate_country": "France",
                   "alternate_query": "TfL métro règles"}
        record = {}
        with patch.object(search, "model") as model:
            fields = search.prepare_control(cluster, [], record)
            model.assert_not_called()
        search.control_search(fields, [])
        self.assertIn(("TfL etiquette", "en", "gb", 7), self.google.requests)
        self.assertIn(("TfL métro règles", "fr", "fr", 7), self.google.requests)
        self.assertEqual(record["control_queries"], fields)

    def test_control_search_repairs_invalid_country_and_missing_query(self):
        search = ResonanceSearch(self.search, ArticleFixture(), GdeltFixture())
        cluster = {"title": "Metro de Medellín", "language": "es", "country": "South America",
                   "local_query": "Metro Medellín", "english_query": "Medellín metro",
                   "entity_query": "Metro Medellín"}
        fixed = {**cluster, "country": "Colombia", "social_query": "Metro Medellín reacciones"}
        record = {}
        with patch.object(search, "model", return_value=fixed) as model:
            fields = search.prepare_control(cluster, [], record)
            model.assert_called_once()
        self.assertEqual(fields["country"], "co")
        self.assertEqual(set(record["control_initial_errors"]), {"country", "social_query"})
        search.control_search(fields, [])
        self.assertIn(("Metro Medellín", "es", "co", 7), self.google.requests)

    def test_control_search_keeps_invalid_repair_in_reserve(self):
        search = ResonanceSearch(self.search, ArticleFixture(), GdeltFixture())
        cluster = {"title": "Unclear event", "language": "es", "country": "Unknown region",
                   "local_query": "event", "english_query": "event", "entity_query": "event",
                   "social_query": "event reactions"}
        record = {}
        with patch.object(search, "model", return_value=cluster) as model:
            self.assertIsNone(search.prepare_control(cluster, [], record))
            model.assert_called_once()
        self.assertIn("country", record["reason"])
        self.assertFalse(self.google.requests)

    def test_default_budget_reserves_control_search_and_resets_per_run(self):
        for mode in ("news", "popular"):
            self.google.requests.clear()
            self.google.web_requests.clear()
            result = self.search.collect(TOPIC, mode)
            run = result.report["run"]
            self.assertEqual(run["max_search_requests"], 5)
            self.assertEqual(run["search_requests_used"], 5)
            self.assertEqual(len(result.report["queries"]), 5)
            self.assertEqual(len(self.google.requests), 5)
            self.assertEqual(self.google.web_requests, [])
            self.assertTrue(result.cards)
            self.assertTrue(any("Лимит" in e.get("reason", "") for e in result.report["events"]))
            self.assertIn("Запросов: 5/5", result.notices[0])

    def test_budget_counts_failed_calls_and_skips_metrics(self):
        with patch.object(self.google, "news", side_effect=SearchError("unavailable")) as search:
            result = self.search.collect(TOPIC, "news", max_search_requests=3)
        self.assertEqual(search.call_count, 2)
        self.assertEqual(result.report["run"]["search_requests_used"], 2)
        self.assertTrue(all(q["status"] == "unavailable" for q in result.report["queries"]))
        with patch.object(self.google, "news") as search, patch.object(self.models, "complete") as model:
            result = self.search.collect(TOPIC, "news", max_search_requests=0)
        search.assert_not_called()
        model.assert_not_called()
        self.assertEqual(result.report["run"]["search_requests_used"], 0)

    def test_popular_and_archive_filter(self):
        result = self.search.collect(TOPIC, "popular", max_search_requests=100)
        self.assertEqual(len(result.cards), 2)
        self.assertFalse(any(query["provider"] == "Яндекс" for query in result.report["queries"]))
        archive = [{"title": "Другой заголовок", "urls": ["https://example.fr/a?utm_source=test"]}]
        self.assertEqual([card.url for card in self.search.collect(TOPIC, "popular", archive, max_search_requests=100).cards], ["https://example.org/a"])

    def test_common_rating_excludes_missing_metrics_for_every_candidate(self):
        with patch.object(
                self.search.gdelt, "growth", side_effect=[GdeltFixture().growth("", datetime.now(timezone.utc)),
                                                        SearchError("GDELT недоступен")]):
            cards = self.search.collect(TOPIC, "popular", max_search_requests=100).cards
        self.assertEqual(len(cards), 2)
        self.assertEqual([card.resonance["score"]["denominator"] for card in cards], [60, 60])
        self.assertEqual(cards[0].resonance["points"]["interest"], 15)
        self.assertIsNone(cards[1].resonance["points"]["interest"])
        self.assertEqual(cards[0].resonance["score"]["excluded_from_comparison"], ["growth", "interest"])
        self.assertTrue(cards[0].resonance["score"]["preliminary"])

    def test_unavailable_report_is_reserved_even_with_a_copy(self):
        load = ArticleFixture().load
        def inaccessible(url):
            if url == "https://example.fr/a":
                raise ArticleUnavailable("Недоступно")
            return load(url)
        with patch.object(self.search.article_loader, "load", side_effect=inaccessible):
            result = self.search.collect(TOPIC, "news", max_search_requests=100)
        self.assertEqual([card.url for card in result.cards], ["https://example.org/a"])
        first = result.report["events"][0]
        self.assertEqual(first["status"], "reserve")
        self.assertEqual(first["unavailable"], ["https://example.fr/a"])
        self.assertIn("самостоятельных", first["reason"])

    def test_gdelt_requires_complete_comparable_intervals(self):
        start = datetime(2026, 12, 19, tzinfo=timezone.utc)
        middle = start + timedelta(hours=24)
        end = start + timedelta(hours=48)
        points = [{"date": (start + timedelta(hours=hour)).strftime("%Y%m%dT%H%M%SZ"),
                   "value": 1 if hour < 24 else 3} for hour in range(48)]
        raw = {"timeline": [{"series": "Article Count", "data": points}]}
        result = parse_growth(raw, start, middle, end, "https://example.net/metric", end)
        self.assertEqual((result["previous"], result["current"]), (24, 72))
        self.assertEqual(growth_points(result), 20)
        self.assertEqual(growth_points({"previous": 0, "current": 2}), 5)
        points.pop(0)
        with self.assertRaises(SearchError):
            parse_growth(raw, start, middle, end, "https://example.net/metric", end)

    def test_trends_change_requires_regular_complete_points(self):
        points = [{"timestamp": str(hour * 3600), "value": 20 if hour < 24 else 60}
                  for hour in range(48)]
        self.assertEqual(trends_change(points), {"previous": 20, "current": 60})
        points[5]["partial"] = True
        self.assertIsNone(trends_change(points))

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

    def test_news_does_not_depend_on_russian_search(self):
        result = self.search.collect(TOPIC, "news", max_search_requests=100)
        self.assertEqual(len(result.cards), 2)
        self.assertFalse(any(query["provider"] == "Яндекс" for query in result.report["queries"]))

    @patch("editorial_assistant.collectors.experts.api_opener")
    def test_expert_feed_budget_caps_requests(self, opener):
        self.search.experts_path.write_text(json.dumps([
            {"name": f"Expert {i}", "rss": f"https://example{i}.net/feed"} for i in range(8)
        ]))
        opener.return_value.open.side_effect = lambda *args, **kwargs: Response(b"<rss><channel/></rss>")
        result = self.search.collect(TOPIC, "experts")
        self.assertEqual(opener.return_value.open.call_count, 5)
        self.assertIn("5/5", result.notices[0])
        self.search.collect(TOPIC, "experts", max_search_requests=0)
        self.assertEqual(opener.return_value.open.call_count, 5)

    @patch("editorial_assistant.collectors.experts.api_opener")
    def test_expert_feed_and_archive(self, opener):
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
        self.assertEqual(self.search.collect(TOPIC, "experts", [{"title": "Эксперт о подлокотниках", "urls": ["https://example.net/etiquette"]}]).cards, [])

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
