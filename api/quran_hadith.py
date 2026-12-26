"""Quran, hadith and dua endpoints, answered live by Quran-Hadith.org. Nothing is stored here."""

import json
import re
import threading
from functools import lru_cache
from typing import Annotated, Literal
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from fastapi import APIRouter, HTTPException, Path, Query

from api import ROOT, Filter, Limit

ORIGIN = "https://quran-hadith.org"
PROVIDER = {"name": "Quran-Hadith.org by MahdiyyahUSA", "url": ORIGIN}
HADITH_PROVIDER = {**PROVIDER, "coverage": "May be incomplete: a hadith not found here may still exist."}
TIMEOUT = 8
# Private font codes for pause signs in the Quran text. They stand between words and show as boxes
# in any other font. (U+E003 and U+E004, in five verses, stand for part of a word and are left alone.)
PAUSE_SIGNS = re.compile("[\ue01a-\ue01f\ue021\ue022]")
# Calls beyond this are refused at once, so that a slow provider cannot use up the threads
# that serve our own collections.
slots = threading.BoundedSemaphore(10)

router = APIRouter(prefix=ROOT)
Phrase = Annotated[str, Query(min_length=1, max_length=300)]
Surah = Annotated[int, Path(ge=1, le=114)]
Number = Annotated[int, Path(ge=1)]
BookId = Annotated[str, Path(pattern=r"^\d{1,10}$", description="Keep the leading zeros, as in 01407")]
Skip = Annotated[int, Query(ge=0)]
Mode = Literal["smart", "exact", "word", "root"]


def fetch(path, **parameters):
    given = {name: value for name, value in parameters.items() if value is not None}
    request = Request(f"{ORIGIN}/api{path}?{urlencode(given)}", headers={"User-Agent": "collections-api/1.0"})
    if not slots.acquire(blocking=False):
        raise HTTPException(503, "The Quran and hadith service is busy; try again shortly")
    try:
        with urlopen(request, timeout=TIMEOUT) as response:
            return json.loads(PAUSE_SIGNS.sub(" ", response.read().decode()))
    except HTTPError as exc:
        exc.close()
        if exc.code in (400, 404):
            raise HTTPException(exc.code, "Record not found" if exc.code == 404 else "Invalid request") from exc
        raise HTTPException(502, "The Quran and hadith service is unavailable") from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(502, "The Quran and hadith service is unavailable") from exc
    finally:
        slots.release()


@lru_cache(maxsize=114)
def surah_text(surah):
    return fetch(f"/quran/{surah}")


@router.get("/quran/surahs", tags=["quran"])
def surahs():
    return {**fetch("/quran/surahs"), "provider": PROVIDER}


@router.get("/quran/search", tags=["quran"])
def search_quran(q: Phrase, mode: Literal["all", "arabic", "translation", "transliteration"] = "all",
                 limit: Limit = 25, offset: Skip = 0):
    """Search the Arabic, the English translation and the transliteration."""
    return {**fetch("/quran/search", q=q, mode=mode, limit=limit, offset=offset), "provider": PROVIDER}


@router.get("/quran/{surah}", tags=["quran"])
def surah(surah: Surah):
    """Every verse of a surah, in Arabic and English."""
    return {**surah_text(surah), "provider": PROVIDER}


@router.get("/quran/{surah}/{ayah}", tags=["quran"])
def ayah(surah: Surah, ayah: Number):
    """One verse, in Arabic and English. Commentary on it is at `/verses/{surah}/{ayah}/passages`."""
    found = next((verse for verse in surah_text(surah)["ayahs"] if verse["ayah"] == ayah), None)
    if found is None:
        raise HTTPException(404, "There is no such verse")
    return {**found, "provider": PROVIDER}


@router.get("/quran/{surah}/{ayah}/references", tags=["quran"])
def ayah_references(surah: Surah, ayah: Number):
    """Pages of hadith books that cite a verse."""
    return {**fetch(f"/quran/{surah}/{ayah}"), "provider": HADITH_PROVIDER}


@router.get("/hadith/search", tags=["hadith"])
def search_hadith(q: Phrase, books: Filter = None, imam: Annotated[int | None, Query(ge=0, le=99)] = None,
                  mode: Mode = "smart", lang: Literal["arabic", "english", "transliteration", "all"] | None = None,
                  limit: Limit = 25, offset: Skip = 0):
    """Search hadith. `books` takes book ids separated by commas; `imam` takes a number from `/hadith/imams`.
    An empty answer does not show that a hadith does not exist."""
    return {**fetch("/hadith/search", q=q, books=books, imam=imam, mode=mode, lang=lang, limit=limit,
                    offset=offset), "provider": HADITH_PROVIDER}


@router.get("/hadith/books", tags=["hadith"])
def hadith_books():
    return {**fetch("/hadith/books"), "provider": HADITH_PROVIDER}


@router.get("/hadith/imams", tags=["hadith"])
def hadith_imams():
    return {**fetch("/hadith/imams"), "provider": HADITH_PROVIDER}


@router.get("/hadith/books/{book_id}/chapters", tags=["hadith"])
def hadith_chapters(book_id: BookId, volume: Annotated[int | None, Query(ge=0)] = None):
    return {**fetch(f"/hadith/{book_id}/chapters", volume=volume), "provider": HADITH_PROVIDER}


@router.get("/hadith/books/{book_id}/hadiths", tags=["hadith"])
def book_hadiths(book_id: BookId, volume: Annotated[int | None, Query(ge=0)] = None,
                 page: int | None = None, chapter: Annotated[str | None, Query(max_length=500)] = None,
                 limit: Limit = 20, offset: Skip = 0):
    """The hadiths of a book, optionally of one volume, printed page or chapter title. If a page has none,
    the nearest page that has is given, and `actualPage` names it."""
    return {**fetch(f"/hadith/{book_id}/hadiths", volume=volume, page=page, chapter=chapter, limit=limit,
                    offset=offset), "provider": HADITH_PROVIDER}


@router.get("/hadith/{hadith_id}", tags=["hadith"])
def hadith(hadith_id: Number, tab: Literal["related", "same-chapter", "other-books"] | None = None):
    """One hadith with its chain (`sanad`) and body (`matn`). `tab` gives similar ones instead."""
    return {**fetch(f"/hadith/hadith/{hadith_id}", tab=tab), "provider": HADITH_PROVIDER}


@router.get("/duas", tags=["duas"])
def duas(q: Filter = None, category: Filter = None, limit: Limit = 25, offset: Skip = 0):
    """Duas, ziyarat and other recitations. `category` takes a `slug` from `/duas/categories`."""
    return {**fetch("/duas", q=q, category=category, limit=limit, offset=offset), "provider": PROVIDER}


@router.get("/duas/categories", tags=["duas"])
def dua_categories():
    return {"categories": fetch("/duas/categories"), "provider": PROVIDER}


@router.get("/duas/{dua_id}", tags=["duas"])
def dua(dua_id: Number):
    return {**fetch(f"/duas/{dua_id}"), "provider": PROVIDER}
