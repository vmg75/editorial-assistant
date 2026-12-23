from datetime import datetime, timedelta, timezone
import json
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request

from .base import NewsArticle
from .yandex import SearchError
from ..models.api import api_opener


ENDPOINT = "https://api.gdeltproject.org/api/v2/doc/doc"


class Gdelt:
    def __init__(self, proxy="", *, max_attempts=2):
        self.proxy = proxy
        self.max_attempts = max_attempts
        self.last_request = None
        self.unavailable = False

    def request_url(self, query, **parameters):
        return ENDPOINT + "?" + urlencode({"query": query, "format": "json", **parameters})

    def request(self, url):
        if self.unavailable:
            raise SearchError("GDELT недоступен в этом запуске.")
        for attempt in range(self.max_attempts):
            if self.last_request is not None:
                sleep(max(0, 5 - (monotonic() - self.last_request)))
            self.last_request = monotonic()
            try:
                with api_opener(self.proxy).open(Request(url), timeout=20) as response:
                    body = response.read(2_000_001)
                result = json.loads(body)
                if len(body) > 2_000_000 or not isinstance(result, dict):
                    raise ValueError
                return result
            except HTTPError as error:
                retry_after = error.headers.get("Retry-After", "") if error.headers else ""
                error.close()
                delay = int(retry_after) if retry_after.isdecimal() else 5
                if error.code == 429 and attempt + 1 < self.max_attempts and delay <= 30:
                    sleep(max(5, delay))
                    continue
                self.unavailable = error.code == 429 or error.code >= 500
                raise SearchError(f"GDELT: HTTP {error.code}.") from None
            except (URLError, OSError):
                self.unavailable = True
                raise SearchError("GDELT не вернул данные.") from None
            except ValueError:
                raise SearchError("GDELT не вернул сопоставимые данные запроса.") from None

    def article_list(self, query, days):
        url = self.request_url(query, mode="artlist", timespan=f"{days}d", maxrecords=50)
        result = self.request(url)
        articles = result.get("articles", [])
        if not isinstance(articles, list):
            raise SearchError("GDELT вернул некорректный список статей.")
        return [NewsArticle(item["url"], item["title"][:320], str(item.get("domain") or "")[:120],
                            source_market=str(item.get("sourcecountry") or "")[:100])
                for item in articles if isinstance(item, dict)
                and isinstance(item.get("url"), str) and isinstance(item.get("title"), str)]

    def growth(self, query, now):
        end = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
        middle = end - timedelta(hours=24)
        start = middle - timedelta(hours=24)
        url = self.request_url(query, mode="timelinevolraw",
                               startdatetime=start.strftime("%Y%m%d%H%M%S"),
                               enddatetime=end.strftime("%Y%m%d%H%M%S"))
        result = self.request(url)
        return parse_growth(result, start, middle, end, url, datetime.now(timezone.utc))


def parse_growth(result, start, middle, end, url, now):
    try:
        series = next(item["data"] for item in result["timeline"]
                      if item["series"].casefold() in {"articles", "article count", "article volume"})
        points = {}
        for entry in series:
            timestamp = datetime.strptime(entry["date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            value = entry["value"]
            if type(value) is not int and not (type(value) is float and value.is_integer()):
                raise ValueError
            if value < 0:
                raise ValueError
            if start <= timestamp < end:
                points[timestamp] = int(value)
        # Require two equally complete 24-hour intervals. An absent bucket is unknown.
        for minutes in (15, 60):
            expected = {start + timedelta(minutes=minutes * index) for index in range(48 * 60 // minutes)}
            if points.keys() == expected:
                return {"previous": sum(value for stamp, value in points.items() if stamp < middle),
                        "current": sum(value for stamp, value in points.items() if stamp >= middle),
                        "start": start.isoformat(), "middle": middle.isoformat(), "end": end.isoformat(),
                        "url": url, "observed_at": now.isoformat()}
    except (KeyError, TypeError, ValueError, StopIteration, AttributeError):
        pass
    raise SearchError("GDELT: неполные или несопоставимые интервалы.")
