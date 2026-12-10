import ipaddress
import socket
import ssl
from html.parser import HTMLParser
from http.client import HTTPConnection, HTTPSConnection
from urllib.parse import urljoin, urlsplit


class ArticleUnavailable(ValueError):
    pass


class ArticleParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.ignored = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"article", "main"} and not self.depth:
            self.depth = 1
        elif self.depth:
            if tag in {"article", "main"}:
                self.depth += 1
            if tag in {"script", "style", "nav", "footer", "aside", "form"}:
                self.ignored += 1
            if tag in {"p", "h1", "h2", "h3", "li", "br"}:
                self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.depth:
            if tag in {"script", "style", "nav", "footer", "aside", "form"} and self.ignored:
                self.ignored -= 1
            if tag in {"article", "main"}:
                self.depth -= 1

    def handle_data(self, data):
        if self.depth and not self.ignored:
            self.parts.append(data)


class ArticleLoader:
    def load(self, url):
        for _ in range(5):
            try:
                target = urlsplit(url)
                if (target.scheme not in {"http", "https"} or not target.hostname or target.username
                        or target.password or target.port not in (None, 80, 443)):
                    raise ArticleUnavailable("Адрес источника недопустим.")
                addresses = socket.getaddrinfo(target.hostname, target.port or (443 if target.scheme == "https" else 80),
                                               type=socket.SOCK_STREAM)
                if not addresses or any(not ipaddress.ip_address(entry[4][0]).is_global for entry in addresses):
                    raise ArticleUnavailable("Адрес источника недоступен для загрузки.")
                ip = addresses[0][4][0]
                port = target.port or (443 if target.scheme == "https" else 80)
                connection = (HTTPSConnection if target.scheme == "https" else HTTPConnection)(target.hostname, port, timeout=20)
                sock = socket.create_connection((ip, port), timeout=20)
                connection.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=target.hostname) if target.scheme == "https" else sock
                path = target.path or "/"
                if target.query:
                    path += "?" + target.query
                try:
                    connection.request("GET", path, headers={"User-Agent": "EditorialAssistant/1.0", "Accept": "text/html"})
                    response = connection.getresponse()
                    if response.status in {301, 302, 303, 307, 308}:
                        location = response.getheader("Location")
                        if not location:
                            raise ArticleUnavailable("Источник перенаправляет без адреса.")
                        url = urljoin(url, location)
                        continue
                    if response.status != 200 or response.headers.get_content_type() not in {"text/html", "application/xhtml+xml"}:
                        raise ArticleUnavailable("Страница источника недоступна или имеет неподдерживаемый формат.")
                    body = response.read(2_000_001)
                    if len(body) > 2_000_000:
                        raise ArticleUnavailable("Страница источника слишком большая.")
                    charset = response.headers.get_content_charset() or "utf-8"
                finally:
                    connection.close()
                parser = ArticleParser()
                parser.feed(body.decode(charset, errors="replace"))
                text = "\n".join(line.strip() for line in "".join(parser.parts).splitlines() if line.strip())
                if len(text) < 200:
                    raise ArticleUnavailable("Не удалось извлечь текст статьи. Добавь факты вручную или укажи другой источник.")
                if len(text) > 100_000:
                    raise ArticleUnavailable("Текст статьи слишком длинный для обработки.")
                return text
            except (OSError, LookupError, UnicodeError, ValueError) as error:
                if isinstance(error, ArticleUnavailable):
                    raise
                raise ArticleUnavailable("Не удалось загрузить статью. Попробуй ещё раз или добавь факты вручную.") from None
        raise ArticleUnavailable("Слишком много перенаправлений источника.")
