"""Read-only API for the additional TSR collections."""

import json
import logging
import os
from pathlib import Path
import re
from typing import Annotated, Literal
from urllib.parse import quote
from urllib.request import Request, urlopen

from fastapi import APIRouter, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field

from elastic import ALIAS, ALLOWED_COLLECTIONS, SearchError, request

ROOT = "/api/v1"
app = FastAPI(
    title="TSR Collections API",
    version="1.0.0",
    description="Built for AI agents. Start with the agent instructions at "
                "[/api/v1/agents.md](/api/v1/agents.md).",
    docs_url=f"{ROOT}/docs",
    openapi_url=f"{ROOT}/openapi.json",
    redoc_url=None,
)
# Sites whose pages may call the API from the browser.
TRUSTED_ORIGINS = (r"https?://(([a-z0-9-]+\.)?(ahlebaytrepo|thestrongrope)\.com"
                   r"|(localhost|127\.0\.0\.1)(:[0-9]+)?)")
app.add_middleware(GZipMiddleware, minimum_size=256)
app.add_middleware(CORSMiddleware, allow_origin_regex=TRUSTED_ORIGINS, allow_methods=["GET", "POST"],
                   allow_headers=["Accept", "Content-Type"], max_age=86400)


@app.middleware("http")
async def no_shared_caching(http_request, call_next):
    response = await call_next(http_request)
    response.headers["Cache-Control"] = "private, no-store"
    return response


EMBEDDINGS_URL = os.getenv("EMBEDDINGS_URL", "").rstrip("/")
EMBED_TIMEOUT = float(os.getenv("EMBED_TIMEOUT_SECONDS", "2"))
# Lowest relevant score for a topic match. Calibrated 2026-12-04 on bge-small-en-v1.5: 18 real
# questions scored 0.851-0.934 and 10 unrelated ones 0.735-0.806. Recalibrate if the model changes.
TOPIC_MIN_SCORE = float(os.getenv("TOPIC_MIN_SCORE", "0.83"))
HIDDEN_FIELDS = ["title_vector"]
ARABIC_SCRIPT = re.compile(r"[\u0600-\u06FF]")
log = logging.getLogger("corpus-api")

router = APIRouter()
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=9900)]
Filter = Annotated[str | None, Query(max_length=250)]
Position = Annotated[int | None, Query(ge=0)]
Identifier = Annotated[str, Field(min_length=1, max_length=250)]

SUMMARY_FIELDS = [
    "id", "type", "collection", "source", "work_id", "work_type", "title", "author", "language",
    "translation_language", "genre", "scholar_id", "locator", "source_url",
    "title_en", "topic_code", "topic_path", "citation",
]


SNIPPET_FIELDS = ("text", "translation")


def snippets(highlight):
    """A match found only through a field's romanization subfield is shown under the field."""
    found = {}
    for name in SNIPPET_FIELDS:
        fragments = highlight.get(name) or highlight.get(f"{name}.translit")
        if fragments:
            found[name] = fragments
    return found


def es(method, path, body=None):
    try:
        return request(method, path, body)
    except SearchError as exc:
        if exc.status == 404 and "/_doc/" in path and "index_not_found_exception" not in str(exc):
            raise HTTPException(404, "Record not found") from exc
        raise HTTPException(503, "Corpus search is unavailable") from exc


def criteria(record_type, **terms):
    return [{"term": {"type": record_type}}, *[
        {"term": {field: value}} for field, value in terms.items() if value is not None
    ]]


def query(filters, *, must=None):
    result = {"filter": [*filters, {"terms": {"collection": ALLOWED_COLLECTIONS}}]}
    if must:
        result["must"] = must
    return {"bool": result}


def present(row):
    kind = "works" if row["type"] == "work" else "passages"
    return {**row, "href": f"{ROOT}/{kind}/{quote(row['id'], safe=':')}"}


def visible(row, kind):
    return row["type"] == kind and row["collection"] in ALLOWED_COLLECTIONS


def read(identifier, kind):
    row = es("GET", f"/{ALIAS}/_doc/{quote(identifier, safe='')}?_source_excludes=title_vector")["_source"]
    if not visible(row, kind):
        raise HTTPException(404, "Record not found")
    return present(row)


