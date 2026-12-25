# TSR Collections

The public, read-only API for The Strong Rope's text collections: narrations, tafsir, history, fiqh, and
lecture transcripts, searchable in Arabic, Persian and English. No key is needed.

- **For AI agents:** <https://hadith.ahlebaytrepo.com/api/v1/agents.md>
- **API reference:** <https://hadith.ahlebaytrepo.com/api/v1/docs>
- **What it holds today:** <https://hadith.ahlebaytrepo.com/api/v1/collections>

## What is where

| Folder | What it is |
|---|---|
| `api/` | the API (`api.py`), the release importer (`indexer.py`) and the instructions for AI agents (`agents.md`) |
| `embeddings/` | the small service that lets topics be searched by meaning |
| `scripts/smoke_compose.py` | starts a throwaway stack with a synthetic release and checks it |
| `scripts/smoke.py` | checks a running API that holds the full release |

## Run the checks

You need Docker and [uv](https://docs.astral.sh/uv/).

```sh
cd api && uv run pytest
uv run --project api ruff check .
python3 scripts/smoke_compose.py
```

## Run it locally

```sh
docker compose -f docker-compose.yml -f docker-compose.local.yml up --build --wait
```

The API is then on <http://127.0.0.1:8788/api/v1/docs>. Data routes answer 503 until a release is imported.

## Data

**The texts are not in this repository, and must not be added to it.** The API serves a *release*: one file of
JSON lines, one line per work or passage, ending with a line of counts. A release is imported with:

```sh
docker compose --profile tools run --rm -T collections-indexer --version <name> < release.ndjson
```

The importer checks the counts before it switches the API to the new release. Go back to an earlier one with
`--activate <name>`. Only the five public collections are accepted and served; a private edition names any
others in `EXTRA_COLLECTIONS`.

## Contributing

Open a pull request against `main`. The checks must pass, and a maintainer reviews every change.

## Licence

The code is under the [GNU AGPL v3](LICENSE). The licence does not cover the texts the API serves, which
belong to their own sources; each record names its source.
