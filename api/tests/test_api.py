"""The rules the API enforces itself, checked without Elasticsearch."""

import json

import api
import elastic
import indexer
import pytest
from fastapi.testclient import TestClient

ROOT = "/api/v1"
TRUSTED = "https://www.thestrongrope.com"


def row(collection, kind="passage"):
    return {"id": f"{collection}:p:1", "type": kind, "collection": collection, "text": "text"}


@pytest.fixture
def search_engine(monkeypatch):
    """Records every request to Elasticsearch and answers from `documents`."""

    class Engine:
        def __init__(self):
            self.documents = {}
            self.bodies = []

        def request(self, method, path, payload=None, **_):
            self.bodies.append(payload)
            if "/_doc/" in path:
                identifier = path.split("/_doc/")[1].split("?")[0].replace("%3A", ":")
                if identifier not in self.documents:
                    raise elastic.SearchError(404, "not found")
                return {"_source": self.documents[identifier]}
            if "/_mget" in path:
                return {"docs": [
                    {"_id": i, "found": i in self.documents, "_source": self.documents.get(i)}
                    for i in payload["ids"]
                ]}
            return {"hits": {"hits": [], "total": {"value": 0, "relation": "eq"}}}

    engine = Engine()
    monkeypatch.setattr(api, "request", engine.request)
    return engine


@pytest.fixture
def client():
    return TestClient(api.app)


def test_search_is_limited_to_the_public_collections(client, search_engine):
    assert client.get(f"{ROOT}/search", params={"q": "salat"}).status_code == 200
    filters = search_engine.bodies[-1]["query"]["bool"]["filter"]
    assert {"terms": {"collection": ["alvahy", "bakri", "fiqh", "kol", "youtube"]}} in filters


def test_a_record_outside_the_public_collections_is_not_found(client, search_engine):
    search_engine.documents = {"kol:p:1": row("kol"), "private:p:1": row("private")}
    assert client.get(f"{ROOT}/passages/kol:p:1").status_code == 200
    assert client.get(f"{ROOT}/passages/private:p:1").status_code == 404
    items = client.post(f"{ROOT}/passages/batch", json={"ids": ["kol:p:1", "private:p:1"]}).json()["items"]
    assert [item["data"] is not None for item in items] == [True, False]


def test_the_importer_refuses_a_collection_that_is_not_public(monkeypatch):
    monkeypatch.setattr(indexer, "request", lambda *_, **__: {"errors": False})
    manifest = {"type": "manifest", "counts": {"passage": 1}}
    export = [json.dumps(line).encode() + b"\n" for line in (row("private"), manifest)]
    with pytest.raises(ValueError, match="private"):
        indexer.load("index", export)


def test_extra_collections_are_allowed_only_by_name():
    assert "private" not in elastic.allowed_collections("")
    assert "private" in elastic.allowed_collections("private, other")


@pytest.mark.parametrize("origin", [TRUSTED, "https://ahlebaytrepo.com", "http://localhost:5173"])
def test_a_trusted_site_may_read_answers_in_the_browser(client, search_engine, origin):
    response = client.get(f"{ROOT}/search", params={"q": "salat"}, headers={"Origin": origin})
    assert response.headers["access-control-allow-origin"] == origin
    assert "Origin" in response.headers["vary"]


@pytest.mark.parametrize("origin", ["https://example.com", "https://thestrongrope.com.example.com",
                                    "https://notthestrongrope.com"])
def test_any_other_site_may_not(client, search_engine, origin):
    response = client.get(f"{ROOT}/search", params={"q": "salat"}, headers={"Origin": origin})
    assert "access-control-allow-origin" not in response.headers


def test_a_trusted_site_may_post_a_batch(client):
    response = client.options(f"{ROOT}/passages/batch", headers={
        "Origin": TRUSTED, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    })
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == TRUSTED
    assert "POST" in response.headers["access-control-allow-methods"]


def test_answers_are_not_stored_by_caches(client, search_engine):
    found = client.get(f"{ROOT}/search", params={"q": "salat"})
    missing = client.get(f"{ROOT}/passages/missing")
    assert found.headers["cache-control"] == missing.headers["cache-control"] == "private, no-store"