def listing(filters, limit, offset, *, must=None, sort=None, search=False, summary=False,
            group_by_work=False):
    body = {
        "query": query(filters, must=must), "size": limit, "from": offset,
        "sort": sort or [{"id": "asc"}], "track_total_hits": 10000,
        "_source": SUMMARY_FIELDS if search or summary else {"excludes": HIDDEN_FIELDS},
    }
    if group_by_work:
        body["collapse"] = {"field": "work_id"}
    if search:
        body["highlight"] = {
            "encoder": "html", "pre_tags": ["<mark>"], "post_tags": ["</mark>"],
            "fragment_size": 180, "number_of_fragments": 1,
            "fields": {name: {} for name in (*SNIPPET_FIELDS, *(f"{n}.translit" for n in SNIPPET_FIELDS))},
        }
    result = es("POST", f"/{ALIAS}/_search", body)["hits"]
    items = []
    for hit in result["hits"]:
        item = present(hit["_source"])
        if search:
            item["snippets"] = snippets(hit.get("highlight", {}))
        items.append(item)
    total = result["total"]
    return {"items": items, "total": total["value"], "total_relation": total["relation"],
            "limit": limit, "offset": offset}


@app.get("/livez")
def live():
    return {"status": "ok"}


@app.get("/healthz")
@app.get(f"{ROOT}/healthz")
def health():
    aliases = es("GET", f"/_alias/{ALIAS}")
    return {"status": "ok", "release": next(iter(aliases))}


@app.get("/docs", include_in_schema=False)
def legacy_docs():
    return RedirectResponse(f"{ROOT}/docs")


AGENT_GUIDE = (Path(__file__).with_name("agents.md")).read_text(encoding="utf-8")
# Hand-written descriptions per source, in display order; counts come from the live index.
SOURCE_LINES = {
    "alvahy": "AlVahy — {passages:,} Qur'an commentary narrations from the Ahl al-Bayt, with Arabic text "
              "and Persian translations where available.",
    "openiti": "Bakri Books — {works:,} Arabic works from OpenITI covering hadith, tafsir, sīrah, history "
               "and theology.",
    "altafsir": "Bakri Tafasir — {works:,} tafsir works from AlTafsir, searchable by Qur'an verse.",
    "fiqh": "Fiqh — {works:,} indexed works and volumes on Islamic jurisprudence.",
    "kol": "King of Links (KOL) — {passages:,} narrations from Bakri sources, filed under {topics:,} topics, "
           "with Arabic text, English translations, and book, volume and page references.",
    "youtube": "TSR Video Transcripts — searchable, timestamped transcripts from {works:,} videos.",
}


def collection_lines():
    counts = {}
    for collection in collections()["items"]:
        for source in collection["sources"]:
            counts[source["id"]] = (source.get("work_count", 0), source.get("passage_count", 0))
    lines = []
    for source_id, template in SOURCE_LINES.items():
        if source_id in counts:
            works_count, passages = counts.pop(source_id)
            # KOL counts its tree root as a work; it is not a topic.
            lines.append(template.format(works=works_count, passages=passages, topics=works_count - 1))
    lines += [f"{source_id} — {passages:,} passages in {works_count:,} works"
              for source_id, (works_count, passages) in sorted(counts.items())]
    return "\n".join(f"- {line}" for line in lines)


@router.get(f"{ROOT}/agents.md", response_class=PlainTextResponse, tags=["agents"])
def agent_guide():
    """Instructions for AI agents, with the collection list generated from the live index."""
    return PlainTextResponse(AGENT_GUIDE.replace("{collections}", collection_lines()),
                             media_type="text/markdown; charset=utf-8")


@router.get(f"{ROOT}/collections")
def collections():
    result = es("POST", f"/{ALIAS}/_search", {
        "size": 0,
        "query": query([]),
        "aggs": {"collections": {
            "terms": {"field": "collection", "size": 20},
            "aggs": {"sources": {"terms": {"field": "source", "size": 20},
                                 "aggs": {"types": {"terms": {"field": "type"}}}}},
        }},
    })
    return {"items": [
        {"id": collection["key"], "sources": [
            {"id": source["key"], **{
                kind["key"] + "_count": kind["doc_count"] for kind in source["types"]["buckets"]
            }}
            for source in collection["sources"]["buckets"]
        ]}
        for collection in result["aggregations"]["collections"]["buckets"]
    ]}


@router.get(f"{ROOT}/works")
def works(collection: Filter = None, source: Filter = None, work_type: Filter = None,
          lang: Filter = None, scholar_id: Filter = None, genre: Filter = None,
          author: Filter = None, q: Filter = None, limit: Limit = 25, offset: Offset = 0):
    must = []
    if q:
        must.append({"multi_match": {"query": q, "fields": ["title^2", "title_en^2", "author"]}})
    if author:
        must.append({"match": {"author": author}})
    return listing(criteria("work", collection=collection, source=source, work_type=work_type,
                            language=lang, scholar_id=scholar_id, genre=genre), limit, offset,
                   must=must, sort=[{"_score": "desc"}, {"id": "asc"}] if must else None)


