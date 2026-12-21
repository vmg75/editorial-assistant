import json
import unittest

from editorial_assistant.collectors.article import ArticleUnavailable
from editorial_assistant.collectors.base import Candidate
from editorial_assistant.editorial.source import AlternativeSources


class GoogleFixture:
    language = "en"

    def __init__(self):
        self.queries = []

    def collect(self, query, *, freshness_days):
        self.queries.append((query, freshness_days))
        return [Candidate("https://example.ru/source", "Российская статья"),
                Candidate("https://m.facebook.com/post", "Same platform"),
                Candidate("https://example.org/similar", "Similar event"),
                Candidate("https://example.net/real", "Actual event")]


class ModelsFixture:
    def __init__(self):
        self.checked = []

    def complete(self, task, instruction, data):
        payload = json.loads(data)
        if "language" in payload:
            return '{"queries":["exact quote and publisher"]}'
        if "results" in payload:
            assert [row["url"] for row in payload["results"]] == ["https://example.org/similar", "https://example.net/real"]
            return "[0, 1]"
        self.checked.append(payload["candidate"]["url"])
        return json.dumps({"match": payload["article_text"] == "Actual article text", "reason": "Совпадает цитата"})


class LoaderFixture:
    def load(self, url):
        if url == "https://example.com/blocked":
            raise ArticleUnavailable("Нет текста")
        if url == "https://example.org/similar":
            return "Similar article about a different event"
        return "Actual article text"


class AlternativeSourcesTest(unittest.TestCase):
    def test_fallback_checks_loaded_text_not_only_search_snippet(self):
        google, models = GoogleFixture(), ModelsFixture()
        resolver = AlternativeSources(google, None, models)
        source = {"title": "A specific quote", "url": "https://www.facebook.com/post"}
        result = resolver.find(source, "Original annotation", ("https://example.com/blocked",),
                               foreign_only=True, loader=LoaderFixture())
        self.assertEqual(result.candidate.url, "https://example.net/real")
        self.assertEqual(result.excerpt, "Actual article text")
        self.assertEqual(models.checked, ["https://example.org/similar", "https://example.net/real"])
        self.assertEqual(google.queries, [("exact quote and publisher -site:facebook.com", None)])
