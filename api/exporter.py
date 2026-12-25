"""Write the active release to stdout, in the form indexer.py imports. Only reads."""

import json
import sys
from collections import Counter

from elastic import ALIAS, ALLOWED_COLLECTIONS, request

BATCH = 500
KEEP_ALIVE = "5m"
QUERY = {"terms": {"collection": ALLOWED_COLLECTIONS}}


def pages(pit):
    """Every hit of one point in time, a batch at a time. Each answer may rename the point in time."""
    body = {
        "size": BATCH,
        "query": QUERY,
        "sort": [{"_shard_doc": "asc"}],
        "track_total_hits": False,
        "pit": pit,
        "_source": {"exclude_vectors": False},  # left out by default, which would break topic search
    }
    while True:
        result = request("POST", "/_search", body, timeout=90)
        pit["id"] = result["pit_id"]
        if result["timed_out"] or result["_shards"]["failed"]:
            raise RuntimeError("The search engine returned an incomplete batch")
        hits = result["hits"]["hits"]
        if not hits:
            return
        yield hits
        body["search_after"] = hits[-1]["sort"]


def export(out):
    """The manifest comes last, so the importer refuses a copy that stopped early."""
    (index,) = request("GET", f"/_alias/{ALIAS}")
    expected = request("POST", f"/{index}/_count", {"query": QUERY})["count"]
    pit = {"id": request("POST", f"/{index}/_pit?keep_alive={KEEP_ALIVE}")["id"], "keep_alive": KEEP_ALIVE}
    counts = Counter()
    try:
        for hits in pages(pit):
            for hit in hits:
                row = hit["_source"]
                out.write(json.dumps(row, ensure_ascii=False).encode() + b"\n")
                counts[row["type"]] += 1
    finally:
        request("DELETE", "/_pit", {"id": pit["id"]})
    if sum(counts.values()) != expected:
        raise RuntimeError(f"Read {sum(counts.values())} records of {expected}")
    out.write(json.dumps({"type": "manifest", "counts": counts}).encode() + b"\n")
    out.flush()
    print(json.dumps({"exported": index, "counts": counts}), file=sys.stderr)


if __name__ == "__main__":
    export(sys.stdout.buffer)
