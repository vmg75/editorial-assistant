from datetime import date, timedelta
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request

from .base import Candidate
from .yandex import SearchError
from ..models.api import api_opener


class SerpApiSearch:
    def __init__(self, api_key: str, *, language: str = "en", country: str = "us", proxy: str = ""):
        self.api_key = api_key
        self.language = language
        self.country = country
        self.proxy = proxy

    def collect(self, query: str) -> list[Candidate]:
        today = date.today()
        since = today - timedelta(days=14)
        parameters = {
            "engine": "google", "q": query, "api_key": self.api_key,
            "hl": self.language, "gl": self.country,
            "tbs": f"cdr:1,cd_min:{since:%m/%d/%Y},cd_max:{today:%m/%d/%Y}",
            "num": 20,
        }
        request = Request("https://serpapi.com/search.json?" + urlencode(parameters))
        try:
            with api_opener(self.proxy).open(request, timeout=30) as response:
                body = response.read(2_000_001)
            if len(body) > 2_000_000:
                raise SearchError("Ответ SerpApi слишком большой.")
            result = json.loads(body)
            if not isinstance(result, dict) or result.get("error"):
                raise SearchError("SerpApi не выполнил поиск. Проверь доступ и лимит запросов.")
            items = result.get("organic_results", [])
            if not isinstance(items, list):
                raise ValueError
            return [Candidate(item["link"], item.get("title", "")) for item in items
                    if isinstance(item, dict) and isinstance(item.get("link"), str)
                    and isinstance(item.get("title", ""), str)]
        except HTTPError as error:
            raise SearchError(f"SerpApi вернул HTTP {error.code}.") from None
        except (URLError, TimeoutError, OSError, TypeError, ValueError):
            raise SearchError("Поиск SerpApi не завершился. Попробуй ещё раз.") from None
