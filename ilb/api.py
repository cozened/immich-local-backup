# SPDX-License-Identifier: AGPL-3.0-only
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from .control import checkpoint
from .storage import BackupError, SourceChanged


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, url, key):
        try:
            parsed = urllib.parse.urlsplit(url)
            port = parsed.port  # urlsplit otherwise accepts nonnumeric/out-of-range ports.
            if (any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)
                    or parsed.scheme not in ("https", "http") or not parsed.hostname
                    or "\\" in parsed.netloc or parsed.username or parsed.password
                    or parsed.query or parsed.fragment or port == 0
                    or parsed.path.rstrip("/") not in ("", "/api")):
                raise ValueError()
        except (ValueError, UnicodeError):
            raise BackupError("Invalid server URL. Enter http:// or https:// followed by the full server address and, if needed, a valid port.") from None
        # HTTP must be explicitly selected for a trusted local self-hosted server.
        self.base = url.rstrip("/")
        if not self.base.endswith("/api"):
            self.base += "/api"
        self.key = key
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, path, data=None):
        payload = None if data is None else json.dumps(data).encode()
        req = urllib.request.Request(self.base + path, data=payload, headers={
            "x-api-key": self.key, "Accept": "application/json", "Content-Type": "application/json"})
        for attempt in range(4):
            checkpoint()
            try:
                with self.opener.open(req, timeout=60) as response:
                    raw = response.read(32 * 1024 * 1024 + 1)
                    if len(raw) > 32 * 1024 * 1024:
                        raise BackupError("API response exceeded safety limit")
                    return json.loads(raw)
            except urllib.error.HTTPError as exc:
                code = exc.code
                retry_after = exc.headers.get("Retry-After", "0") if exc.headers else "0"
                exc.close()
                if attempt < 3 and (code == 429 or code >= 500):
                    delay = min(30, max(2**attempt, int(retry_after) if retry_after.isdigit() else 0))
                    time.sleep(delay)
                    continue
                raise BackupError(f"Immich API HTTP {code} at {path}; check permissions/server") from None
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt < 3:
                    time.sleep(2**attempt)
                    continue
                raise BackupError("Immich API connection, TLS or timeout failure") from None
            except ValueError:
                raise BackupError("Immich API JSON failure") from None

    def identity(self):
        data = self.request("/users/me")
        if not isinstance(data, dict) or not valid_id(data.get("id", "")):
            raise BackupError("Invalid account identity response")
        return data["id"]

    def inventory(self, progress=None, *, owner_id=None):
        if owner_id is not None and not valid_id(owner_id):
            raise BackupError('Invalid inventory account identity')
        found = {}
        page = 1
        seen = set()
        for _ in range(100000):
            if page in seen:
                raise BackupError("Server repeated a pagination token")
            seen.add(page)
            result = self.request("/search/metadata", {
                "page": page, "size": 1000, "withDeleted": False,
                "withExif": True, "withPeople": True,
            })
            try:
                assets = result["assets"]
                items = assets["items"]
                if not isinstance(items, list) or "nextPage" not in assets:
                    raise ValueError()
                for asset in items:
                    if asset.get("isTrashed"):
                        continue
                    if owner_id is not None:
                        owner = asset.get('ownerId')
                        if not valid_id(owner):
                            raise BackupError('Source did not identify the media owner; cannot verify account coverage')
                        # Immich metadata search can include partners shown in
                        # the timeline. Each configured account backs up its own.
                        if owner.casefold() != owner_id.casefold():
                            continue
                    if not valid_id(asset.get("id", "")) or not isinstance(asset.get("checksum"), str):
                        raise ValueError()
                    name = asset.get("originalFileName", "")
                    if not name or name.startswith(".") or "/" in name or "\\" in name or name.endswith((".part", ".json")):
                        raise BackupError("Source contains an unsafe/reserved filename")
                    if asset["id"] in found:
                        raise SourceChanged("Source repeated an asset during inventory; retry after activity settles")
                    found[asset["id"]] = asset
                if progress:
                    progress(page, len(found))
                next_page = assets["nextPage"]
                if next_page in (None, ""):
                    return found
                page = int(next_page)
                if page <= 0:
                    raise ValueError()
            except (KeyError, TypeError, ValueError, AttributeError):
                raise BackupError("Unexpected Immich inventory schema") from None
        raise BackupError("Pagination exceeded safety limit")


def valid_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value))


def signature(inventory):
    return {key: (item["checksum"], item.get("updatedAt"), item.get("originalFileName"),
                  item.get("fileCreatedAt"), item.get("livePhotoVideoId")) for key, item in inventory.items()}
