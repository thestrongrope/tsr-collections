"""The endpoints answered by Quran-Hadith.org, checked without calling it."""

import io
import json
from urllib.error import HTTPError, URLError

import api
import main
import pytest
import quran_hadith
from fastapi.testclient import TestClient

ROOT = "/api/v1"
VERSE = {"surah": 1, "ayah": 1, "text_ar": "بسم الله", "text_en": "In the Name of Allah", "translator": "A Translator"}
SURAH = {"surah": {"number": 1, "name_en": "Al-Fatihah", "name_ar": "الفاتحة", "ayah_count": 1,
                   "revelation_type": "meccan"}, "ayahs": [VERSE]}
HADITH = {"hadith": {"id": 7, "book_id": "01407", "volume": 2, "page": 3, "hadith_number": 4,
                     "full_text": "نص", "matn_en": "<b>x</b>"},
          "book": {"id": "01407", "title_en": "Bihar al-Anwar", "author_en": "al-Majlisi"}}


@pytest.fixture
def site(monkeypatch):
    """Answers for Quran-Hadith.org by path; an exception is raised, and an unknown path is a 404."""

    class Site:
        def __init__(self):
            self.answers = {"/quran/1": SURAH, "/hadith/hadith/7": HADITH}
            self.urls = []

        def open(self, request, timeout):
            self.urls.append(request.full_url)
            path = request.full_url.removeprefix(quran_hadith.ORIGIN + "/api").split("?")[0]
            answer = self.answers.get(path, HTTPError(request.full_url, 404, "", {}, io.BytesIO()))
            if isinstance(answer, Exception):
                raise answer
            return io.BytesIO(json.dumps(answer, ensure_ascii=False).encode())

    found = Site()
    quran_hadith.surah_text.cache_clear()
    monkeypatch.setattr(quran_hadith, "urlopen", found.open)
    monkeypatch.setattr(api, "request", lambda *_, **__: {
        "hits": {"hits": [], "total": {"value": 0, "relation": "eq"}},
        "aggregations": {"collections": {"buckets": []}}})
    return found


@pytest.fixture
def client():
    return TestClient(main.app)


def test_a_verse_is_taken_from_its_surah_and_names_the_provider(client, site):
    answer = client.get(f"{ROOT}/quran/1/1").json()
    assert answer["text_en"] == VERSE["text_en"]
    assert answer["provider"]["url"] == "https://quran-hadith.org"
    assert client.get(f"{ROOT}/quran/1/2").status_code == 404
    assert len(site.urls) == 1, "a surah is fetched once"


def test_hadith_answers_say_that_the_collection_may_be_incomplete(client, site):
    site.answers["/hadith/search"] = {"results": [], "total": 0}
    assert "incomplete" in client.get(f"{ROOT}/hadith/search", params={"q": "x"}).json()["provider"]["coverage"]
    assert "incomplete" in client.get("/reader/hadith", params={"q": "x"}).text


@pytest.mark.parametrize("path", ["quran/115", "quran/0/1", "hadith/books/..%2F..%2Fduas/chapters", "duas/x"])
def test_only_valid_numbers_reach_the_provider(client, site, path):
    assert client.get(f"{ROOT}/{path}").status_code in (404, 422)
    assert site.urls == []


@pytest.mark.parametrize("failure", [URLError("down"), TimeoutError(), HTTPError("", 500, "", {}, io.BytesIO())])
def test_a_provider_failure_is_a_502(client, site, failure):
    site.answers["/quran/surahs"] = failure
    assert client.get(f"{ROOT}/quran/surahs").status_code == 502


def test_a_missing_hadith_is_a_404(client, site):
    assert client.get(f"{ROOT}/hadith/8").status_code == 404
    assert client.get("/reader/hadith/8").status_code == 404


def test_a_slow_provider_cannot_hold_every_thread(client, site):
    held = 0
    while quran_hadith.slots.acquire(blocking=False):
        held += 1
    try:
        assert client.get(f"{ROOT}/quran/surahs").status_code == 503
    finally:
        for _ in range(held):
            quran_hadith.slots.release()
    assert held == 10


def test_our_commentary_is_shown_when_the_verse_cannot_be_fetched(client, site):
    assert VERSE["text_en"] in client.get("/reader/verses/1/1").text
    quran_hadith.surah_text.cache_clear()
    site.answers["/quran/1"] = URLError("down")
    page = client.get("/reader/verses/1/1")
    assert page.status_code == 200
    assert "Commentary" in page.text


def test_a_hadith_page_is_cited_and_its_text_escaped(client, site):
    page = client.get("/reader/hadith/7").text
    assert "al-Majlisi, Bihar al-Anwar, vol. 2, p. 3, no. 4" in page
    assert "https://hadith.ahlebaytrepo.com/reader/hadith/7" in page
    assert "&lt;b&gt;x&lt;/b&gt;" in page


def test_a_snippet_keeps_only_its_marks(client, site):
    row = {**HADITH["hadith"], "snippet": "<mark>x</mark><script>y</script>"}
    site.answers["/hadith/search"] = {"results": [row], "total": 1}
    page = client.get("/reader/hadith", params={"q": "x"}).text
    assert "<mark>x</mark>&lt;script&gt;" in page
    assert "<script" not in page


def test_every_quran_and_dua_page_opens(client, site):
    dua = {"id": 1, "title_en": "Dua", "content_blocks": '[{"type": "arabic", "text": "دعاء"}]'}
    site.answers |= {"/quran/surahs": {"surahs": [SURAH["surah"]]}, "/duas": {"duas": [dua], "total": 1},
                     "/duas/1": dua, "/quran/search": {"results": [VERSE], "total": 1},
                     "/hadith/books": {"books": [{**HADITH["book"], "title_ar": "بحار", "hadith_count": 1}]},
                     "/hadith/01407/hadiths": {"hadiths": [HADITH["hadith"]], "total": 1}}
    for path in ("/quran", "/quran?q=x", "/quran/1", "/hadith", "/hadith/books/01407", "/duas", "/duas/1"):
        assert client.get("/reader" + path).status_code == 200, path


def test_a_capped_count_is_shown_as_a_minimum(client, site):
    row = {**HADITH["hadith"], "page": -46, "snippet": "x"}
    site.answers["/hadith/search"] = {"results": [row], "total": 100}
    page = client.get("/reader/hadith", params={"q": "x"}).text
    assert "100 or more found" in page
    assert "p. -46" not in page


def test_private_pause_signs_become_spaces_and_other_codes_stay(client, site):
    site.answers["/quran/1"] = {**SURAH, "ayahs": [{**VERSE, "text_ar": "هم\ue01bو\ue004"}]}
    assert client.get(f"{ROOT}/quran/1/1").json()["text_ar"] == "هم و\ue004"
