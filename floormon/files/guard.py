"""The one door to files on behalf of the AI.  Everything is refused unless allowed.

A file may be touched only when all of these hold:
  * it lies inside a folder IT registered, after every link and short name is
    followed, and the registered folder itself is not a place that is never given
    out (a whole drive, Windows, programs, a whole user profile, this system);
  * its name is a plain relative path: no "..", no drive, no alternate data
    stream, no device name, no trailing dot or space;
  * its type is one of the plain text types, its size is small, it is a regular
    file with a single name (no hard link to somewhere else), and neither it nor
    a folder on the way is one that holds secrets.

Reading returns text.  Writing replaces an existing file's text, only if it is
still the text that was read, and keeps a copy of the old one first.  It writes
into the very file it checked (so its permissions stay).  Nothing is created,
renamed or deleted in the folder.

Limits: a person who can already write inside a registered folder could swap a
link in between the check and the open; the checks are repeated on the open file
to narrow this, but the folders must be ones only trusted people can change.  A
power cut while writing can leave a file half written: the copy is the way back.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import socket
import stat
from pathlib import Path
from typing import Iterable

from floormon.watch.checks import _private_share as private_share

EXTENSIONS = (".txt", ".log", ".md", ".csv", ".json", ".ini", ".cfg", ".conf", ".yaml", ".yml",
              ".xml", ".toml")
SIZE_MAX = 200 * 1024
LISTED_MAX = 500
DEPTH_MAX = 6
PATH_MAX = 400

# Never read or written, whatever folder they are in.  Matched against each part
# of the path, without regard to case.
SECRET_NAMES = (
    ".env", ".env.*", "*.env", "*.key", "*.pem", "*.pfx", "*.p12", "*.crt", "*.cer", "*.der",
    "*.kdbx", "*.ppk", "*.jks", "*.keystore", "id_rsa*", "id_ed25519*", "id_ecdsa*", "*secret*",
    "*password*", "*passwd*", "*credential*", "*token*", "*รหัสผ่าน*", "web.config",
    "appsettings*.json", ".git", ".ssh", ".aws", ".azure", ".gnupg", ".kube", ".docker",
    "$recycle.bin", "system volume information", "ntuser*")
_DEVICE = re.compile(r"(?i)^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$)(\..*)?$")
_DRIVE = re.compile(r"^[A-Za-z]:\\")
_SHARE = re.compile(r"^\\\\[^\\/?.][^\\/]*\\[^\\/]+")


class FileDenied(Exception):
    def __init__(self, code: str, status: int = 403) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _same(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _inside(child: str, parent: str) -> bool:
    """Whether *child* is *parent* or lies under it."""
    child, parent = _same(child), _same(parent)
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def secret_name(part: str) -> bool:
    lowered = part.casefold()
    return any(fnmatch.fnmatchcase(lowered, pattern) for pattern in SECRET_NAMES)


def never_given(environment: dict | None = None, extra: Iterable[str] = ()) -> list[tuple[str, str]]:
    """(folder, "inside" or "itself"): places that cannot be registered.

    "inside": the folder and everything under it, and anything that contains it.
    "itself": the folder as a whole and anything that contains it; a folder under
    it may be registered.
    """
    env = os.environ if environment is None else environment
    inside = [env.get(k, "") for k in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)",
                                       "ProgramW6432", "ProgramData", "APPDATA", "LOCALAPPDATA")]
    inside += [str(p) for p in extra]
    itself = []
    home = env.get("USERPROFILE") or env.get("HOME") or ""
    if home:
        itself += [home, os.path.dirname(home)]
        inside.append(os.path.join(home, "AppData"))
    if os.name != "nt":
        inside += ["/etc", "/root", "/proc", "/sys", "/dev", "/boot", "/usr", "/var/lib"]
    return ([(p, "inside") for p in inside if p] + [(p, "itself") for p in itself if p])


def this_computer(path: str, resolve=socket.getaddrinfo) -> bool:
    """Whether a share names this computer: that is a second spelling of a local folder, which the
    list of protected places (written with drive letters) would not catch."""
    host = path.lstrip("\\").split("\\", 1)[0].lower()
    name = socket.gethostname().lower()
    if host in ("localhost", name, socket.getfqdn().lower()):
        return True
    try:
        theirs = {row[4][0].split("%")[0] for row in resolve(host, 445)}
        ours = {row[4][0].split("%")[0] for row in resolve(name, None)}
    except (OSError, ValueError, UnicodeError):
        return False
    return any(a.startswith("127.") or a == "::1" or a in ours for a in theirs)


def check_folder(path: object, forbidden: list[tuple[str, str]]) -> str:
    """The real folder behind a path IT typed, if it may be registered."""
    if not isinstance(path, str) or not path.strip() or len(path) > PATH_MAX or "\x00" in path:
        raise FileDenied("bad_path", 400)
    path = path.strip()
    if os.name == "nt":
        path = path.replace("/", "\\")
        if not (_DRIVE.match(path) or _SHARE.match(path)):
            raise FileDenied("bad_path", 400)
        if path.startswith("\\\\") and not private_share(path):     # before it is opened
            raise FileDenied("share_not_local", 400)
        if path.startswith("\\\\") and this_computer(path):
            raise FileDenied("share_is_this_computer", 400)
    elif not path.startswith("/"):
        raise FileDenied("bad_path", 400)
    parts = Path(path).parts
    if ".." in parts:
        raise FileDenied("bad_path", 400)
    try:
        real = os.path.realpath(path, strict=True)
    except (OSError, ValueError):
        raise FileDenied("folder_missing", 404) from None
    if not os.path.isdir(real):
        raise FileDenied("folder_missing", 404)
    for candidate in (real, path):
        anchor = Path(candidate).anchor
        if _same(candidate) == _same(anchor):
            raise FileDenied("whole_drive", 400)
        if any(secret_name(p) for p in Path(candidate).parts[1:]):
            raise FileDenied("protected_place", 400)
        for place, rule in forbidden:
            places = {place}
            try:
                places.add(os.path.realpath(place))
            except (OSError, ValueError):
                pass
            for p in places:
                if _inside(p, candidate) or (rule == "inside" and _inside(candidate, p)):
                    raise FileDenied("protected_place", 400)
    return real


def relative_parts(relative: object) -> list[str]:
    if not isinstance(relative, str) or not relative or len(relative) > PATH_MAX:
        raise FileDenied("bad_file", 400)
    parts = relative.replace("\\", "/").split("/")
    if len(parts) > DEPTH_MAX:
        raise FileDenied("bad_file", 400)
    for part in parts:
        if (part in ("", ".", "..") or part != part.rstrip(" .") or ":" in part
                or any(ord(c) < 32 for c in part) or any(c in part for c in '<>"|?*')
                or _DEVICE.match(part)):
            raise FileDenied("bad_file", 400)
        if secret_name(part):
            raise FileDenied("secret_file")
    if os.path.splitext(parts[-1])[1].lower() not in EXTENSIONS:
        raise FileDenied("file_type")
    return parts


def resolve(root: str, relative: object, forbidden: list[tuple[str, str]]) -> str:
    """The real path of an existing file inside *root*, or a refusal."""
    root = check_folder(root, forbidden)          # still allowed today
    parts = relative_parts(relative)
    wanted = os.path.join(root, *parts)
    try:
        real = os.path.realpath(wanted, strict=True)
    except (OSError, ValueError):
        raise FileDenied("file_missing", 404) from None
    if not _inside(real, root) or _same(real) == _same(root):
        raise FileDenied("outside_folder")
    inner = os.path.relpath(real, root)
    relative_parts(inner.replace(os.sep, "/"))    # the real names must pass as well
    return real


def _checked_stat(handle: int, real: str) -> os.stat_result:
    facts = os.fstat(handle)
    if not stat.S_ISREG(facts.st_mode):
        raise FileDenied("not_a_file")
    if facts.st_nlink > 1:
        raise FileDenied("hard_link")             # the same bytes have a name elsewhere
    if facts.st_size > SIZE_MAX:
        raise FileDenied("file_too_large", 413)
    try:
        named = os.stat(real, follow_symlinks=False)
    except OSError:
        raise FileDenied("file_missing", 404) from None
    if (named.st_ino, named.st_dev) != (facts.st_ino, facts.st_dev):
        raise FileDenied("changed", 409)
    return facts


def _open(real: str, mode: int, refusal: str) -> int:
    """An open handle on a file that has passed the checks."""
    flags = mode | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        handle = os.open(real, flags)
    except OSError:
        raise FileDenied(refusal) from None
    try:
        _checked_stat(handle, real)
    except BaseException:
        os.close(handle)
        raise
    return handle


def _content(handle: int) -> bytes:
    data = bytearray()
    while len(data) <= SIZE_MAX:
        chunk = os.read(handle, 65536)
        if not chunk:
            break
        data.extend(chunk)
    if len(data) > SIZE_MAX:
        raise FileDenied("file_too_large", 413)
    return bytes(data)


def _read_bytes(real: str) -> bytes:
    handle = _open(real, os.O_RDONLY, "cannot_read")
    try:
        return _content(handle)
    finally:
        os.close(handle)


def read_text(root: str, relative: object, forbidden: list[tuple[str, str]]) -> tuple[str, str]:
    """(text, fingerprint of the bytes) of an allowed text file."""
    data = _read_bytes(resolve(root, relative, forbidden))
    if b"\x00" in data:
        raise FileDenied("not_text")
    for encoding in ("utf-8-sig", "cp874"):       # Thai files saved by Windows programs
        try:
            return data.decode(encoding), hashlib.sha256(data).hexdigest()
        except UnicodeDecodeError:
            continue
    raise FileDenied("not_text")


def encode_like(old: bytes, text: str) -> bytes:
    """The new text with the old file's encoding, byte order mark and line ends."""
    bom = old.startswith(b"\xef\xbb\xbf")
    try:
        old.decode("utf-8")
        encoding = "utf-8"
    except UnicodeDecodeError:
        encoding = "cp874"
    text = text.replace("\r\n", "\n")
    if b"\r\n" in old:
        text = text.replace("\n", "\r\n")
    try:
        data = text.encode(encoding)
    except UnicodeEncodeError:
        raise FileDenied("cannot_encode", 400) from None
    return (b"\xef\xbb\xbf" if bom else b"") + data


