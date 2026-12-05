"""An update package: a zip with a manifest, the manifest's Ed25519 signature, and the files.

    manifest.json     {"format":1, "version":"1.2.0", "created":"...", "files":{path:{sha256,size}}, "delete":[path]}
    manifest.sig      64-byte signature of the exact bytes of manifest.json (hex text)
    payload/<path>    one member per file in the manifest, and no others

The person who releases keeps the private key off this computer; this computer holds only the public key
(deploy/update/trusted_public.key).  Everything is checked before a single file is written: the signature,
every hash, every path, the sizes.  A package that fails any check is refused whole.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import stat
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

FORMAT = 1
ALLOWED_TOP = ("floormon/", "scripts/", "docs/")
ALLOWED_FILES = ("requirements.txt",)
FORBIDDEN_PREFIX = ("floormon/update/",)        # the updater is never replaced by an update (it must be able to undo one)
FORBIDDEN_PARTS = {".git", ".venv", "data", "secrets", "__pycache__", "node_modules"}
ALLOWED_SUFFIX = {".py", ".ps1", ".sh", ".md", ".txt", ".json", ".html", ".css", ".js", ".svg", ".sql", ".toml", ".yml", ".cmd", ".rs"}
MAX_FILES = 3000
MAX_FILE = 8 * 1024 * 1024
MAX_TOTAL = 150 * 1024 * 1024
VERSION_RE = re.compile(r"^\d{1,4}(\.\d{1,4}){0,3}$")


class PackageError(Exception):
    """A reason a package is refused, as a short code (never package content)."""


def version_tuple(text: str) -> tuple[int, ...]:
    if not isinstance(text, str) or not VERSION_RE.match(text):
        raise PackageError("version_bad")
    return tuple(int(part) for part in text.split("."))


def check_path(rel: object) -> str:
    """The path must stay inside the allowed folders; this is the only gate for names from a package."""
    if not isinstance(rel, str) or not rel or len(rel) > 200 or "\\" in rel or "\x00" in rel or ":" in rel:
        raise PackageError("path_bad")
    pure = PurePosixPath(rel)
    if pure.is_absolute() or any(part in ("", ".", "..") for part in rel.split("/")):
        raise PackageError("path_bad")
    if any(part.lower() in FORBIDDEN_PARTS or part.startswith(".") or part.endswith((" ", ".")) for part in pure.parts):
        raise PackageError("path_forbidden")
    if rel.lower().startswith(FORBIDDEN_PREFIX):
        raise PackageError("path_forbidden")
    if not (rel in ALLOWED_FILES or rel.startswith(ALLOWED_TOP)):
        raise PackageError("path_outside")
    if pure.suffix.lower() not in ALLOWED_SUFFIX:
        raise PackageError("file_type")
    return rel


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_public_key(path: Path) -> Ed25519PublicKey:
    try:
        return Ed25519PublicKey.from_public_bytes(bytes.fromhex(Path(path).read_text(encoding="ascii").strip()))
    except (OSError, ValueError):
        raise PackageError("key_unreadable") from None


def load_private_key(path: Path) -> Ed25519PrivateKey:
    try:
        return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(Path(path).read_text(encoding="ascii").strip()))
    except (OSError, ValueError):
        raise PackageError("key_unreadable") from None


def make_keypair() -> tuple[str, str]:
    """(private hex, public hex)."""
    from cryptography.hazmat.primitives import serialization
    key = Ed25519PrivateKey.generate()
    raw = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return raw.hex(), pub.hex()


def build(files: dict[str, bytes], version: str, out: Path, private_key: Ed25519PrivateKey, delete: list[str] | None = None) -> None:
    version_tuple(version)
    manifest = {"format": FORMAT, "version": version, "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "files": {check_path(rel): {"sha256": _digest(data), "size": len(data)} for rel, data in sorted(files.items())},
                "delete": sorted(check_path(rel) for rel in (delete or []))}
    body = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", body)
        archive.writestr("manifest.sig", private_key.sign(body).hex())
        for rel, data in sorted(files.items()):
            archive.writestr("payload/" + rel, data)


class Package:
    """A verified package.  Only ``verify`` makes one."""

    def __init__(self, manifest: dict, files: dict[str, bytes]) -> None:
        self.manifest = manifest
        self.files = files

    @property
    def version(self) -> str:
        return self.manifest["version"]

    @property
    def delete(self) -> list[str]:
        return list(self.manifest["delete"])


def verify(path: Path, public_key: Ed25519PublicKey) -> Package:
    try:
        archive = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile):
        raise PackageError("not_a_package") from None
    with archive:
        infos = archive.infolist()
        names = [i.filename for i in infos]
        if len(names) != len(set(names)) or len(names) > MAX_FILES + 2:
            raise PackageError("members_bad")
        for info in infos:
            if info.is_dir() or stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 0x1:
                raise PackageError("member_kind")
            if info.file_size > MAX_FILE:
                raise PackageError("file_too_big")
        if sum(i.file_size for i in infos) > MAX_TOTAL:
            raise PackageError("too_big")
        if "manifest.json" not in names or "manifest.sig" not in names:
            raise PackageError("unsigned")
        body = _read(archive, "manifest.json")
        try:
            public_key.verify(bytes.fromhex(_read(archive, "manifest.sig").decode("ascii").strip()), body)
        except (InvalidSignature, ValueError, UnicodeDecodeError):
            raise PackageError("signature_bad") from None
        try:
            manifest = json.loads(body.decode("utf-8"))
        except ValueError:
            raise PackageError("manifest_bad") from None
        if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
            raise PackageError("manifest_bad")
        version_tuple(manifest.get("version"))
        listed, delete = manifest.get("files"), manifest.get("delete")
        if not isinstance(listed, dict) or not isinstance(delete, list) or len(listed) > MAX_FILES:
            raise PackageError("manifest_bad")
        for rel in delete:
            check_path(rel)
        if set(names) != {"manifest.json", "manifest.sig", *("payload/" + check_path(rel) for rel in listed)}:
            raise PackageError("members_differ")        # a member the manifest does not list, or the other way round
        if set(delete) & set(listed):
            raise PackageError("manifest_bad")
        files: dict[str, bytes] = {}
        for rel, entry in listed.items():
            data = _read(archive, "payload/" + rel)
            if not isinstance(entry, dict) or entry.get("size") != len(data) or entry.get("sha256") != _digest(data):
                raise PackageError("hash_differs")
            files[rel] = data
        return Package(manifest, files)


def _read(archive: zipfile.ZipFile, name: str) -> bytes:
    """Read one member, never more than its declared size (the declared size is bounded above)."""
    info = archive.getinfo(name)
    with archive.open(info) as handle:
        data = handle.read(info.file_size + 1)
    if len(data) != info.file_size:
        raise PackageError("hash_differs")
    return data


def collect(root: Path, tracked: list[str]) -> dict[str, bytes]:
    """The files of a release, from a list of repository paths (only those the rules allow)."""
    out: dict[str, bytes] = {}
    for rel in tracked:
        try:
            check_path(rel)
        except PackageError:
            continue
        out[rel] = (Path(root) / rel).read_bytes()
    return out


__all__ = ["Package", "PackageError", "build", "verify", "collect", "make_keypair", "load_public_key", "load_private_key",
           "check_path", "version_tuple", "io"]
