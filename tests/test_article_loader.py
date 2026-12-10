import unittest
from unittest.mock import patch

from editorial_assistant.collectors.article import ArticleLoader, ArticleParser, ArticleUnavailable


class ArticleLoaderTest(unittest.TestCase):
    def test_article_extract_excludes_navigation_and_scripts(self):
        parser = ArticleParser()
        parser.feed("<nav>menu</nav><article><h1>Headline</h1><p>Article text</p>"
                    "<script>tracker</script><aside>ads</aside><p>Conclusion</p></article>")
        text = "".join(parser.parts)
        self.assertIn("Article text", text)
        self.assertIn("Conclusion", text)
        self.assertNotIn("tracker", text)
        self.assertNotIn("ads", text)
        self.assertNotIn("menu", text)

    @patch("editorial_assistant.collectors.article.socket.getaddrinfo")
    def test_private_dns_and_localhost_are_rejected(self, lookup):
        lookup.return_value = [(2, 1, 6, "", ("127.0.0.1", 443))]
        with self.assertRaises(ArticleUnavailable):
            ArticleLoader().load("https://example.org/article")