def write_text(root: str, relative: object, text: str, expected: str, backup: Path,
               forbidden: list[tuple[str, str]]) -> str:
    """Replace an existing file's text if it is unchanged since it was read.  The old
    bytes are saved to *backup* first.  Returns the new fingerprint."""
    if "\x00" in text:
        raise FileDenied("not_text", 400)
    real = resolve(root, relative, forbidden)
    handle = _open(real, os.O_RDWR, "cannot_write")
    try:
        old = _content(handle)
        if hashlib.sha256(old).hexdigest() != expected:
            raise FileDenied("changed", 409)
        new = encode_like(old, text)
        if len(new) > SIZE_MAX:
            raise FileDenied("file_too_large", 413)
        try:
            backup.parent.mkdir(parents=True, exist_ok=True)
            with open(backup, "xb") as kept:
                kept.write(old)
                kept.flush()
                os.fsync(kept.fileno())
        except OSError:
            raise FileDenied("cannot_back_up", 500) from None
        try:
            _put(handle, new)
        except OSError:
            try:
                _put(handle, old)
            except OSError:
                pass                              # the copy holds the old text
            raise FileDenied("cannot_write") from None
    finally:
        os.close(handle)
    return hashlib.sha256(new).hexdigest()


def _put(handle: int, data: bytes) -> None:
    os.lseek(handle, 0, os.SEEK_SET)
    view = memoryview(data)
    while view:
        view = view[os.write(handle, view):]
    os.ftruncate(handle, len(data))
    os.fsync(handle)


def list_files(root: str, forbidden: list[tuple[str, str]]) -> tuple[list[dict], bool]:
    """(files that may be opened, whether the list was cut short)."""
    root = check_folder(root, forbidden)
    found: list[dict] = []
    seen = 0
    for folder, folders, names in os.walk(root, followlinks=False):
        depth = len(Path(os.path.relpath(folder, root)).parts) if folder != root else 0
        folders[:] = sorted(
            f for f in folders if depth + 2 <= DEPTH_MAX and not secret_name(f)
            and _inside(os.path.realpath(os.path.join(folder, f)), root))
        for name in sorted(names):
            seen += 1
            if len(found) >= LISTED_MAX or seen > LISTED_MAX * 10:
                return found, True
            relative = os.path.relpath(os.path.join(folder, name), root).replace(os.sep, "/")
            try:
                real = resolve(root, relative, forbidden)
                facts = os.stat(real, follow_symlinks=False)
            except (FileDenied, OSError):
                continue
            if stat.S_ISREG(facts.st_mode) and facts.st_nlink <= 1 and facts.st_size <= SIZE_MAX:
                found.append({"path": relative, "size": facts.st_size})
    return found, False
