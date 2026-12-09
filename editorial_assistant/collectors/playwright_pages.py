from pathlib import Path
from urllib.parse import urlsplit


class PageUnavailable(RuntimeError):
    """The editor can provide a permitted public source or an accessible copy."""


class PlaywrightPageLoader:
    def __init__(
        self,
        origins: set[str],
        article_selector: str,
        *,
        session_file: Path | None = None,
        timeout_ms: int = 15_000,
    ):
        self.origins = frozenset(self._origin(origin) for origin in origins)
        if not self.origins or None in self.origins or not article_selector.strip():
            raise ValueError("Нужны разрешённые HTTPS-источники и селектор статьи.")
        self.article_selector = article_selector
        self.session_file = session_file
        self.timeout_ms = timeout_ms

    @staticmethod
    def _origin(url: str) -> tuple[str, int] | None:
        try:
            address = urlsplit(url)
            if address.scheme == "https" and address.hostname and address.username is None:
                return address.hostname, address.port if address.port is not None else 443
        except ValueError:
            pass
        return None

    def load(self, url: str) -> str:
        if self._origin(url) not in self.origins:
            raise PageUnavailable("Источник не настроен для браузерного доступа.")

        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError:
            raise PageUnavailable("Для браузерного доступа требуется Playwright с Chromium.") from None

        def route_request(route):
            if route.request.method not in {"GET", "HEAD"}:
                route.abort()
                return
            if self._origin(route.request.url) not in self.origins:
                route.abort()
                return
            try:
                response = route.fetch(max_redirects=0, timeout=self.timeout_ms)
                try:
                    if 300 <= response.status < 400:
                        route.fulfill(status=403, body="Use the canonical source URL.")
                    else:
                        route.fulfill(response=response)
                finally:
                    response.dispose()
            except Error:
                route.abort()

        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(chromium_sandbox=True)
                try:
                    context = browser.new_context(
                        storage_state=self.session_file,
                        service_workers="block",
                        accept_downloads=False,
                    )
                    context.route("**/*", route_request)
                    context.route_web_socket("**/*", lambda socket: socket.close())
                    page = context.new_page()
                    response = page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
                    if response is None or not response.ok:
                        raise PageUnavailable("Страница недоступна. Проверь адрес и права доступа.")
                    article = page.locator(self.article_selector)
                    article.wait_for(state="visible", timeout=self.timeout_ms)
                    return article.inner_html(timeout=self.timeout_ms)
                finally:
                    browser.close()
        except Error:
            raise PageUnavailable("Статья недоступна в браузере. Нужна проверка редактора.") from None
