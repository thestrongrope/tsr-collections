"""The reader's pages, checked without Elasticsearch."""

import re

import api
import main
import pytest
import quran_hadith
from fastapi.testclient import TestClient

KOL = {"id": "kol:p:1", "type": "passage", "collection": "kol", "source": "kol", "work_id": "kol:15.06",
       "title": "موضوع", "text": "نص", "language": "ar", "translation": "A <b>text</b>", "translation_language": "en",
       "locator": {"code": "15.06.7", "volume": "2", "page": "253"},
       "citation": {"book_ar": "تهذيب", "author_ar": "الأبطحي"}}


class Engine:
    def __init__(self):
        self.documents = {KOL["id"]: KOL}
        self.hits = {}
        self.bodies = []

    def request(self, method, path, payload=None, **_):
        self.bodies.append(payload)
        if "/_doc/" in path:
            identifier = path.split("/_doc/")[1].split("?")[0].replace("%3A", ":")
            if identifier not in self.documents:
                raise api.SearchError(404, "not found")
            return {"_source": self.documents[identifier]}
        if "aggs" in payload:
            return {"aggregations": {"collections": {"buckets": []}}}
        hits = next((found for word, found in self.hits.items() if word in str(payload["query"])), [])
        return {"hits": {"hits": hits, "total": {"value": len(hits), "relation": "eq"}}}


@pytest.fixture
def engine(monkeypatch):
    found = Engine()
    monkeypatch.setattr(api, "request", found.request)
    monkeypatch.setattr(quran_hadith, "ayah", lambda *_: None)  # no test may call the live site
    return found


@pytest.fixture
def client():
    return TestClient(main.app)


def test_a_passage_page_holds_the_text_and_how_to_cite_it(client, engine):
    page = client.get("/reader/passages/kol:p:1")
    assert page.status_code == 200
    assert "نص" in page.text
    assert "الأبطحي, تهذيب, vol. 2, p. 253, King of Links 15.06.7" in page.text
    assert "https://hadith.ahlebaytrepo.com/reader/passages/kol:p:1" in page.text


def test_text_from_a_source_is_never_treated_as_html(client, engine):
    page = client.get("/reader/passages/kol:p:1").text
    assert "A &lt;b&gt;text&lt;/b&gt;" in page
    assert "<b>" not in page
    searched = client.get("/reader/search", params={"q": "<script>x</script>"}).text
    assert "<script" not in searched


def test_every_page_links_to_its_source_code(client, engine):
    assert "https://github.com/thestrongrope/tsr-collections" in client.get("/reader/passages/kol:p:1").text
    assert "https://github.com/thestrongrope/tsr-collections" in client.get("/reader/passages/none").text


def test_a_source_link_must_be_a_web_address(client, engine):
    engine.documents["kol:p:1"] = {**KOL, "source_url": "javascript:alert(1)"}
    assert "javascript:" not in client.get("/reader/passages/kol:p:1").text


def test_a_king_of_links_volume_is_not_given_without_its_book(client, engine):
    engine.documents["kol:p:1"] = {**KOL, "citation": {"book_ar": None}}
    page = client.get("/reader/passages/kol:p:1").text
    assert "King of Links 15.06.7" in page
    assert "p. 253" not in page


def test_search_falls_back_from_the_phrase_to_all_words(client, engine):
    engine.hits = {"'operator': 'and'": [{"_source": KOL, "highlight": {"text": ["<mark>نص</mark>"]}}]}
    page = client.get("/reader/search", params={"q": "one two"}).text
    assert "none has the exact phrase" in page
    assert "<mark>نص</mark>" in page


def test_a_missing_record_is_a_page_in_the_reader_and_json_in_the_api(client, engine):
    page = client.get("/reader/passages/none")
    assert page.status_code == 404
    assert page.headers["content-type"].startswith("text/html")
    assert client.get("/api/v1/passages/none").json() == {"detail": "Record not found"}
    assert client.get("/reader/verses/115/1").status_code == 404


def test_a_record_outside_the_public_collections_has_no_page(client, engine):
    engine.documents["private:p:1"] = {**KOL, "id": "private:p:1", "collection": "private"}
    assert client.get("/reader/passages/private:p:1").status_code == 404


def test_next_page_keeps_the_search(client, engine):
    engine.hits = {"match": [{"_source": KOL}] * 11}
    page = client.get("/reader/search", params={"q": "a b", "collection": "kol"}).text
    assert "/reader/search?q=a+b&amp;collection=kol&amp;offset=10" in page


def test_verse_pages_leave_out_records_without_text(client, engine):
    assert client.get("/reader/verses/2/255").status_code == 200
    assert {"exists": {"field": "text"}} in engine.bodies[-1]["query"]["bool"]["filter"]


@pytest.mark.parametrize("path", ["", "/", "/search", "/topics", "/works", "/llms.txt"])
def test_the_entry_pages_open(client, engine, path):
    page = client.get("/reader" + path, follow_redirects=False)
    assert page.status_code == 200
    assert not re.search(r"\{(site|api|collections)\}", page.text)
    links = re.findall(r'(?:href|action)="(/[^"]*)"', page.text)
    assert [link for link in links if not link.startswith(("/reader", "/api/v1/"))] == []
