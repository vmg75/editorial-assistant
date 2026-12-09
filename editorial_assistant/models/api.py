import json
import os
import socket
from http.client import HTTPSConnection
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

from .base import ModelError


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SocksHTTPSConnection(HTTPSConnection):
    def __init__(self, host, *, proxy, **kwargs):
        super().__init__(host, **kwargs)
        self.proxy = proxy

    def connect(self):
        address = self.host.encode("idna")
        if len(address) > 255:
            raise OSError("Слишком длинное имя сервера модели.")
        sock = socket.create_connection(self.proxy, self.timeout)
        try:
            def receive(size):
                data = b""
                while len(data) < size:
                    chunk = sock.recv(size - len(data))
                    if not chunk:
                        raise OSError("SOCKS-прокси закрыл соединение.")
                    data += chunk
                return data

            sock.sendall(b"\x05\x01\x00")
            if receive(2) != b"\x05\x00":
                raise OSError("SOCKS-прокси отклонил соединение.")
            sock.sendall(b"\x05\x01\x00\x03" + bytes([len(address)]) + address + self.port.to_bytes(2, "big"))
            header = receive(4)
            if header[:3] != b"\x05\x00\x00":
                raise OSError("SOCKS-прокси не подключился к серверу модели.")
            lengths = {1: 4, 4: 16}
            length = receive(1)[0] if header[3] == 3 else lengths.get(header[3])
            if length is None:
                raise OSError("Некорректный ответ SOCKS-прокси.")
            receive(length + 2)
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


class SocksHTTPSHandler(HTTPSHandler):
    def __init__(self, proxy):
        super().__init__()
        self.proxy = proxy

    def https_open(self, request):
        def connection(host, **kwargs):
            return SocksHTTPSConnection(host, proxy=self.proxy, **kwargs)
        return self.do_open(connection, request)


def api_opener(proxy):
    handlers = [NoRedirect()]
    if proxy:
        parsed = urlsplit(proxy)
        if (parsed.scheme != "socks5h" or not parsed.hostname or not parsed.port
                or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment):
            raise ValueError("Некорректный адрес SOCKS-прокси.")
        handlers.extend([ProxyHandler({}), SocksHTTPSHandler((parsed.hostname, parsed.port))])
    return build_opener(*handlers)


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
            proxy = os.environ.get("EDITORIAL_LLM_SOCKS_PROXY", "")
            with api_opener(proxy).open(request, timeout=self.timeout) as response:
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
