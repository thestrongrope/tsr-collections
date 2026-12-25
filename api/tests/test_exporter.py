"""Copying the active release out of a running search engine, checked without Elasticsearch."""

import io
import json

import exporter
import pytest

ROWS = [
    {"id": "kol:1", "type": "work", "collection": "kol", "title_vector": [0.5, 0.25]},
    {"id": "kol:p:1", "type": "passage", "collection": "kol", "text": "النيل"},
    {"id": "kol:p:2", "type": "passage", "collection": "kol", "text": "two"},
]


class Engine:
    """Serves ROWS two at a time through a point in time, as Elasticsearch would."""

    def __init__(self, count=len(ROWS), timed_out=False):
        self.count = count
        self.timed_out = timed_out
        self.searches = []
        self.closed = False

    def snapshot(self):
        return f"pit-{len(self.searches)}"

    def request(self, method, path, payload=None, **_):
        if path.startswith("/_alias/"):
            return {"tsr-corpus-release-live": {}}
        if path.endswith("/_count"):
            return {"count": self.count}
        if "/_pit?" in path:
            return {"id": self.snapshot()}
        if method == "DELETE":
            assert payload == {"id": self.snapshot()}
            self.closed = True
            return {"succeeded": True}
        assert payload["pit"]["id"] == self.snapshot(), "each search must use the newest snapshot id"
        self.searches.append(payload)
        start = payload.get("search_after", [0])[0]
        hits = [{"_source": row, "sort": [n]} for n, row in enumerate(ROWS, 1) if n > start][:2]
        return {"pit_id": self.snapshot(), "timed_out": self.timed_out, "_shards": {"failed": 0},
                "hits": {"hits": hits}}


def run(monkeypatch, engine):
    monkeypatch.setattr(exporter, "request", engine.request)
    out = io.BytesIO()
    try:
        exporter.export(out)
    finally:
        engine.lines = [json.loads(line) for line in out.getvalue().splitlines()]
    return engine.lines


def test_every_record_is_copied_then_counted(monkeypatch):
    engine = Engine()
    lines = run(monkeypatch, engine)
    assert lines[:-1] == ROWS
    assert lines[-1] == {"type": "manifest", "counts": {"work": 1, "passage": 2}}
    assert engine.closed


def test_topic_vectors_are_asked_for(monkeypatch):
    """Elasticsearch 9.2 leaves vectors out of a record unless told otherwise."""
    engine = Engine()
    run(monkeypatch, engine)
    assert all(search["_source"] == {"exclude_vectors": False} for search in engine.searches)


def test_only_public_collections_are_read(monkeypatch):
    engine = Engine()
    run(monkeypatch, engine)
    allowed = {"terms": {"collection": ["alvahy", "bakri", "fiqh", "kol", "youtube"]}}
    assert all(search["query"] == allowed for search in engine.searches)


@pytest.mark.parametrize("engine", [Engine(count=4), Engine(timed_out=True)])
def test_an_incomplete_copy_has_no_manifest_so_the_importer_refuses_it(monkeypatch, engine):
    with pytest.raises(RuntimeError):
        run(monkeypatch, engine)
    assert not any(line["type"] == "manifest" for line in engine.lines)
    assert engine.closed
