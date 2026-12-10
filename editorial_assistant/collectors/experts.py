from dataclasses import dataclass
from datetime import date, timedelta
from email.utils import parsedate_to_datetime
import json
from urllib.parse import urlsplit
from urllib.request import Request
from xml.etree import ElementTree

from .base import NewsArticle, article_key
from .yandex import SearchError
from ..models.api import api_opener


@dataclass(frozen=True)
class ExpertFeed:
    name: str
    url: str

    def recent(self, days, proxy=""):
        try:
            request = Request(self.url, headers={"User-Agent": "EditorialAssistant/1.0",
                                                 "Accept": "application/rss+xml, application/xml, text/xml"})
            with api_opener(proxy).open(request, timeout=15) as response:
                body = response.read(1_000_001)
            if len(body) > 1_000_000:
                raise ValueError
            xml = body.decode("utf-8-sig")
            if "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper():
                raise ValueError
            root = ElementTree.fromstring(xml)
            if root.tag != "rss":
                raise ValueError
        except (OSError, ValueError, ElementTree.ParseError):
            raise SearchError("Лента специалиста недоступна.") from None
        today = date.today()
        results = []
        for item in root.findall("./channel/item"):
            url = item.findtext("link", "").strip()
            title = item.findtext("title", "").strip()
            if not title or article_key(url) is None:
                continue
            if urlsplit(url).hostname.removeprefix("www.") != urlsplit(self.url).hostname.removeprefix("www."):
                continue
            try:
                published = parsedate_to_datetime(item.findtext("pubDate", "")).date()
            except (TypeError, ValueError):
                continue
            if today - timedelta(days=days) <= published <= today:
                results.append(NewsArticle(url, title[:320], self.name, published.isoformat()))
        return sorted(results, key=lambda article: article.published_on, reverse=True)[:10]


def load_experts(path):
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(settings, list):
            raise ValueError
        experts = []
        for item in settings:
            name, url = item["name"], item["rss"]
            if not isinstance(name, str) or not name.strip() or not isinstance(url, str):
                raise ValueError
            if not url.startswith("https://") or article_key(url) is None:
                raise ValueError
            experts.append(ExpertFeed(name.strip(), url))
        if len({expert.name for expert in experts}) != len(experts):
            raise ValueError
        return experts
    except (OSError, KeyError, TypeError, ValueError):
        raise SearchError("Проверь файл списка экспертов. Нужен массив записей name и rss с HTTPS-адресами.") from None
