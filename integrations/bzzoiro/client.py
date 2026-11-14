"""Small, bounded client for the documented Bzzoiro v2 API."""
from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterator

import requests


class BzzoiroError(RuntimeError):
    pass


class MissingCredential(BzzoiroError):
    pass


class RateLimited(BzzoiroError):
    def __init__(self, retry_after: float):
        super().__init__(f"Bzzoiro rate limited; retry after {retry_after:g}s")
        self.retry_after = retry_after


@dataclass(frozen=True)
class Response:
    data: Any
    status: int
    headers: dict[str, str]


class BzzoiroClient:
    base_url = "https://sports.bzzoiro.com/api/v2/"

    def __init__(self, *, token: str | None = None, timeout: float = 30, retries: int = 2,
                 session=None, sleep: Callable[[float], None] = time.sleep):
        self.token = token if token is not None else os.environ.get("BZZOIRO_API_KEY")
        if not self.token or not self.token.strip():
            raise MissingCredential("BZZOIRO_API_KEY is not set")
        self.timeout, self.retries = timeout, max(0, retries)
        self.session, self.sleep = session or requests.Session(), sleep
        self.request_count = 0

    def get(self, path: str, params: dict | None = None) -> Response:
        url = self.base_url + path.lstrip("/")
        headers = {"Authorization": "Token " + self.token, "Accept": "application/json"}
        for attempt in range(self.retries + 1):
            try:
                self.request_count += 1
                response = self.session.get(url, params=params, headers=headers, timeout=self.timeout)
            except requests.RequestException as exc:
                if attempt < self.retries:
                    self.sleep(min(2 ** attempt, 4)); continue
                raise BzzoiroError("Transport failure: " + type(exc).__name__) from exc
            retry_after = float(response.headers.get("Retry-After", "1") or 1)
            if response.status_code == 429:
                if attempt < self.retries and retry_after <= 30:
                    self.sleep(max(retry_after, 0)); continue
                raise RateLimited(retry_after)
            if response.status_code >= 500 and attempt < self.retries:
                self.sleep(min(2 ** attempt, 4)); continue
            if not response.ok:
                raise BzzoiroError(f"HTTP {response.status_code} for {path}")
            try:
                data = response.json()
            except ValueError as exc:
                raise BzzoiroError(f"Invalid JSON for {path}") from exc
            return Response(data, response.status_code, dict(response.headers))
        raise AssertionError("unreachable")

    def pages(self, path: str, params: dict | None = None, *, page_size: int = 200) -> Iterator[Response]:
        offset, params = 0, dict(params or {})
        while True:
            query = {**params, "limit": min(page_size, 200), "offset": offset}
            response = self.get(path, query)
            yield response
            data = response.data
            rows = data.get("results", []) if isinstance(data, dict) else data
            if not isinstance(rows, list):
                raise BzzoiroError(f"Unexpected pagination schema for {path}")
            if len(rows) < query["limit"] or (isinstance(data, dict) and not data.get("next") and offset + len(rows) >= int(data.get("count", 0))):
                break
            offset += len(rows)

    def all(self, path: str, params: dict | None = None) -> list[dict]:
        rows: list[dict] = []
        for response in self.pages(path, params):
            data = response.data
            rows.extend(data.get("results", data) if isinstance(data, dict) else data)
        return rows

    def discover_premier_league(self, season_start: int) -> tuple[dict, dict]:
        leagues = self.all("leagues/", {"country": "England"})
        candidates = [x for x in leagues if str(x.get("name", "")).casefold() == "premier league" and not x.get("is_women")]
        if len(candidates) != 1:
            raise BzzoiroError(f"Expected one English Premier League, found {len(candidates)}")
        league = candidates[0]
        season_doc = self.get(f"leagues/{league['id']}/seasons/").data
        seasons = season_doc.get("seasons", season_doc.get("results", season_doc)) if isinstance(season_doc, dict) else season_doc
        if not isinstance(seasons, list):
            raise BzzoiroError("Unexpected season discovery schema")
        candidates = [x for x in seasons if x.get("year") == season_start or str(season_start) in str(x.get("name", ""))]
        if not candidates:
            raise BzzoiroError(f"No season beginning {season_start}")
        season = next((x for x in candidates if x.get("is_current")), candidates[-1])
        return league, season
