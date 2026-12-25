"""Internal JSON client shared by the API and the release importer."""

import json
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen

BASE_URL = os.getenv("ELASTICSEARCH_URL", "http://search:9200").rstrip("/")
ALIAS = "tsr-corpus-current"
PUBLIC_COLLECTIONS = ("alvahy", "bakri", "fiqh", "kol", "youtube")


def allowed_collections(extra):
    """The collections that may be imported and served. A private edition names its additions."""
    return sorted({*PUBLIC_COLLECTIONS, *filter(None, (name.strip() for name in extra.split(",")))})


ALLOWED_COLLECTIONS = allowed_collections(os.getenv("EXTRA_COLLECTIONS", ""))


class SearchError(Exception):
    def __init__(self, status, detail):
        self.status = status
        super().__init__(detail)


def request(method, path, payload=None, *, timeout=10):
    content_type = "application/json"
    if isinstance(payload, bytes):
        content_type = "application/x-ndjson"
    elif payload is not None:
        payload = json.dumps(payload).encode()
    req = Request(BASE_URL + path, data=payload, method=method, headers={"Content-Type": content_type})
    try:
        with urlopen(req, timeout=timeout) as response:
            return json.load(response)
    except HTTPError as exc:
        with exc:
            detail = exc.read(4096).decode(errors="replace")
        raise SearchError(exc.code, detail) from exc
    except (OSError, ValueError) as exc:
        raise SearchError(503, "Elasticsearch unavailable") from exc
