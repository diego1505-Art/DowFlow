"""The Pirate Bay (apibay) provider.

``apibay.org/q.php`` is the public JSON mirror of the TPB search: no key, no
account and no container, so this provider works even when Docker is not
installed (the local stack stays optional).  It answers with 100 rows per
query, magnets included, which is what fills the "100 flux" target.

The endpoint has no IMDb search, so the query is always title based; for an
episode the ``SxxEyy`` token is appended, which is how those releases are
named.
"""

from __future__ import annotations

import re
from typing import Any

from ..streams import build_stream
from .base import Provider, SearchQuery, pick

# The endpoint answers a single "No results returned" row with this hash.
_EMPTY_HASH = "0" * 40
_STOPWORDS = frozenset({"the", "and", "of", "les", "des", "une", "und", "der", "das", "los"})
_WORD = re.compile(r"[0-9a-z]+")
def _matches_title(lowered_name: str, words: tuple[str, ...]) -> bool:
    """Keep releases whose name carries the title words, in order.

    TPB matches words in any order, so "The Bad Guys Breaking In" answers a
    "Breaking Bad" search.  Ordered containment removes that noise while
    tolerating the dots and the "of the" that release names insert.
    """
    if not words:
        return True
    position = 0
    for word in words:
        found = lowered_name.find(word, position)
        if found < 0:
            return False
        position = found + len(word)
    if len(words) == 1:
        # A one-word title ("Friends", "Up") is the most ambiguous case: keep
        # it only when the release actually starts with it (or "the <word>").
        head = lowered_name.lstrip("[({_- ")
        word = words[0]
        return head.startswith(word) or head.startswith("the " + word) or "the." + word in head
    return True


def _rows(payload: Any) -> list[dict]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in ("results", "torrents", "data", "items"):
            value = payload.get(key)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
    return []


class ApibayProvider(Provider):
    name = "apibay"
    label = "The Pirate Bay"
    # Public tracker: title keyed, so it can feed both pools.
    pools = ("wa", "loo")

    def search(self, query: SearchQuery) -> list[dict]:
        if not self.enabled:
            return []
        terms = self._terms(query)
        if not terms:
            # Nothing to search without a title: the endpoint needs words.
            self.last_count = 0
            return []
        words = self._title_words(query.title)
        streams = self._collect(terms, words)
        if not streams and query.season is None and query.year:
            # A year in the query can be too restrictive on old releases.
            streams = self._collect((query.title or "").strip(), words)
        self.last_count = len(streams)
        return streams

    @staticmethod
    def _title_words(title: str) -> tuple[str, ...]:
        """Words that a release name must contain to belong to this title."""
        words = [word for word in _WORD.findall((title or "").lower()) if len(word) > 1]
        return tuple(word for word in words if word not in _STOPWORDS)

    # ── helpers ─────────────────────────────────────────────────────────────

    @staticmethod
    def _terms(query: SearchQuery) -> str:
        title = (query.title or "").strip()
        if not title:
            return ""
        words = [title]
        if query.season and query.episode:
            words.append(f"S{int(query.season):02d}E{int(query.episode):02d}")
        elif (query.year or "").strip():
            words.append(query.year.strip())
        return " ".join(part for part in words if part)

    def _collect(self, terms: str, words: tuple[str, ...] = ()) -> list[dict]:
        if not terms:
            return []
        episode = re.search(r"S(\d{2})E(\d{2})", terms.upper())
        payload = self._request(self._search_url("/q.php", {"q": terms}))
        streams: list[dict] = []
        for row in _rows(payload):
            info_hash = str(pick(row, "infoHash", "info_hash", "hash") or "").strip().lower()
            if not info_hash or info_hash == _EMPTY_HASH or set(info_hash) == {"0"}:
                continue
            name = str(pick(row, "name", "title", "filename") or "")
            if not name or name.strip().lower() == "no results returned":
                continue
            # TPB matches loosely ("The Bad Guys Breaking In" for Breaking Bad):
            # keep only the releases that really carry the title and the episode.
            lowered = name.lower()
            if not _matches_title(lowered, words):
                continue
            if episode and episode.group(0) not in name.upper():
                continue
            stream = build_stream(
                provider=self.name,
                provider_label=self.label,
                title=name,
                info_hash=info_hash,
                size=pick(row, "size", "length", "bytes"),
                seeders=pick(row, "seeders", "seeds", "seed"),
            )
            if stream is not None:
                streams.append(stream)
        return streams
