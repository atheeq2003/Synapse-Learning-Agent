"""Where export archives are kept: one interface, two adapters.

`S3Store` talks to any S3-compatible bucket (Amazon S3 on the hosted instance; `S3_ENDPOINT_URL`
for another store). Requests are SigV4-presigned (`core.sigv4`) and sent with httpx, so there is
no SDK. `LocalStore` keeps files in a folder (self-host); its download links are HMAC-signed
URLs to `GET /v1/exports/files/{key}` (`core.exports.link_valid`).

Only the export job and the download routes use this module. A key is `storage_key` of the row:
it names the export, not the user.
"""

import asyncio
import os
import re
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Final, Protocol
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx

from synapse.memory.core import exports as rules
from synapse.memory.core.sigv4 import presign_path
from synapse.platform.settings import Settings, SettingsError

# Presigned upload and delete requests live this long; a download link lives LINK_SECONDS.
REQUEST_SECONDS: Final = 300
_KEY: Final = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.json")
_KEY_SUFFIX: Final = ".json"


def is_storage_key(key: str) -> bool:
    """True only for the exact shape `storage_key` makes: a UUID and `.json`, nothing else."""
    return _KEY.fullmatch(key) is not None


def _unlink(path: Path) -> None:
    path.unlink(missing_ok=True)


class ObjectStore(Protocol):
    async def put(self, key: str, body: bytes, *, now: datetime) -> None: ...

    async def delete(self, key: str, *, now: datetime) -> None: ...

    def download_url(self, key: str, *, now: datetime) -> str: ...


class S3Store:
    """Objects in one bucket, addressed path-style: `{endpoint}/{bucket}/{key}`."""

    def __init__(
        self,
        *,
        endpoint: str,
        bucket: str,
        region: str,
        access_key: str,
        secret_key: str,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._endpoint = endpoint.rstrip("/")
        self._bucket = bucket
        self._region = region
        self._access_key = access_key
        self._secret_key = secret_key
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(30.0))

    def _url(self, method: str, key: str, *, now: datetime, seconds: int) -> str:
        parts = urlsplit(self._endpoint)
        path = f"/{self._bucket}/{key}"
        signed = presign_path(
            method=method,
            host=parts.netloc,
            path=path,
            access_key=self._access_key,
            secret_key=self._secret_key,
            region=self._region,
            expires_seconds=seconds,
            now=now,
        )
        return f"{parts.scheme}://{parts.netloc}{signed}"

    async def put(self, key: str, body: bytes, *, now: datetime) -> None:
        url = self._url("PUT", key, now=now, seconds=REQUEST_SECONDS)
        response = await self._client.put(
            url, content=body, headers={"Content-Type": "application/json"}
        )
        response.raise_for_status()

    async def delete(self, key: str, *, now: datetime) -> None:
        url = self._url("DELETE", key, now=now, seconds=REQUEST_SECONDS)
        response = await self._client.delete(url)
        if response.status_code != 404:  # already gone is done
            response.raise_for_status()

    def download_url(self, key: str, *, now: datetime) -> str:
        return self._url("GET", key, now=now, seconds=rules.LINK_SECONDS)


class LocalStore:
    """Archives as files in one folder. Writes go to a temporary name first, then rename, so a
    reader never sees half an archive."""

    def __init__(self, root: Path, *, base_url: str, secret: bytes) -> None:
        self._root = root
        self._base_url = base_url.rstrip("/")
        self._secret = secret

    def _path(self, key: str) -> Path:
        # Only a key of the exact export shape. The file name is rebuilt from the parsed UUID, so
        # no part of the request text reaches the path: it is always one file in the store folder.
        if not is_storage_key(key):
            raise ValueError("not an export key")
        return self._root / f"{UUID(key.removesuffix(_KEY_SUFFIX))}{_KEY_SUFFIX}"

    async def put(self, key: str, body: bytes, *, now: datetime) -> None:
        await asyncio.to_thread(self._write, self._path(key), body)

    def _write(self, path: Path, body: bytes) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
        with temporary.open("wb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)

    async def delete(self, key: str, *, now: datetime) -> None:
        await asyncio.to_thread(_unlink, self._path(key))

    def download_url(self, key: str, *, now: datetime) -> str:
        expires = int(now.timestamp()) + rules.LINK_SECONDS
        signature = rules.link_signature(self._secret, key, expires)
        return f"{self._base_url}/v1/exports/files/{key}?expires={expires}&sig={signature}"

    def file_for_link(
        self, key: str, expires: int, signature: str, *, now: datetime
    ) -> Path | None:
        """The file a signed link points at, or None when the link is not valid (wrong key or
        signature, or past its time)."""
        try:
            path = self._path(key)
        except ValueError:
            return None
        if not rules.link_valid(self._secret, key, expires, signature, int(now.timestamp())):
            return None
        return path if path.is_file() else None


async def remove_archives(store: ObjectStore, keys: Iterable[str], *, now: datetime) -> list[str]:
    """Delete each archive file and return the keys removed. Account deletion and memory reset
    both use this, so the removal and the re-check against new archives live in one place."""
    removed: list[str] = []
    for key in keys:
        await store.delete(key, now=now)
        removed.append(key)
    return removed


def new_archives(current: Iterable[str], removed: Iterable[str]) -> set[str]:
    """Archive keys that exist now but were not removed: an archive made after the removal."""
    return set(current) - set(removed)


def _needed(value: str | None, name: str) -> str:
    if value is None or not value:
        raise SettingsError(f"Missing setting {name}. See .env.example.")
    return value


def build_store(settings: Settings) -> ObjectStore | LocalStore:
    """The store the settings name. Called once per process."""
    if settings.export_store == "s3":
        secret = settings.s3_secret_access_key
        return S3Store(
            endpoint=settings.s3_endpoint_url or f"https://s3.{settings.s3_region}.amazonaws.com",
            bucket=_needed(settings.s3_bucket, "S3_BUCKET"),
            region=settings.s3_region,
            access_key=_needed(settings.s3_access_key_id, "S3_ACCESS_KEY_ID"),
            secret_key=_needed(
                None if secret is None else secret.get_secret_value(), "S3_SECRET_ACCESS_KEY"
            ),
        )
    link_secret = settings.export_link_secret
    return LocalStore(
        Path(settings.export_local_dir),
        base_url=_needed(settings.api_base_url, "API_BASE_URL"),
        secret=_needed(
            None if link_secret is None else link_secret.get_secret_value(), "EXPORT_LINK_SECRET"
        ).encode(),
    )
