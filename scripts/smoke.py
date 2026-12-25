"""Exercise a running API against the real corpus release."""

import argparse
import json
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8787")
    args = parser.parse_args()
    # The public edge rejects Python's default User-Agent.
    headers = {"Content-Type": "application/json", "User-Agent": "tsr-corpus-smoke/1.0"}

    def call(path, *, body=None, **params):
        url = args.base_url.rstrip("/") + path
        if params:
            url += "?" + urlencode(params, doseq=True)
        payload = json.dumps(body).encode() if body is not None else None
        req = Request(url, data=payload, headers=headers)
        with urlopen(req, timeout=30) as result:
            return json.load(result)

    root = "/api/v1"
    release = call(root + "/healthz")["release"]
    collections = {row["id"] for row in call(root + "/collections")["items"]}
    expected = {"bakri", "alvahy", "fiqh", "youtube", "kol"}
    assert collections == expected, collections

    search_path = root + "/search"
    phrase_options = {"match": "phrase", "work_type": "book", "group_by": "work", "limit": 50}
    phrase = call(search_path, q="بسم الله", **phrase_options)
    diacritized = call(search_path, q="بِسْمِ اللَّهِ", **phrase_options)
    assert {row["id"] for row in phrase["items"]} == {row["id"] for row in diacritized["items"]}
    assert len({row["work_id"] for row in phrase["items"]}) == len(phrase["items"]) > 1
    assert any("<mark>" in str(row["snippets"]) for row in phrase["items"])
    selected = {row["work_id"] for row in phrase["items"][:2]}
    narrowed = call(search_path, q="بسم الله", work_id=sorted(selected), **phrase_options)
    assert {row["work_id"] for row in narrowed["items"]} == selected
    assert call(search_path, q="مهربان", lang="fa", source="alvahy", limit=1)["items"][0]["snippets"]["translation"]
    assert call(search_path, q="और", lang="hi", source="youtube", limit=1)["items"][0]["snippets"]["text"]

    printed = call(search_path, q="بسم الله", source="openiti", limit=50)["items"]
    located = next(row for row in printed if {"volume", "page"} <= (row.get("locator") or {}).keys())
    coordinate = located["locator"]
    page_path = root + f"/works/{located['work_id']}/pages/{coordinate['volume']}/{coordinate['page']}"
    assert located["id"] in {row["id"] for row in call(page_path, limit=100)["items"]}

    verse = call(root + "/verses/1/1/passages", source="alvahy")
    narration = verse["items"][0]
    assert narration["translation_language"] == "fa" and narration["translation"]
    assert call(root + "/verses/1/1/passages", source="altafsir")["items"][0]["archive_status"]

    doc = call(narration["href"])
    assert doc["id"] == narration["id"] and doc["text"]
    batch = call(root + "/passages/batch", body={"ids": [doc["id"], "missing-id", doc["id"]]})
    assert [item["data"] and item["data"]["id"] for item in batch["items"]] == [doc["id"], None, doc["id"]]
    try:
        call(root + "/passages/missing-id")
    except HTTPError as exc:
        assert exc.code == 404
    else:
        raise AssertionError("A missing passage must return 404")

    video = call(root + "/works", collection="youtube", limit=1)["items"][0]
    transcript = call(root + f"/videos/{video['video_id']}/transcript")["items"]
    assert transcript and "&t=" in transcript[0]["source_url"]
    seek = call(root + f"/videos/{video['video_id']}/transcript", start_ms=transcript[0]["end_ms"])
    assert all(p["end_ms"] > transcript[0]["end_ms"] for p in seek["items"])

    fiqh = call(root + "/works", collection="fiqh", limit=1)["items"][0]
    assert call(fiqh["href"] + "/passages")["total"] > 0

    guide_req = Request(args.base_url.rstrip("/") + root + "/agents.md", headers=headers)
    with urlopen(guide_req, timeout=30) as result:
        guide = result.read().decode()
        assert result.headers.get_content_type() == "text/markdown", result.headers.get_content_type()
    assert "tsr-collections-api" in guide and "{collections}" not in guide
    assert "King of Links (KOL)" in guide and "TSR Video Transcripts" in guide

    roots = call(root + "/kol/topics")["items"]
    assert len(roots) == 20 and all(row["parent_id"] == "kol:root" for row in roots), len(roots)
    children = call(root + "/kol/topics", parent=roots[0]["topic_code"])["items"]
    assert children and all(row["topic_path"][0] == roots[0]["topic_code"] for row in children)
    kol_arabic = call(search_path, q="الشاب الأمرد", collection="kol", limit=5)["items"]
    assert kol_arabic and kol_arabic[0]["snippets"]["text"] and kol_arabic[0]["topic_code"]
    scoped = call(search_path, q="الله", collection="kol", topic=roots[0]["topic_code"], limit=50)["items"]
    assert scoped and all(roots[0]["topic_code"] in row["topic_path"] for row in scoped)
    kol_english = call(search_path, q="beardless young man", lang="en", collection="kol", limit=1)["items"]
    assert kol_english[0]["snippets"]["translation"]
    assert call(root + "/kol/topics", q="beardless")["items"]
    concept = call(root + "/kol/topics", q="abu bakr's lack of knowledge of the Holy Quran", limit=3)
    assert concept["search_mode"] == "semantic", concept["search_mode"]
    assert {row["topic_code"] for row in concept["items"]} == {"13.01.07", "13.01.09", "13.01.10"}
    assert all("title_vector" not in row and row["score"] > 0 for row in concept["items"])
    assert call(root + "/kol/topics", q="الشاب الأمرد")["search_mode"] == "keyword"
    assert "title_vector" not in call(concept["items"][0]["href"])
    unrelated = call(root + "/kol/topics", q="blueberry pancakes recipe", mode="semantic")
    assert unrelated["search_mode"] == "semantic" and not unrelated["items"], len(unrelated["items"])
    assert call(root + "/kol/topics", q="blueberry pancakes recipe")["search_mode"] == "keyword"
    spellings = [{row["id"] for row in call(search_path, q=spelling, lang="en", collection="kol",
                                            topic="13.02", limit=50)["items"]}
                 for spelling in ("kalala", "kalalah", "kalaalah")]
    assert spellings[0] and spellings[0] == spellings[1] == spellings[2], [len(s) for s in spellings]

    print(f"{release}: verified {len(collections)} collections, normalized cross-book phrase search, "
          "verse and transcript readers, passage lookup, and batch results")


if __name__ == "__main__":
    main()
