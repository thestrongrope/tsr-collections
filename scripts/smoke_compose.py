"""Start the stack as a throwaway Compose project, import a synthetic release and check the API."""

import json
import os
import secrets
import subprocess
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "/api/v1"
TRUSTED = "https://www.thestrongrope.com"
WORK = {"id": "test:work", "type": "work", "collection": "kol", "source": "kol"}
PASSAGE = {**WORK, "id": "test:passage", "type": "passage", "work_id": WORK["id"],
           "language": "en", "text": "A synthetic corpus passage."}
MANIFEST = {"type": "manifest", "counts": {"work": 1, "passage": 1}}


def caller(base):
    def call(path, status=200, *, body=None, **headers):
        data = json.dumps(body).encode() if body is not None else None
        request = Request(base + path, data, {"Content-Type": "application/json", **headers})
        try:
            with urlopen(request, timeout=15) as response:
                found, payload, answer = response.status, response.read(), response.headers
        except HTTPError as exc:
            with exc:
                found, payload, answer = exc.code, exc.read(), exc.headers
        assert found == status, (path, status, found, payload[:300])
        return payload, answer

    return call


def check_empty(call):
    schema = json.loads(call(PREFIX + "/openapi.json")[0])
    assert schema["info"]["title"] == "TSR Collections API"
    call(PREFIX + "/healthz", 503)


def check_release(call):
    assert json.loads(call(PREFIX + "/healthz")[0])["release"] == "tsr-corpus-release-synthetic"
    assert [c["id"] for c in json.loads(call(PREFIX + "/collections")[0])["items"]] == ["kol"]
    payload, headers = call(PREFIX + "/search?q=synthetic", Origin=TRUSTED)
    items = json.loads(payload)["items"]
    assert [item["id"] for item in items] == [PASSAGE["id"]]
    assert "<mark>synthetic</mark>" in items[0]["snippets"]["text"][0]
    assert headers["Access-Control-Allow-Origin"] == TRUSTED
    assert b"<mark>synthetic</mark>" in call("/reader/search?q=synthetic")[0]
    assert PASSAGE["text"].encode() in call("/reader/passages/" + PASSAGE["id"])[0]
    batch = json.loads(call(PREFIX + "/passages/batch", body={"ids": [PASSAGE["id"], "missing"]})[0])["items"]
    assert [item["data"] and item["data"]["id"] for item in batch] == [PASSAGE["id"], None]


def main():
    compose = ["docker", "compose", "-p", "collections-smoke-" + secrets.token_hex(4),
               "-f", "docker-compose.yml", "-f", "docker-compose.local.yml", "--profile", "tools"]
    env = {**os.environ, "COLLECTIONS_PORT": "0"}

    def run(*args, **kwargs):
        return subprocess.run([*compose, *args], cwd=ROOT, env=env, check=True, timeout=900, **kwargs)

    try:
        run("build")
        run("up", "--no-build", "--wait", "--wait-timeout", "300",
            "collections-search", "collections-embeddings", "collections-api")
        address = run("port", "collections-api", "8000", capture_output=True, text=True).stdout.strip()
        call = caller("http://" + address)
        check_empty(call)
        release = "".join(json.dumps(row) + "\n" for row in (WORK, PASSAGE, MANIFEST))
        run("run", "--rm", "--no-deps", "-T", "collections-indexer", "--version", "synthetic",
            input=release, text=True)
        check_release(call)
        copy = run("run", "--rm", "--no-deps", "-T", "--entrypoint", "python", "collections-indexer", "exporter.py",
                   stdout=subprocess.PIPE, text=True).stdout
        assert [json.loads(line) for line in copy.splitlines()] == [WORK, PASSAGE, MANIFEST], copy
        print("Passed: public API, browser access rules, release import, search, reader pages and export.")
    finally:
        run("down", "--volumes")


if __name__ == "__main__":
    main()
