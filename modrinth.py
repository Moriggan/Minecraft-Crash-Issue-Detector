"""Opt-in Modrinth v2 lookups and bounded downloads from its HTTPS CDN."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

USER_AGENT = "Moriggan/Minecraft-Crash-Issue-Detector/2.0 (github.com/Moriggan/Minecraft-Crash-Issue-Detector)"
API = "https://api.modrinth.com/v2/"
MAX_JAR = 512 * 1024 * 1024
MAX_JSON = 24 * 1024 * 1024
ID = re.compile(r"[A-Za-z0-9]{1,32}")
SHA512 = re.compile(r"[a-f0-9]{128}")


def jar_name(value: str, disabled=False) -> str:
    """Only plain, portable filenames. Exclude path separators, streams and device names."""
    if not isinstance(value, str) or not 4 < len(value) <= 220:
        raise ValueError("Invalid JAR filename.")
    suffixes = (".jar", ".jar.disabled") if disabled else (".jar",)
    if (
        not value.lower().endswith(suffixes)
        or value[0] in " ."
        or re.search(r'[\x00-\x1f<>:"/\\|?*\u202a-\u202e\u2066-\u2069]', value)
        or re.fullmatch(
            r"CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³]", value.split(".")[0].rstrip(), re.IGNORECASE
        )
    ):
        raise ValueError("Unsupported or unsafe JAR filename.")
    return value


def digest(path: Path) -> str:
    state = hashlib.sha512()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            state.update(chunk)
    return state.hexdigest()


@dataclass(frozen=True)
class Package:
    project: str
    version_id: str
    version: str
    name: str
    url: str
    sha512: str
    size: int

    def validate(self):
        jar_name(self.name)
        url = urlsplit(self.url)
        if (
            not ID.fullmatch(self.project)
            or not ID.fullmatch(self.version_id)
            or url.scheme != "https"
            or url.netloc != "cdn.modrinth.com"
            or not url.path.startswith(f"/data/{self.project}/versions/")
            or ".." in url.path.split("/")
            or url.query
            or url.fragment
            or not SHA512.fullmatch(self.sha512)
            or type(self.size) is not int
            or not 0 < self.size <= MAX_JAR
        ):
            raise ValueError("Unverified Modrinth file, URL, checksum or size.")

    @classmethod
    def from_version(cls, version: dict):
        files = [f for f in version["files"] if f["filename"].lower().endswith(".jar")]
        primary = [f for f in files if f.get("primary")] or files
        if len(primary) != 1:
            raise ValueError("No unambiguous primary JAR.")
        item = primary[0]
        package = cls(
            version["project_id"],
            version["id"],
            version["version_number"],
            item["filename"],
            item["url"],
            item["hashes"]["sha512"],
            item["size"],
        )
        package.validate()
        return package


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Modrinth:
    def __init__(self):
        self.http = build_opener(NoRedirects())

    def _json(self, endpoint, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = Request(
            API + endpoint,
            data=data,
            headers={
                "User-Agent": USER_AGENT,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        with self.http.open(req, timeout=15) as response:
            body = response.read(MAX_JSON + 1)
        if len(body) > MAX_JSON:
            raise ValueError("Modrinth returned too much metadata. Try a smaller mod set.")
        return json.loads(body)

    def identify(self, hashes: list[str]) -> dict:
        found = {}
        for start in range(0, len(hashes), 64):
            batch = hashes[start : start + 64]
            result = self._json("version_files", {"hashes": batch, "algorithm": "sha512"})
            for key in batch:
                version = result.get(key)
                if version and any(
                    item.get("hashes", {}).get("sha512") == key for item in version.get("files", [])
                ):
                    found[key] = version
        return found

    def releases(self, project: str, game: str, loader: str) -> list[dict]:
        if not ID.fullmatch(project):
            raise ValueError("Invalid Modrinth project ID.")
        query = urlencode(
            {
                "loaders": json.dumps([loader]),
                "game_versions": json.dumps([game]),
                "include_changelog": "false",
            }
        )
        try:
            versions = self._json(f"project/{project}/version?{query}")
        except HTTPError as error:
            if error.code == 404:
                return []
            raise
        return sorted(
            [
                v
                for v in versions
                if v["project_id"] == project
                and v["version_type"] == "release"
                and v.get("status") == "listed"
                and game in v["game_versions"]
                and loader in v["loaders"]
            ],
            key=lambda v: v["date_published"],
            reverse=True,
        )

    def download(self, package: Package, target: Path):
        package.validate()
        request = Request(package.url, headers={"User-Agent": USER_AGENT})
        total = 0
        with self.http.open(request, timeout=30) as response, target.open("xb") as stream:
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > package.size:
                    raise ValueError(f"Download too large for {package.name}.")
                stream.write(chunk)
        if total != package.size or digest(target) != package.sha512:
            raise ValueError(
                f"Download did not match Modrinth's SHA-512 or size for {package.name}."
            )
