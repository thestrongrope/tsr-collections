"""Plain web pages over the collections, for AI assistants that can open a page but not call an API.

Every page is complete HTML without scripts, has a permanent address and says how to cite what it shows.
"""

from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote, urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as AnyHTTPException

import api

SITE = "https://collections.thestrongrope.com"
PAGE_SIZE = 10
EXCERPT = 1500
LAST_OFFSET = 9900
LANGUAGES = {"ar": "Arabic", "en": "English", "fa": "Persian", "hi": "Hindi", "ur": "Urdu"}
COLLECTIONS = {"alvahy": "AlVahy", "bakri": "Bakri books and tafsir", "fiqh": "Fiqh",
               "kol": "King of Links", "youtube": "TSR video transcripts"}

templates = Jinja2Templates(Path(__file__).with_name("templates"))
templates.env.globals.update(site=SITE, languages=LANGUAGES, collection_names=COLLECTIONS)
router = APIRouter(default_response_class=HTMLResponse, include_in_schema=False)


def timestamp(milliseconds):
    minutes, seconds = divmod(milliseconds // 1000, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}"


def place(row):
    """Where in its work a passage stands, in words."""
    locator = row.get("locator") or {}
    if "start_ms" in locator:
        return f"at {timestamp(locator['start_ms'])}"
    if "surah" in locator:
        return f"on Quran {locator['surah']}:{locator['ayah']}"
    if locator.get("path"):
        return locator["path"]
    parts = [("vol.", locator.get("volume")), ("p.", locator.get("page"))]
    return ", ".join(f"{label} {value}" for label, value in parts if value)


def cite(row):
    citation = row.get("citation")
    if row["source"] == "kol":
        # A topic's title is not a book: the volume and page belong to the book the narration came from.
        book = citation if isinstance(citation, dict) else {}
        name = book.get("book_en") or book.get("book_ar")
        source = [book.get("author_en") or book.get("author_ar"), name, place(row)] if name else []
        code = (row.get("locator") or {}).get("code") or row.get("topic_code")
        parts = [*source, f"King of Links {code}"]
    elif isinstance(citation, str):
        parts = [citation, place(row)]
    else:
        parts = [row.get("author"), row.get("title"), place(row)]
    return ", ".join(part for part in parts if part)


def link(row):
    kind = "works" if row["type"] == "work" else "passages"
    return f"/{kind}/{quote(row['id'], safe=':')}"


def excerpt(text):
    if len(text) <= EXCERPT:
        return text
    return text[:EXCERPT].rsplit(None, 1)[0] + " …"


templates.env.filters.update(cite=cite, link=link, excerpt=excerpt)


def show(http_request, name, status_code=200, **context):
    return templates.TemplateResponse(http_request, name, context, status_code)


def pager(http_request, result):
    """Addresses of the previous and next page of a list, keeping its other parameters."""
    def address(offset):
        parameters = {**http_request.query_params, "offset": offset}
        return f"{http_request.url.path}?{urlencode(parameters)}"

    offset, limit = result["offset"], result["limit"]
    following = offset + limit
    return {
        "previous": address(max(0, offset - limit)) if offset else None,
        "next": address(following) if following < result["total"] and following <= LAST_OFFSET else None,
    }


def passages(filters, offset, sort):
    """Full passages; a record whose source holds no text is left out."""
    return api.listing([*filters, {"exists": {"field": "text"}}], PAGE_SIZE, offset, sort=sort)


@router.get("/")
def home(request: Request):
    return show(request, "home.html", lines=api.collection_lines().splitlines())


@router.get("/llms.txt", response_class=PlainTextResponse)
def guide():
    text = Path(__file__).with_name("llms.txt").read_text(encoding="utf-8")
    return text.replace("{site}", SITE).replace("{collections}", api.collection_lines())


@router.get("/search")
def search(request: Request, q: Annotated[str, Query(max_length=300)] = "", collection: api.Filter = None,
           topic: api.TopicCode = None, lang: api.Filter = None, offset: api.Offset = 0):
    if not q.strip():
        return show(request, "search.html", q="", collection=collection, result=None, topics=[])

    def run(match):
        return api.search(q, collection=collection or None, topic=topic, lang=lang or None, match=match,
                          limit=PAGE_SIZE, offset=offset)

    result, exact = run("phrase"), True
    if not result["total"]:
        result, exact = run("all_terms"), False
    topics = []
    if not offset and not topic and collection in (None, "", "kol"):
        topics = api.kol_topics(q=q, limit=5)["items"]
    return show(request, "search.html", q=q, collection=collection, topic=topic, result=result, exact=exact,
                topics=topics, pager=pager(request, result))


@router.get("/passages/{passage_id}")
def passage(request: Request, passage_id: str):
    return show(request, "passage.html", row=api.read(passage_id, "passage"))


@router.get("/works")
def works(request: Request, collection: Literal["alvahy", "bakri", "fiqh", "kol", "youtube"] | None = None,
          q: api.Filter = None, offset: api.Offset = 0):
    result = api.works(collection=collection, q=q, limit=50, offset=offset)
    return show(request, "works.html", collection=collection, q=q, result=result,
                pager=pager(request, result))


@router.get("/works/{work_id}")
def work(request: Request, work_id: str, volume: api.Position = None, page: api.Position = None,
         offset: api.Offset = 0):
    row = api.read(work_id, "work")
    code = row.get("topic_code")
    subtopics = api.kol_topics(parent=code)["items"] if code else []
    result = passages(api.criteria("passage", work_id=work_id, volume=volume, page=page), offset,
                      [{"position": "asc"}, {"id": "asc"}])
    return show(request, "work.html", row=row, subtopics=subtopics, result=result, volume=volume, page=page,
                pager=pager(request, result))


@router.get("/topics")
def topics(request: Request, q: api.Filter = None):
    result = api.kol_topics(q=q or None, limit=50)
    return show(request, "topics.html", q=q, result=result)


@router.get("/verses/{surah}/{ayah}")
def verse(request: Request, surah: int, ayah: int, source: Literal["altafsir", "alvahy"] = "alvahy",
          offset: api.Offset = 0):
    if not 1 <= surah <= 114 or ayah < 1:
        raise HTTPException(404, "There is no such verse")
    result = passages(api.criteria("passage", surah=surah, ayah=ayah, source=source), offset,
                      [{"work_id": "asc"}, {"position": "asc"}, {"id": "asc"}])
    return show(request, "verse.html", surah=surah, ayah=ayah, source=source, result=result,
                pager=pager(request, result))


async def error_page(http_request, exc):
    if http_request.url.path.startswith(api.ROOT) or http_request.url.path in ("/livez", "/healthz"):
        return await http_exception_handler(http_request, exc)
    return show(http_request, "error.html", exc.status_code, detail=exc.detail)


def add_to(app):
    app.include_router(router)
    app.add_exception_handler(AnyHTTPException, error_page)
