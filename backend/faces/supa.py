"""Minimal Supabase client over httpx (PostgREST, Storage, Auth), in the style of embedding/*.py."""

from __future__ import annotations

from pathlib import Path

import httpx


def env_from_dotenv(path: str | Path = ".env") -> dict[str, str]:
    env = {}
    p = Path(path)
    if not p.exists():
        return env
    for line in p.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


class Supa:
    """Service-role client. Never hand this key to a browser."""

    def __init__(self, url: str, service_key: str):
        self.url = url.rstrip("/")
        self.key = service_key
        self.http = httpx.Client(timeout=30, headers={"apikey": service_key, "Authorization": f"Bearer {service_key}"})

    def user_id(self, access_token: str) -> str | None:
        """The auth.users id behind a browser session token, or None if it is not valid."""
        r = httpx.get(f"{self.url}/auth/v1/user", timeout=10,
                      headers={"apikey": self.key, "Authorization": f"Bearer {access_token}"})
        return r.json().get("id") if r.status_code == 200 else None

    def rpc(self, fn: str, args: dict):
        r = self.http.post(f"{self.url}/rest/v1/rpc/{fn}", json=args)
        r.raise_for_status()
        return r.json() if r.content else None

    def select(self, table: str, params: dict, range_: tuple[int, int] | None = None) -> list[dict]:
        headers = {"Range": f"{range_[0]}-{range_[1]}"} if range_ else {}
        r = self.http.get(f"{self.url}/rest/v1/{table}", params=params, headers=headers)
        r.raise_for_status()
        return r.json()

    def select_all(self, table: str, params: dict, page: int = 1000) -> list[dict]:
        out, start = [], 0
        while True:
            rows = self.select(table, params, (start, start + page - 1))
            out += rows
            if len(rows) < page:
                return out
            start += page

    def insert(self, table: str, rows: list[dict] | dict, upsert_on: str | None = None) -> None:
        params, prefer = {}, "return=minimal"
        if upsert_on:
            params["on_conflict"] = upsert_on
            prefer += ",resolution=merge-duplicates"
        r = self.http.post(f"{self.url}/rest/v1/{table}", json=rows, params=params, headers={"Prefer": prefer})
        r.raise_for_status()

    def upload(self, bucket: str, path: str, data: bytes, content_type: str) -> None:
        r = self.http.post(f"{self.url}/storage/v1/object/{bucket}/{path}", content=data,
                           headers={"Content-Type": content_type, "x-upsert": "true"})
        r.raise_for_status()
