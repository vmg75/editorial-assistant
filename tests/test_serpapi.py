import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from editorial_assistant.collectors.serpapi import SerpApiSearch
from editorial_assistant.collectors.yandex import SearchError


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class SerpApiTests(unittest.TestCase):
    @patch("editorial_assistant.collectors.serpapi.api_opener")
    def test_google_results_and_parameters(self, opener):
        opener.return_value.open.return_value = Response(json.dumps({
            "organic_results": [{"link": "https://example.org/article", "title": "News", "snippet": "Résumé"}]
        }).encode())
        items = SerpApiSearch("test-key", language="fr", country="fr").collect("etiquette")
        self.assertEqual([(item.url, item.title) for item in items], [("https://example.org/article", "News")])
        self.assertEqual(items[0].annotation, "Résumé")
        request = opener.return_value.open.call_args.args[0]
        query = parse_qs(urlsplit(request.full_url).query)
        self.assertEqual(query["engine"], ["google"])
        self.assertEqual(query["hl"], ["fr"])
        self.assertEqual(query["gl"], ["fr"])
        self.assertEqual(query["lr"], ["lang_fr"])
        self.assertIn("cdr:1", query["tbs"][0])

    def test_google_russian_locale_uses_foreign_default(self):
        search = SerpApiSearch("key", language="ru", country="ru")
        self.assertEqual((search.language, search.country), ("en", "us"))

    @patch("editorial_assistant.collectors.serpapi.api_opener")
    def test_alternative_search_can_find_older_original(self, opener):
        opener.return_value.open.return_value = Response(b'{"organic_results":[]}')
        SerpApiSearch("test-key").collect("unique quote", freshness_days=None)
        request = opener.return_value.open.call_args.args[0]
        self.assertNotIn("tbs", parse_qs(urlsplit(request.full_url).query))

    @patch("editorial_assistant.collectors.serpapi.api_opener")
    def test_error_hides_request_url_and_key(self, opener):
        opener.return_value.open.side_effect = HTTPError("https://example/?api_key=secret", 401, "", {}, None)
        with self.assertRaises(SearchError) as raised:
            SerpApiSearch("secret").collect("query")
        self.assertNotIn("secret", str(raised.exception))
        self.assertIn("401", str(raised.exception))

    @patch("editorial_assistant.collectors.serpapi.api_opener")
    def test_api_error_is_not_empty_result(self, opener):
        opener.return_value.open.return_value = Response(b'{"error":"account limit"}')
        with self.assertRaises(SearchError):
            SerpApiSearch("key").collect("query")


if __name__ == "__main__":
    unittest.main()
