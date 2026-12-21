import base64
import binascii
from datetime import date, timedelta
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
from xml.etree import ElementTree

from .base import Candidate
from ..models.api import NoRedirect


class SearchError(RuntimeError):
    pass


class SearchRateLimited(SearchError):
    pass


class YandexSearch:
    def __init__(self, api_key: str, folder_id: str, freshness_days: int = 14):
        self.api_key = api_key
        self.folder_id = folder_id
        self.freshness_days = freshness_days

    def collect(self, query: str, *, freshness_days: int | None = None) -> list[Candidate]:
        since = date.today() - timedelta(days=self.freshness_days if freshness_days is None else freshness_days)
        request = Request(
            "https://searchapi.api.cloud.yandex.net/v2/web/search",
            data=json.dumps({
                "folderId": self.folder_id,
                "query": {
                    "searchType": "SEARCH_TYPE_RU",
                    "queryText": f"{query} date:>={since:%Y%m%d}",
                },
                "groupSpec": {"groupMode": "GROUP_MODE_FLAT", "groupsOnPage": "20"},
                "responseFormat": "FORMAT_XML",
            }).encode(),
            headers={"Authorization": f"Api-Key {self.api_key}", "Content-Type": "application/json"},
        )
        try:
            with build_opener(NoRedirect()).open(request, timeout=25) as response:
                body = response.read(2_000_001)
            if len(body) > 2_000_000:
                raise SearchError("Ответ поисковика слишком большой.")
            xml = base64.b64decode(json.loads(body)["rawData"], validate=True)
            if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
                raise SearchError("Поисковик прислал неподдерживаемый XML.")
            root = ElementTree.fromstring(xml)
        except HTTPError as error:
            if error.code == 429:
                raise SearchRateLimited("Поисковик вернул HTTP 429.") from None
            raise SearchError(f"Поисковик вернул HTTP {error.code}.") from None
        except (URLError, TimeoutError, KeyError, TypeError, ValueError, binascii.Error, ElementTree.ParseError):
            raise SearchError("Поиск не завершился. Попробуй запустить его ещё раз.") from None
        error = root.find(".//error")
        if error is not None and error.get("code") != "15":
            raise SearchError("Поисковик вернул ошибку запроса.")
        return [
            Candidate(doc.findtext("url", "").strip(), "".join(title.itertext()).strip(),
                      annotation=" ".join("".join(passage.itertext()).strip()
                                          for passage in doc.findall(".//passage"))[:500])
            for doc in root.findall(".//doc")
            if (title := doc.find("title")) is not None
        ]
