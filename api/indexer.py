"""Publish a complete NDJSON export as a versioned Elasticsearch index."""

import argparse
from collections import Counter
import json
import re
import sys
import time

from elastic import ALIAS, ALLOWED_COLLECTIONS, SearchError, request

PREFIX = "tsr-corpus-release-"
KEYWORDS = (
    "id", "type", "collection", "source", "work_id", "work_type", "language",
    "translation_language", "scholar_id", "genre", "parent_id", "topic_code", "topic_path",
)
INTEGERS = ("volume", "page", "surah", "ayah", "number", "start_ms", "end_ms", "position")
# English romanizations of Arabic vary (kalala, kalalah, kalaalah; Shaykh, Shaikh), so each
# English-bearing field also carries a `translit` subfield that folds them to one form. The
# spelling folds apply only to words of five letters or more: on shorter words they merge
# ordinary English (been/bin, seen/sin) far more often than they join romanizations.
FOLDS = ("translit_ee", "translit_oo", "translit_ay", "translit_doubled", "translit_final_h")
TRANSLIT_FILTERS = {
    "translit_marks": {"type": "pattern_replace", "pattern": "[ʿʾ'’‘`]", "replacement": ""},
    "translit_long": {"type": "condition", "filter": list(FOLDS),
                      "script": {"source": "token.getTerm().length() > 4"}},
    "translit_ee": {"type": "pattern_replace", "pattern": "ee", "replacement": "i"},
    "translit_oo": {"type": "pattern_replace", "pattern": "oo", "replacement": "u"},
    "translit_ay": {"type": "pattern_replace", "pattern": "ay", "replacement": "ai"},
    "translit_doubled": {"type": "pattern_replace", "pattern": "(\\p{L})\\1+", "replacement": "$1"},
    "translit_final_h": {"type": "pattern_replace", "pattern": "([aeiou])h$", "replacement": "$1"},
}
ANALYSIS = {
    "filter": TRANSLIT_FILTERS,
    "analyzer": {
        "corpus_phrase": {
            "tokenizer": "standard",
            "filter": ["lowercase", "decimal_digit", "arabic_normalization", "persian_normalization"],
        },
        "translit": {
            "tokenizer": "standard",
            "filter": ["lowercase", "asciifolding", "translit_marks", "translit_long"],
        },
    },
}
TRANSLIT_FIELDS = ("text", "translation", "title_en")


def text_field(name):
    field = {"type": "text", "analyzer": "corpus_phrase", "index_options": "offsets"}
    if name in TRANSLIT_FIELDS:
        field["fields"] = {"translit": {"type": "text", "analyzer": "translit"}}
    return field


SETTINGS = {
    "settings": {
        "number_of_replicas": 0,
        "refresh_interval": "-1",
        "analysis": ANALYSIS,
    },
    "mappings": {
        "dynamic": False,
        "properties": {
            **{name: {"type": "keyword"} for name in KEYWORDS},
            **{name: {"type": "long"} for name in INTEGERS},
            **{name: text_field(name) for name in ("text", "translation", "title", "title_en", "author")},
            # KOL topic vectors from the corpus embeddings service (bge-small-en-v1.5). `flat` is
            # exact search: ES 9 otherwise quantizes, which costs recall at 384 dims.
            "title_vector": {"type": "dense_vector", "dims": 384, "index": True,
                             "similarity": "cosine", "index_options": {"type": "flat"}},
        },
    },
}


def activate(index):
    try:
        active = request("GET", f"/_alias/{ALIAS}")
    except SearchError as exc:
        if exc.status != 404:
            raise
        active = {}
    actions = [
        {"remove": {"index": name, "alias": ALIAS, "must_exist": True}}
        for name in active if name != index
    ]
    actions.append({"add": {"index": index, "alias": ALIAS}})
    result = request("POST", "/_aliases", {"actions": actions})
    if not result.get("acknowledged") or result.get("errors"):
        raise RuntimeError(f"Could not activate {index}")


def bulk(index, lines):
    if not lines:
        return
    result = request("POST", f"/{index}/_bulk", b"".join(lines), timeout=90)
    if result.get("errors"):
        failures = [item["create"] for item in result["items"] if "error" in item["create"]]
        raise RuntimeError(f"Bulk indexing failed for {failures[0].get('_id')}: {failures[0]['error']['type']}")


def publish(index, stream):
    request("PUT", f"/{index}", SETTINGS)
    counts = load(index, stream)
    request("POST", f"/{index}/_refresh", timeout=90)
    if request("GET", f"/{index}/_count")["count"] != sum(counts.values()):
        raise RuntimeError("Elasticsearch document count differs from the export")
    finish(index, counts)


def extend(base, index, stream, replace=None):
    """Copy the active release, add the export's records to the copy, then activate it.

    Used to add a collection without re-exporting the others, whose live records may have
    been patched in place (as the 2026-11-15 YouTube release was). With `replace`, that
    collection's records are deleted from the copy first, so it can be re-exported."""
    if set(request("GET", f"/_alias/{ALIAS}")) != {base}:
        raise ValueError(f"{base} is not the active release")
    before = request("GET", f"/{base}/_count")["count"]
    cloned = request("POST", f"/{base}/_clone/{index}?wait_for_active_shards=all",
                     {"settings": {"index.blocks.write": False, "index.number_of_replicas": 0}}, timeout=180)
    if not cloned.get("acknowledged"):
        raise RuntimeError(f"Could not clone {base}")
    health = request("GET", f"/_cluster/health/{index}?wait_for_status=green&timeout=180s", timeout=190)
    if health["timed_out"] or health["status"] != "green":
        raise RuntimeError(f"{index} did not become healthy")
    backfill = add_translit(index)
    request("PUT", f"/{index}/_mapping", {"properties": SETTINGS["mappings"]["properties"]})
    removed = 0
    if replace:
        pruned = request("POST", f"/{index}/_delete_by_query?refresh=true&conflicts=abort",
                         {"query": {"term": {"collection": replace}}}, timeout=300)
        if pruned.get("failures") or not pruned["deleted"]:
            raise RuntimeError(f"Could not remove the {replace} records from {index}")
        removed = pruned["deleted"]
        print(json.dumps({"removed": {replace: removed}}))
    if backfill:
        reindex_in_place(index)
    counts = load(index, stream)
    request("POST", f"/{index}/_refresh", timeout=90)
    if request("GET", f"/{index}/_count")["count"] != before - removed + sum(counts.values()):
        raise RuntimeError("Elasticsearch document count differs from the base plus the export")
    finish(index, counts)


