from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


@dataclass(frozen=True)
class Candidate:
    url: str
    title: str = ""
    annotation: str = field(default="", kw_only=True)


@dataclass(frozen=True)
class NewsArticle(Candidate):
    source: str = ""
    published_on: str = ""
    excerpt: str = ""
    story_token: str = ""
    source_market: str = ""


@dataclass(frozen=True)
class NewsCard(Candidate):
    summary: str = ""
    angle: str = ""
    published_on: str = ""
    source: str = ""
    sources: tuple[str, ...] = ()
    related: tuple[str, ...] = ()
    russian_mentions: tuple[str, ...] = ()
    checked_on: str = ""
    resonance: dict = field(default_factory=dict)


class Collector(Protocol):
    def collect(self, query: str) -> Iterable[Candidate]: ...


class PageLoader(Protocol):
    def load(self, url: str) -> str: ...


def collect_candidates(
    collectors: Mapping[str, Collector], enabled: Sequence[str], query: str
) -> list[Candidate]:
    """Keep the first candidate for a URL, without invoking a model."""
    candidates: dict[str, Candidate] = {}
    for name in enabled:
        for candidate in collectors[name].collect(query):
            key = article_key(candidate.url)
            if key is not None:
                candidates.setdefault(key, candidate)
    return list(candidates.values())


def article_key(url: str) -> str | None:
    try:
        address = urlsplit(url)
        port = address.port
    except ValueError:
        return None
    if address.scheme not in {"https", "http"} or not address.hostname:
        return None
    if address.username is not None or address.password is not None:
        return None
    host = address.hostname
    if ":" in host:
        host = f"[{host}]"
    default_port = 443 if address.scheme == "https" else 80
    if port is not None and port != default_port:
        host = f"{host}:{port}"
    parameters = [
        (name, value)
        for name, value in parse_qsl(address.query, keep_blank_values=True)
        if not name.lower().startswith("utm_")
    ]
    return urlunsplit(
        (address.scheme, host, address.path or "/", urlencode(parameters), "")
    )