@router.get(f"{ROOT}/works/{{work_id}}")
def work(work_id: str):
    return read(work_id, "work")


@router.get(f"{ROOT}/works/{{work_id}}/passages")
def work_passages(work_id: str, volume: Position = None, page: Position = None,
                  number: Position = None, limit: Limit = 25, offset: Offset = 0):
    read(work_id, "work")
    return listing(criteria("passage", work_id=work_id, volume=volume, page=page, number=number),
                   limit, offset, sort=[{"position": "asc"}, {"id": "asc"}], summary=True)


@router.get(f"{ROOT}/works/{{work_id}}/pages/{{volume}}/{{page}}")
def work_page(work_id: str, volume: int, page: int, limit: Limit = 25, offset: Offset = 0):
    read(work_id, "work")
    result = listing(criteria("passage", work_id=work_id, volume=volume, page=page),
                     limit, offset, sort=[{"position": "asc"}, {"id": "asc"}])
    if not result["total"]:
        raise HTTPException(404, "Page not found")
    return result


@router.get(f"{ROOT}/verses/{{surah}}/{{ayah}}/passages")
def verse_passages(surah: int, ayah: int, source: Literal["altafsir", "alvahy"] | None = None,
                   work_id: Filter = None, limit: Limit = 20, offset: Offset = 0):
    if not 1 <= surah <= 114 or ayah < 1:
        raise HTTPException(400, "Invalid verse coordinates")
    return listing(criteria("passage", surah=surah, ayah=ayah, source=source, work_id=work_id) + [
        {"terms": {"source": ["altafsir", "alvahy"]}}
    ], limit, offset, sort=[{"source": "asc"}, {"work_id": "asc"}, {"position": "asc"}, {"id": "asc"}])


@router.get(f"{ROOT}/videos/{{video_id}}/transcript")
def transcript(video_id: str, start_ms: Position = None, limit: Limit = 25, offset: Offset = 0):
    work_id = f"youtube:{video_id}"
    read(work_id, "work")
    filters = criteria("passage", work_id=work_id)
    if start_ms is not None:
        filters.append({"range": {"end_ms": {"gt": start_ms}}})
    return listing(filters, limit, offset, sort=[{"start_ms": "asc"}, {"id": "asc"}])


@router.get(f"{ROOT}/search")
def search(q: Annotated[str, Query(min_length=1, max_length=300)], collection: Filter = None,
           source: Filter = None,
           work_id: Annotated[list[Identifier] | None, Query(max_length=50)] = None,
           work_type: Filter = None, topic: Filter = None,
           lang: Filter = None, match: Literal["phrase", "all_terms"] = "phrase",
           group_by: Literal["work"] | None = None,
           limit: Limit = 25, offset: Offset = 0):
    """Search passage text and translations. For King of Links use `collection=kol`; its Arabic
    is the original and its English a translation. `topic` (a KOL topic code such as `01.07`)
    limits results to that topic and everything under it; see `/kol/topics`."""
    if not q.strip():
        raise HTTPException(400, "A search phrase is required")
    query_type = "match_phrase" if match == "phrase" else "match"
    options = {"query": q, **({"operator": "and"} if match == "all_terms" else {})}
    fields = [("text", "language"), ("translation", "translation_language")]
    if not ARABIC_SCRIPT.search(q):
        # Romanized spellings vary (kalala, kalalah, kalaalah); exact matches still rank first.
        fields += [("text.translit", "language"), ("translation.translit", "translation_language")]
    clauses = [
        {"bool": {"filter": [{"term": {language: lang}}] if lang else [],
                  "must": [{query_type: {field: {**options, "boost": 0.5 if "." in field else 1}}}]}}
        for field, language in fields
    ]
    filters = criteria("passage", collection=collection, source=source, work_type=work_type,
                       topic_path=topic)
    if work_id:
        filters.append({"terms": {"work_id": work_id}})
    return listing(filters, limit, offset,
                   must=[{"bool": {"should": clauses, "minimum_should_match": 1}}],
                   sort=[{"_score": "desc"}, {"id": "asc"}], search=True,
                   group_by_work=group_by == "work")


KOL_ROOT = "kol:root"
TopicCode = Annotated[str | None, Query(pattern=r"^\d{2}(\.\d{2})*$")]


