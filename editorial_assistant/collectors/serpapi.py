from datetime import date, datetime, timedelta
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request
from zoneinfo import ZoneInfo

from .base import Candidate, NewsArticle
from .yandex import SearchError
from ..models.api import api_opener


class SerpApiSearch:
    def __init__(self, api_key: str, *, language: str = "en", country: str = "us", proxy: str = ""):
        self.api_key = api_key
        self.language = "en" if language.lower().split("-")[0] == "ru" else language.lower()
        self.country = "us" if country.lower() == "ru" else country.lower()
        self.proxy = proxy

    def collect(self, query: str, *, freshness_days: int | None = 14) -> list[Candidate]:
        today = date.today()
        parameters = {
            "engine": "google", "q": query, "api_key": self.api_key,
            "hl": self.language, "gl": self.country,
            "lr": f"lang_{self.language.split('-')[0]}",
            "num": 20,
        }
        if freshness_days is not None:
            since = today - timedelta(days=freshness_days)
            parameters["tbs"] = f"cdr:1,cd_min:{since:%m/%d/%Y},cd_max:{today:%m/%d/%Y}"
        items = self._results(parameters, "organic_results")
        return [Candidate(item["link"], item.get("title", ""),
                          annotation=item.get("snippet", "")[:500] if isinstance(item.get("snippet"), str) else "") for item in items
                if isinstance(item.get("link"), str) and isinstance(item.get("title", ""), str)]

    def news(self, query: str, language: str, country: str, days: int) -> list[NewsArticle]:
        return self._news_articles(self._results({
            "engine": "google_news", "q": f"{query} when:{days}d", "api_key": self.api_key,
            "hl": language, "gl": country,
        }, "news_results"), days)

    def full_coverage(self, story_token, language, country, days):
        return self._news_articles(self._results({
            "engine": "google_news", "story_token": story_token, "so": "1",
            "api_key": self.api_key, "hl": language, "gl": country,
        }, "news_results"), days)

    @staticmethod
    def _news_articles(items, days):
        today = datetime.now(ZoneInfo("Europe/Moscow")).date()
        limit = today - timedelta(days=days - 1)
        articles = []
        for item in items:
            entries = [item, item.get("highlight")]
            stories = item.get("stories")
            if isinstance(stories, list):
                entries.extend(stories)
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                url, title = entry.get("link"), entry.get("title")
                source = entry.get("source")
                source = source.get("name") if isinstance(source, dict) else source
                if not all(isinstance(value, str) and value.strip() for value in (url, title, source)):
                    continue
                try:
                    timestamp = datetime.fromisoformat(entry.get("iso_date", "").replace("Z", "+00:00"))
                    published = (timestamp.astimezone(ZoneInfo("Europe/Moscow")) if timestamp.tzinfo
                                 else timestamp).date()
                except (AttributeError, ValueError):
                    continue
                if limit <= published <= today:
                    excerpt = entry.get("snippet", "")
                    token = item.get("story_token", "")
                    articles.append(NewsArticle(url, title[:320], source[:120], published.isoformat(),
                                                excerpt[:600] if isinstance(excerpt, str) else "",
                                                token if isinstance(token, str) else ""))
        return articles[:20]

    def web_news(self, query, language, country, days):
        return self._web_articles(query, language, country, days, by_date=False)

    def dated_news(self, query, language, country, days):
        return self._web_articles(query, language, country, days, by_date=True)

    def _web_articles(self, query, language, country, days, *, by_date):
        today = datetime.now(ZoneInfo("Europe/Moscow")).date()
        parameters = {
            "engine": "google", "q": query, "api_key": self.api_key, "hl": language,
            "gl": country, "lr": f"lang_{language}", "num": 20,
        }
        if days is not None:
            since = today - timedelta(days=days - 1)
            parameters["tbs"] = f"cdr:1,cd_min:{since:%m/%d/%Y},cd_max:{today:%m/%d/%Y}"
        if by_date:
            parameters["tbm"] = "nws"
            parameters["tbs"] = parameters.get("tbs", "") + ",sbd:1"
        return [NewsArticle(item["link"], item["title"][:320], source=str(item.get("source") or "")[:120],
                            excerpt=str(item.get("snippet") or "")[:600])
                for item in self._results(parameters, "news_results" if by_date else "organic_results")
                if isinstance(item.get("link"), str) and isinstance(item.get("title"), str)]

    def trends(self, query, days):
        data = self._request({
            "engine": "google_trends", "q": query, "data_type": "TIMESERIES",
            "date": f"now {days}-d", "tz": -180, "api_key": self.api_key,
        })
        series = data.get("interest_over_time", {})
        points = series.get("timeline_data", []) if isinstance(series, dict) else []
        if not isinstance(points, list):
            raise SearchError("Google Trends вернул некорректный ряд.")
        return points

    def rising_queries(self, query, days):
        result = self._request({
            "engine": "google_trends", "q": query, "data_type": "RELATED_QUERIES",
            "date": f"now {days}-d", "tz": -180, "api_key": self.api_key,
        }).get("related_queries", {})
        rising = result.get("rising", []) if isinstance(result, dict) else []
        if not isinstance(rising, list):
            raise SearchError("Google Trends вернул некорректный список запросов.")
        return [item["query"][:220] for item in rising if isinstance(item, dict) and isinstance(item.get("query"), str)][:2]

    def _results(self, parameters, field):
        result = self._request(parameters)
        items = result.get(field, [])
        if not isinstance(items, list):
            raise SearchError("SerpApi вернул некорректную выдачу.")
        return [item for item in items if isinstance(item, dict)]

    def _request(self, parameters):
        request = Request("https://serpapi.com/search.json?" + urlencode(parameters))
        try:
            with api_opener(self.proxy).open(request, timeout=30) as response:
                body = response.read(2_000_001)
            if len(body) > 2_000_000:
                raise SearchError("Ответ SerpApi слишком большой.")
            result = json.loads(body)
            if (parameters.get("engine") == "google_news" and isinstance(result, dict)
                    and result.get("error") == "Google News hasn't returned any results for this query."):
                return {}
            if not isinstance(result, dict) or result.get("error"):
                raise SearchError("SerpApi не выполнил поиск. Проверь доступ и лимит запросов.")
            return result
        except HTTPError as error:
            raise SearchError(f"SerpApi вернул HTTP {error.code}.") from None
        except (URLError, TimeoutError, OSError, TypeError, ValueError):
            raise SearchError("Поиск SerpApi не завершился. Попробуй ещё раз.") from None
