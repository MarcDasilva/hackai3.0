"""Pull works for the training scopes from OpenAlex into data/raw/*.jsonl.

Sliced by (scope, year) so each query stays under the 10k-result limit of
page-number paging. Uses cursor paging when OPENALEX_API_KEY is set.
Resumable: a finished (scope, year) slice is recorded in data/raw/_done.txt.

Usage:  uv run python -m embedding.openalex_pull [--scopes gnn,drug_ml] [--years 2014-2026]
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

import httpx

BASE = "https://api.openalex.org/works"
RAW_DIR = Path("data/raw")

# OpenAlex filters per scope. Topic IDs looked up via /topics?search=...
SCOPES: dict[str, str] = {
    # Advanced Graph Neural Networks (subfield: Artificial Intelligence)
    "gnn": "primary_topic.id:T11273",
    # Computational Drug Discovery Methods, restricted to works also tagged with AI
    "drug_ml": "primary_topic.id:T10211,topics.subfield.id:1702",
    # Single-cell and spatial transcriptomics (computational biology side)
    "single_cell": "primary_topic.id:T11289",
}

SELECT = "id,title,publication_year,type,authorships,primary_location,primary_topic,topics"
PER_PAGE = 100


def _params(filter_: str, key: str | None) -> dict:
    p = {"filter": filter_, "select": SELECT, "per_page": PER_PAGE}
    if key:
        p["api_key"] = key
    return p


def _get(client: httpx.Client, params: dict) -> dict:
    for attempt in range(6):
        r = client.get(BASE, params=params)
        if r.status_code == 429 or r.status_code >= 500:
            wait = 2 ** attempt
            print(f"  HTTP {r.status_code}, retry in {wait}s: {r.text[:200]}")
            time.sleep(wait)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError(f"giving up after retries: {params.get('filter')}")


def slim(work: dict) -> dict:
    """Keep only what the pipeline uses."""
    loc = work.get("primary_location") or {}
    src = loc.get("source") or {}
    pt = work.get("primary_topic") or {}
    return {
        "id": work["id"].rsplit("/", 1)[-1],
        "title": work.get("title"),
        "year": work.get("publication_year"),
        "type": work.get("type"),
        "venue": src.get("display_name"),
        "primary_topic": pt.get("display_name"),
        "topics": [t["display_name"] for t in (work.get("topics") or [])][:3],
        "authors": [
            {
                "id": (a.get("author") or {}).get("id", "").rsplit("/", 1)[-1],
                "pos": a.get("author_position"),
                "inst": [
                    {"name": i.get("display_name"), "country": i.get("country_code")}
                    for i in (a.get("institutions") or [])
                ][:1],
            }
            for a in (work.get("authorships") or [])
            if (a.get("author") or {}).get("id")
        ],
    }


def pull_slice(client: httpx.Client, scope: str, year: int, key: str | None, out) -> int:
    filter_ = f"{SCOPES[scope]},publication_year:{year}"
    n = 0
    if key:
        params = _params(filter_, key) | {"cursor": "*"}
        while True:
            data = _get(client, params)
            for w in data["results"]:
                out.write(json.dumps(slim(w)) + "\n")
                n += 1
            nxt = data["meta"].get("next_cursor")
            if not nxt or not data["results"]:
                break
            params["cursor"] = nxt
    else:
        page = 1
        while page * PER_PAGE <= 10_000:
            data = _get(client, _params(filter_, None) | {"page": page})
            for w in data["results"]:
                out.write(json.dumps(slim(w)) + "\n")
                n += 1
            if len(data["results"]) < PER_PAGE:
                break
            page += 1
            time.sleep(0.15)  # stay well under 10 req/s
        if data["meta"]["count"] > 10_000:
            print(f"  WARNING {scope} {year}: {data['meta']['count']} works, only first 10k pulled (set OPENALEX_API_KEY)")
    return n


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scopes", default="gnn,drug_ml")
    ap.add_argument("--years", default="2014-2026")
    args = ap.parse_args()

    key = os.environ.get("OPENALEX_API_KEY")
    print("OpenAlex key:", "set" if key else "NOT set (shared $0.10/day budget, page paging)")
    y0, y1 = map(int, args.years.split("-"))
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    done_path = RAW_DIR / "_done.txt"
    done = set(done_path.read_text().split()) if done_path.exists() else set()

    with httpx.Client(timeout=60, headers={"User-Agent": "hackai-embedding/0.1"}) as client:
        for scope in args.scopes.split(","):
            for year in range(y0, y1 + 1):
                tag = f"{scope}:{year}"
                if tag in done:
                    continue
                path = RAW_DIR / f"{scope}_{year}.jsonl"
                with path.open("w", encoding="utf-8") as out:
                    n = pull_slice(client, scope, year, key, out)
                with done_path.open("a") as f:
                    f.write(tag + "\n")
                print(f"{tag}: {n} works")


if __name__ == "__main__":
    main()