def embed_query(text):
    """Query vector from the embeddings service, or None so search falls back to keywords."""
    if not EMBEDDINGS_URL:
        return None
    body = json.dumps({"texts": [text], "mode": "query"}).encode()
    req = Request(EMBEDDINGS_URL + "/embed", body, {"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=EMBED_TIMEOUT) as res:
            return json.load(res)["vectors"][0]
    except (OSError, ValueError, KeyError, IndexError) as exc:
        log.warning("Embeddings service unavailable, using keyword search: %s", exc)
        return None


def semantic_topics(filters, vector, limit, offset):
    k = offset + limit
    body = {
        # ES scores cosine as (1 + cos) / 2; `similarity` takes the raw cosine.
        "knn": {"field": "title_vector", "query_vector": vector, "k": k,
                "num_candidates": max(k, 100), "filter": query(filters),
                "similarity": 2 * TOPIC_MIN_SCORE - 1},
        "size": limit, "from": offset, "_source": {"excludes": HIDDEN_FIELDS},
    }
    try:
        result = request("POST", f"/{ALIAS}/_search", body)["hits"]
    except SearchError as exc:
        # e.g. a release built before topic vectors existed has no title_vector field
        log.warning("Semantic topic search failed, using keyword search: %s", exc)
        return None
    items = [{**present(hit["_source"]), "score": hit["_score"]} for hit in result["hits"]]
    return {"items": items, "total": result["total"]["value"], "total_relation": "gte",
            "limit": limit, "offset": offset}


def has_topic_vectors():
    body = {"query": {"exists": {"field": "title_vector"}}}
    return es("POST", f"/{ALIAS}/_count", body)["count"] > 0


@router.get(f"{ROOT}/kol/topics")
def kol_topics(parent: TopicCode = None, q: Filter = None,
               mode: Literal["auto", "keyword", "semantic"] = "auto",
               limit: Limit = 100, offset: Offset = 0):
    """King of Links topic tree. Without `q`, lists the children of `parent` (the top level by
    default). With `q`, finds topics within `parent` if given.

    `mode=semantic` ranks topics by meaning, so a description such as "abu bakr's lack of
    knowledge of the Quran" finds topics worded differently; it understands English only, and
    each item carries a similarity `score`. Topics scoring below a relevance floor are left
    out, so a question the collection does not cover returns no items; `auto` then falls back
    to keyword. `mode=keyword` matches title words in Arabic and
    English. `auto` (the default) uses keyword for Arabic-script queries and semantic otherwise,
    and falls back to keyword if semantic search is unavailable. `search_mode` reports which ran."""
    if not q:
        parent_id = f"kol:{parent}" if parent else KOL_ROOT
        return listing(criteria("work", source="kol", parent_id=parent_id), limit, offset,
                       sort=[{"position": "asc"}, {"id": "asc"}])
    filters = criteria("work", source="kol", topic_path=parent) + [{"exists": {"field": "topic_code"}}]
    wants_semantic = mode == "semantic" or (mode == "auto" and not ARABIC_SCRIPT.search(q))
    vector = embed_query(q) if wants_semantic else None
    result = semantic_topics(filters, vector, limit, offset) if vector is not None else None
    # An empty first page means either no topic clears TOPIC_MIN_SCORE or the release has no
    # topic vectors (kNN on a missing field returns nothing rather than an error).
    if result is not None and (result["items"] or offset):
        return {**result, "search_mode": "semantic"}
    if result is not None and mode == "semantic" and has_topic_vectors():
        return {**result, "search_mode": "semantic"}
    if mode == "semantic":
        raise HTTPException(503, "Semantic search is unavailable; use mode=keyword")
    must = [{"multi_match": {"query": q, "fields": ["title", "title_en", "title_en.translit^0.5"]}}]
    result = listing(filters, limit, offset, must=must, sort=[{"_score": "desc"}, {"id": "asc"}])
    return {**result, "search_mode": "keyword"}


class Batch(BaseModel):
    ids: list[Identifier] = Field(min_length=1, max_length=10)


@router.post(f"{ROOT}/passages/batch")
def batch(body: Batch):
    result = es("POST", f"/{ALIAS}/_mget?_source_excludes=title_vector", {"ids": body.ids})
    items = []
    for hit in result["docs"]:
        if "error" in hit:
            raise HTTPException(503, "Corpus search is unavailable")
        row = hit.get("_source") if hit.get("found") else None
        items.append({"id": hit["_id"], "data": present(row) if row and visible(row, "passage") else None})
    return {"items": items}


@router.get(f"{ROOT}/passages/{{passage_id}}")
def passage(passage_id: str):
    return read(passage_id, "passage")


app.include_router(router)
