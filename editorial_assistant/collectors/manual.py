from collections.abc import Iterable

from .base import Candidate


class ManualCollector:
    def __init__(self, candidates: Iterable[Candidate]):
        self.candidates = tuple(candidates)

    def collect(self, query: str) -> Iterable[Candidate]:
        return self.candidates
