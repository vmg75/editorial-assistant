import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .base import ModelError


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ChatAPI:
    def __init__(self, endpoint: str, api_key_env: str, timeout: int = 120):
        target = urlsplit(endpoint)
        if target.scheme != "https" or not target.hostname or target.username is not None:
            raise ValueError("Для API модели нужен HTTPS-адрес без учётных данных.")
        if not api_key_env.isidentifier():
            raise ValueError("Укажи имя переменной окружения для ключа API.")
        self.endpoint = endpoint
        self.api_key_env = api_key_env
        self.timeout = timeout

    def _post(self, endpoint: str, payload: dict, *, response_limit: int) -> dict:
        key = os.environ.get(self.api_key_env)
        if not key:
            raise ModelError(f"Для вызова API требуется переменная {self.api_key_env}.")
        request = Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
            method="POST",
        )
        try:
            with build_opener(NoRedirect()).open(request, timeout=self.timeout) as response:
                body = response.read(response_limit + 1)
            if len(body) > response_limit:
                raise ModelError("Ответ API превысил допустимый размер.")
            result = json.loads(body)
        except HTTPError as error:
            raise ModelError(f"API модели вернул HTTP {error.code}.") from None
        except (URLError, TimeoutError, ValueError):
            raise ModelError("API модели недоступен или прислал некорректный ответ.") from None
        if not isinstance(result, dict):
            raise ModelError("API модели прислал некорректный ответ.")
        return result

    def complete(self, model: str, instruction: str, material: str) -> str:
        result = self._post(
            self.endpoint,
            {
                "model": model,
                "messages": [
                    {"role": "system", "content": instruction},
                    {"role": "user", "content": material},
                ],
            },
            response_limit=1_000_000,
        )
        try:
            text = result["choices"][0]["message"]["content"]
        except (KeyError, TypeError, IndexError):
            raise ModelError("API не вернул текст.") from None
        if not isinstance(text, str) or not text.strip():
            raise ModelError("API не вернул текст.")
        return text
