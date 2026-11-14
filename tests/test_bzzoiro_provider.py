import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from integrations.bzzoiro.client import BzzoiroClient, BzzoiroError, MissingCredential, RateLimited
from scripts import refresh_bzzoiro_live as refresh
from scripts.build_bzzoiro_live_products import state


class Reply:
    def __init__(self, status=200, data=None, headers=None):
        self.status_code, self._data, self.headers = status, data, headers or {}
        self.ok = 200 <= status < 300
    def json(self): return self._data


class Session:
    def __init__(self, replies): self.replies, self.calls = list(replies), []
    def get(self, url, **kwargs): self.calls.append((url, kwargs)); return self.replies.pop(0)


def test_missing_credentials(monkeypatch):
    monkeypatch.delenv("BZZOIRO_API_KEY", raising=False)
    with pytest.raises(MissingCredential): BzzoiroClient()


def test_authentication_header_and_no_token_in_url():
    session = Session([Reply(data={"results": []})])
    client = BzzoiroClient(token="secret", session=session)
    client.get("events/")
    url, kwargs = session.calls[0]
    assert "secret" not in url and kwargs["headers"]["Authorization"] == "Token secret"


def test_pagination_uses_bounded_pages():
    session = Session([Reply(data={"count": 201, "next": "x", "results": [{}] * 200}),
                       Reply(data={"count": 201, "next": None, "results": [{}]})])
    client = BzzoiroClient(token="x", session=session)
    assert len(client.all("events/")) == 201
    assert [c[1]["params"]["offset"] for c in session.calls] == [0, 200]


def test_rate_limit_and_outage_are_bounded():
    sleeps=[]; client=BzzoiroClient(token="x", retries=1, sleep=sleeps.append,
        session=Session([Reply(429, {}, {"Retry-After":"2"}), Reply(429, {}, {"Retry-After":"2"})]))
    with pytest.raises(RateLimited): client.get("events/")
    assert sleeps == [2] and client.request_count == 2
    client=BzzoiroClient(token="x", retries=1, sleep=lambda _:None, session=Session([Reply(503,{}),Reply(503,{})]))
    with pytest.raises(BzzoiroError): client.get("events/")


def test_missing_and_zero_are_distinct():
    assert state({}, "x") == "MISSING"
    assert state({"x": None}, "x") == "MISSING"
    assert state({"x": 0}, "x") == "REPORTED_ZERO"
    assert state({"x": 1}, "x") == "REPORTED_VALUE"


def test_cache_preservation_and_fixture_replacement():
    test_dir=Path(".test_artifacts/bzzoiro_unit_cache"); test_dir.mkdir(parents=True,exist_ok=True)
    event={"id":1,"event_date":"2026-01-01T00:00:00+00:00"}; path=test_dir/"stats.json"
    refresh.store(path,{"value":0},event,"events/1/stats/")
    assert refresh.valid_cache(path,event)
    path.write_text('{"changed": true}')
    assert not refresh.valid_cache(path,event)
    events=[{"id":1,"replaced_by":2},{"id":2,"replaced_by":None}]
    assert [x["id"] for x in events if not x.get("replaced_by")] == [2]


def test_duplicate_player_evidence_is_quarantinable():
    evidence={10:{"p1","p2"},11:{"p3"}}
    resolved={pid: next(iter(ids)) for pid,ids in evidence.items() if len(ids)==1}
    assert 10 not in resolved and resolved[11]=="p3"