def add_translit(index):
    """Analysis settings are static, so a copy of a release built before the `translit`
    analyzer must be closed to receive it. Returns True when its records need re-analysing."""
    settings = request("GET", f"/{index}/_settings")[index]["settings"]["index"]
    if "translit" in settings.get("analysis", {}).get("analyzer", {}):
        return False
    request("POST", f"/{index}/_close?wait_for_active_shards=all", timeout=120)
    try:
        request("PUT", f"/{index}/_settings", {"analysis": ANALYSIS}, timeout=60)
    finally:
        request("POST", f"/{index}/_open?wait_for_active_shards=all", timeout=120)
    health = request("GET", f"/_cluster/health/{index}?wait_for_status=green&timeout=180s", timeout=190)
    if health["timed_out"] or health["status"] != "green":
        raise RuntimeError(f"{index} did not reopen healthy")
    return True


REINDEX_BATCH = 100
REINDEX_POLL_SECONDS = 15
REINDEX_MAX_POLLS = 480  # two hours


def reindex_in_place(index):
    """Re-analyse every record of `index` so the subfields just added to the mapping are filled."""
    # Small single-slice batches: passages run to ~100 KB, so the default 1,000-record batch
    # exceeds Elasticsearch's indexing-pressure limit and is rejected.
    started = request("POST", f"/{index}/_update_by_query?conflicts=abort&wait_for_completion=false"
                      f"&scroll_size={REINDEX_BATCH}&refresh=true", {"query": {"match_all": {}}})
    task = started["task"]
    for _ in range(REINDEX_MAX_POLLS):
        status = request("GET", f"/_tasks/{task}")
        if status.get("completed"):
            response = status.get("response", {})
            problem = status.get("error") or (response.get("failures") or [None])[0]
            if problem:
                raise RuntimeError(f"Re-analysing {index} failed: {json.dumps(problem)[:500]}")
            print(json.dumps({"reanalysed": response.get("updated", 0)}))
            return
        time.sleep(REINDEX_POLL_SECONDS)
    request("POST", f"/_tasks/{task}/_cancel")
    raise RuntimeError(f"Re-analysing {index} did not finish in time")


def finish(index, counts):
    request("PUT", f"/{index}/_settings", {"index.blocks.write": True})
    activate(index)
    print(json.dumps({"active_index": index, "counts": counts}))


def load(index, stream):
    batch = []
    size = 0
    counts = Counter()
    manifest = None
    for line in stream:
        row = json.loads(line)
        if manifest is not None:
            raise ValueError("Unexpected content after the export manifest")
        if row.get("type") == "manifest":
            manifest = row
            continue
        if row.get("type") not in ("work", "passage"):
            raise ValueError("Invalid record type")
        if row["collection"] not in ALLOWED_COLLECTIONS:
            raise ValueError(f"Collection {row['collection']} is not public; see EXTRA_COLLECTIONS")
        command = json.dumps({"create": {"_id": row["id"]}}).encode() + b"\n"
        body = line.rstrip(b"\r\n") + b"\n"
        if batch and (size + len(command) + len(body) > 5_000_000 or len(batch) >= 2000):
            bulk(index, batch)
            batch, size = [], 0
        batch.extend((command, body))
        size += len(command) + len(body)
        counts[row["type"]] += 1
    if manifest is None or manifest.get("counts") != counts or not counts["passage"]:
        raise ValueError("Missing or invalid export manifest")
    bulk(index, batch)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--version", help="Import a new version from stdin")
    mode.add_argument("--activate", help="Reactivate a previous version")
    parser.add_argument("--add-to", metavar="BASE_VERSION",
                        help="With --version: copy the active BASE_VERSION and add stdin's records to it")
    parser.add_argument("--replace-collection", metavar="COLLECTION",
                        help="With --add-to: first delete this collection's records from the copy")
    args = parser.parse_args()
    version = args.version or args.activate
    for name in filter(None, (version, args.add_to)):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", name):
            parser.error("Use a version such as 2026-11-11-a")
    if args.add_to and not args.version:
        parser.error("--add-to needs --version")
    if args.replace_collection and not args.add_to:
        parser.error("--replace-collection needs --add-to")
    index = PREFIX + version
    if args.add_to:
        extend(PREFIX + args.add_to, index, sys.stdin.buffer, replace=args.replace_collection)
        return
    if args.activate:
        settings = request("GET", f"/{index}/_settings")
        if settings[index]["settings"]["index"].get("blocks", {}).get("write") != "true":
            raise ValueError("Only completed releases can be activated")
        activate(index)
        print(f"Activated {index}")
    else:
        publish(index, sys.stdin.buffer)


if __name__ == "__main__":
    main()
