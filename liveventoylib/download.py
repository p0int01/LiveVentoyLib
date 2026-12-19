"""Resumable downloads with pinned SHA-256 checks. Standard library only."""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional

# SourceForge and some mirrors return a web page to browser-like clients that do not
# carry browser cookies. A download-client user agent gets the real file.
USER_AGENT = "Wget/1.21.4"
CHUNK_SIZE = 1024 * 1024


class DownloadError(RuntimeError):
    """A file could not be downloaded, checked, or stored."""


def human_bytes(value: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(value) < 1000 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1000.0
    return f"{value:.1f} TB"


def human_speed(bytes_per_second: float) -> str:
    return f"{human_bytes(bytes_per_second)}/s"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def free_space_for(path: Path) -> int:
    """Free bytes on the filesystem that will hold ``path``."""
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return shutil.disk_usage(probe).free
    except OSError as exc:
        raise DownloadError(f"Cannot check free space for {path}: {exc}") from exc


def cache_dir(override: Optional[str] = None) -> Path:
    if override:
        return Path(override).expanduser()
    env = os.environ.get("LIVEVENTOY_CACHE")
    if env:
        return Path(env).expanduser()
    if os.geteuid() == 0:
        return Path("/var/cache/liveventoy")
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        return Path(xdg).expanduser() / "liveventoy"
    return Path.home() / ".cache" / "liveventoy"


def _verify_file(path: Path, sha256: str, size_bytes: Optional[int]) -> bool:
    if not path.is_file():
        return False
    if size_bytes is not None and path.stat().st_size != size_bytes:
        return False
    return sha256_file(path) == sha256


def _progress_printer(label: str, out: Callable[[str], None]):
    interactive = sys.stdout.isatty()
    state = {"last": 0.0, "bucket": -1, "started": time.monotonic(), "start_bytes": 0}

    def report(done: int, total: Optional[int], start_bytes: int, force: bool = False) -> None:
        now = time.monotonic()
        elapsed = max(now - state["started"], 0.001)
        speed = max(0, done - start_bytes) / elapsed
        if total and total > 0:
            pct = min(100.0, done * 100.0 / total)
            amount = f"{human_bytes(done)} of {human_bytes(total)}"
        else:
            pct = None
            amount = human_bytes(done)
        if interactive:
            if not force and now - state["last"] < 0.2:
                return
            state["last"] = now
            if pct is None:
                line = f"  {label}: {amount}  {human_speed(speed)}    "
            else:
                line = f"  {label}: {pct:5.1f}%  {amount}  {human_speed(speed)}    "
            sys.stdout.write("\r" + line[:110])
            sys.stdout.flush()
        else:
            if pct is None:
                if force:
                    out(f"  {label}: {amount}")
                return
            bucket = int(pct // 10)
            if force or bucket > state["bucket"] or state["bucket"] < 0:
                state["bucket"] = bucket
                out(f"  {label}: {pct:.0f}% ({amount})")

    return report, interactive


def download_file(
    url: str,
    dest: Path,
    sha256: str,
    size_bytes: Optional[int] = None,
    label: Optional[str] = None,
    out: Callable[[str], None] = print,
) -> Path:
    """Download a file to ``dest`` and verify it. Safe to run again after a stop."""
    label = label or dest.name
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)

    if dest.exists():
        if _verify_file(dest, sha256, size_bytes):
            out(f"  {label}: already in cache and verified.")
            return dest
        out(f"  {label}: cached file failed its check. Downloading it again.")
        try:
            dest.unlink()
        except OSError as exc:
            raise DownloadError(f"Cannot replace bad cached file {dest}: {exc}") from exc

    part = dest.with_name(dest.name + ".part")
    attempts = 0
    while True:
        attempts += 1
        existing = part.stat().st_size if part.is_file() else 0
        if size_bytes is not None and existing > size_bytes:
            part.unlink()
            existing = 0

        # A complete .part file only needs checking.
        if size_bytes is not None and existing == size_bytes and existing > 0:
            out(f"  {label}: finishing a previous download and checking it.")
            if _verify_file(part, sha256, size_bytes):
                os.replace(part, dest)
                return dest
            part.unlink()
            if attempts > 1:
                raise DownloadError(
                    f"{label} failed its SHA-256 check after download.\n  URL: {url}"
                )
            continue

        headers = {"User-Agent": USER_AGENT}
        if existing > 0:
            headers["Range"] = f"bytes={existing}-"
        request = urllib.request.Request(url, headers=headers)
        if existing == 0:
            out(f"  {label}: downloading {human_bytes(size_bytes) if size_bytes else ''}".rstrip())

        report, interactive = _progress_printer(label, out)
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                status = getattr(response, "status", 200)
                content_type = (response.headers.get("Content-Type") or "").lower()
                if content_type.startswith("text/html"):
                    raise DownloadError(
                        f"The server returned a web page instead of {label}.\n"
                        f"  URL: {url}\n"
                        "  The catalog link may be out of date or blocked in your region."
                    )
                if existing > 0 and status != 206:
                    existing = 0
                mode = "ab" if existing > 0 else "wb"
                length_header = response.headers.get("Content-Length")
                try:
                    length = int(length_header) if length_header is not None else None
                except ValueError:
                    length = None
                expected_total = size_bytes
                if expected_total is None and length is not None:
                    expected_total = existing + length
                done = existing
                report(done, expected_total, existing, force=True)
                with part.open(mode) as handle:
                    while True:
                        chunk = response.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        handle.write(chunk)
                        done += len(chunk)
                        report(done, expected_total, existing)
                    handle.flush()
                    os.fsync(handle.fileno())
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and existing > 0 and attempts == 1:
                part.unlink(missing_ok=True)
                continue
            if interactive and sys.stdout.isatty():
                sys.stdout.write("\n")
            raise DownloadError(
                f"Download failed for {label}: HTTP {exc.code} {exc.reason}\n  URL: {url}"
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            if sys.stdout.isatty():
                sys.stdout.write("\n")
            reason = getattr(exc, "reason", exc)
            raise DownloadError(
                f"Download failed for {label}: {reason}\n"
                f"  URL: {url}\n"
                f"  Partial data is kept. Run the command again to resume."
            ) from exc

        if sys.stdout.isatty():
            sys.stdout.write("\n")
        actual_size = part.stat().st_size
        if size_bytes is not None and actual_size != size_bytes:
            part.unlink(missing_ok=True)
            raise DownloadError(
                f"{label} has the wrong size: expected {size_bytes} bytes, got {actual_size}.\n"
                f"  URL: {url}"
            )
        out(f"  {label}: checking SHA-256...")
        if sha256_file(part) != sha256:
            part.unlink(missing_ok=True)
            raise DownloadError(
                f"{label} failed its SHA-256 check. The bad download was removed.\n"
                f"  URL: {url}"
            )
        os.replace(part, dest)
        elapsed = max(time.monotonic() - started, 0.001)
        out(f"  {label}: verified in {elapsed:.1f}s.")
        return dest
