"""Ventoy download, extraction, installation, and ISO copying."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .catalog import Catalog, Iso
from .disks import DiskError, flatten_lsblk, lsblk_with_columns, parent_disk_path
from .download import DownloadError, download_file, human_bytes, human_speed

# Commands used by Ventoy2Disk.sh and by the steps around it.
REQUIRED_TOOLS = (
    "bash",
    "lsblk",
    "parted",
    "fdisk",
    "blkid",
    "blockdev",
    "mount",
    "umount",
    "sync",
    "dd",
    "swapon",
    "findmnt",
)
MIN_COPY_HEADROOM = 64 * 1024 * 1024
COPY_CHUNK = 8 * 1024 * 1024


class VentoyError(RuntimeError):
    """Ventoy or the copy step failed."""


def missing_tools() -> List[str]:
    return [tool for tool in REQUIRED_TOOLS if shutil.which(tool) is None]


def safe_extract_tar(archive: Path, dest: Path) -> None:
    dest = dest.resolve()
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        for member in members:
            target = (dest / member.name).resolve()
            if target != dest and dest not in target.parents:
                raise VentoyError("The Ventoy archive contains an unsafe path.")
            if member.issym() or member.islnk() or member.isdev():
                raise VentoyError("The Ventoy archive contains an unsupported link or device.")
        try:
            tar.extractall(dest, members=members, filter="data")  # type: ignore[call-arg]
        except TypeError:
            # Python versions without the extraction filter. Paths were checked above.
            tar.extractall(dest, members=members)


def prepare_ventoy(
    cache: Path, catalog: Catalog, out: Callable[[str], None] = print
) -> Path:
    """Download, check, and extract Ventoy. Return the folder with Ventoy2Disk.sh."""
    release = catalog.ventoy
    ventoy_cache = cache / "ventoy"
    root_dir = ventoy_cache / f"ventoy-{release.version}"
    script = root_dir / "Ventoy2Disk.sh"
    version_file = root_dir / "ventoy" / "version"
    if script.is_file() and version_file.is_file():
        try:
            if version_file.read_text(encoding="utf-8", errors="replace").strip() == release.version:
                out(f"Ventoy {release.version}: already in cache and extracted.")
                return root_dir
        except OSError:
            pass

    archive = ventoy_cache / f"ventoy-{release.version}-linux.tar.gz"
    try:
        download_file(
            release.url,
            archive,
            release.sha256,
            size_bytes=release.size_bytes,
            label=f"Ventoy {release.version} Linux package",
            out=out,
        )
    except DownloadError as exc:
        raise VentoyError(str(exc)) from exc
    try:
        archive.chmod(0o644)
    except OSError:
        pass

    out(f"Ventoy {release.version}: extracting...")
    ventoy_cache.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(prefix=".extract-", dir=str(ventoy_cache)))
    try:
        safe_extract_tar(archive, temp_dir)
        extracted = temp_dir / f"ventoy-{release.version}"
        if not (extracted / "Ventoy2Disk.sh").is_file():
            raise VentoyError("The Ventoy archive did not contain Ventoy2Disk.sh.")
        if root_dir.exists():
            shutil.rmtree(root_dir)
        os.replace(extracted, root_dir)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    if not script.is_file():
        raise VentoyError("Ventoy was extracted, but Ventoy2Disk.sh is missing.")
    return root_dir


def install_ventoy(
    ventoy_dir: Path,
    device: str,
    log_path: Path,
    out: Callable[[str], None] = print,
) -> None:
    """Format the selected drive with Ventoy. This erases the drive."""
    script = ventoy_dir / "Ventoy2Disk.sh"
    cmd = ["bash", str(script), "-I", device]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(ventoy_dir),
            input="y\ny\n",
            capture_output=True,
            text=True,
            errors="replace",
            timeout=300,
        )
    except subprocess.TimeoutExpired as exc:
        raise VentoyError(
            f"Ventoy did not finish within 5 minutes. See {log_path} or run the tool again."
        ) from exc
    except OSError as exc:
        raise VentoyError(f"Could not start Ventoy: {exc}") from exc

    output = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(output, encoding="utf-8", errors="replace")
    except OSError:
        pass
    if output.strip():
        out(output.rstrip())
    if proc.returncode != 0:
        raise VentoyError(
            f"Ventoy returned an error (exit code {proc.returncode}). "
            f"Full output: {log_path}"
        )


def _partition_nodes(device: str) -> List[Dict[str, Any]]:
    data = lsblk_with_columns(
        "NAME,PATH,TYPE,LABEL,FSTYPE,MOUNTPOINTS",
        "NAME,TYPE,LABEL,FSTYPE,MOUNTPOINT",
        device,
    )
    return [n for n in flatten_lsblk(data) if n.get("type") == "part"]


def _node_mounts(node: Dict[str, Any]) -> Tuple[str, ...]:
    raw = node.get("mountpoints")
    if raw is None:
        raw = node.get("mountpoint")
    if isinstance(raw, str):
        return (raw,) if raw else ()
    if isinstance(raw, list):
        return tuple(m for m in raw if isinstance(m, str) and m)
    return ()


def _partition_path(node: Dict[str, Any]) -> str:
    return str(node.get("path") or f"/dev/{node.get('name', '')}")


def wait_for_ventoy_partition(device: str, timeout: float = 25.0) -> str:
    """Wait until Ventoy's data partition (label 'Ventoy') appears."""
    deadline = time.monotonic() + timeout
    parts: List[Dict[str, Any]] = []
    while True:
        try:
            parts = _partition_nodes(device)
        except DiskError:
            parts = []
        for node in parts:
            if str(node.get("label") or "").strip().lower() == "ventoy":
                return _partition_path(node)
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)

    # Fallback for older lsblk versions or changed labels: use the exFAT data partition.
    candidates = [
        node
        for node in parts
        if str(node.get("fstype") or "").lower() == "exfat"
        and str(node.get("label") or "").strip().lower() != "vtoyefi"
    ]
    if len(candidates) == 1:
        return _partition_path(candidates[0])
    raise VentoyError(
        "Ventoy finished, but its data partition was not found. "
        "Check the drive in a disk tool before you use it."
    )


def partition_mounts(partition: str) -> Tuple[str, ...]:
    """Return the current mount points of one partition."""
    disk = parent_disk_path(partition)
    if not disk:
        return ()
    try:
        parts = _partition_nodes(disk)
    except DiskError:
        return ()
    for node in parts:
        if _partition_path(node) == partition or node.get("name") == os.path.basename(partition):
            return _node_mounts(node)
    return ()


def _mount(partition: str, mountpoint: Path) -> None:
    mount = shutil.which("mount")
    if not mount:
        raise VentoyError("The 'mount' command is missing.")
    proc = subprocess.run(
        [mount, partition, str(mountpoint)],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=60,
    )
    if proc.returncode != 0:
        message = (proc.stderr or proc.stdout or "").strip()
        raise VentoyError(f"Could not mount {partition}: {message or 'mount failed'}")


def _unmount(mountpoint: Path) -> None:
    umount = shutil.which("umount")
    if not umount:
        raise VentoyError("The 'umount' command is missing.")
    proc = subprocess.run(
        [umount, str(mountpoint)],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=60,
    )
    if proc.returncode != 0:
        message = (proc.stderr or proc.stdout or "").strip()
        raise VentoyError(f"Could not unmount {mountpoint}: {message or 'umount failed'}")


class MountedVentoy:
    """Mount the Ventoy data partition. Use an automount point when one exists."""

    def __init__(self, partition: str) -> None:
        self.partition = partition
        self.mountpoint: Optional[Path] = None
        self.owned = False
        self._temp_dir: Optional[Path] = None

    def __enter__(self) -> Path:
        mounts = partition_mounts(self.partition)
        if mounts:
            self.mountpoint = Path(mounts[0])
            self.owned = False
            return self.mountpoint

        base = Path("/mnt") if Path("/mnt").is_dir() and os.access("/mnt", os.W_OK) else Path(tempfile.gettempdir())
        self._temp_dir = Path(tempfile.mkdtemp(prefix="liveventoy-", dir=str(base)))
        self.mountpoint = self._temp_dir
        try:
            _mount(self.partition, self.mountpoint)
            self.owned = True
            return self.mountpoint
        except VentoyError:
            # The desktop may have automounted the partition during our mount attempt.
            existing = partition_mounts(self.partition)
            shutil.rmtree(self._temp_dir, ignore_errors=True)
            self._temp_dir = None
            if existing:
                self.mountpoint = Path(existing[0])
                self.owned = False
                return self.mountpoint
            self.mountpoint = None
            raise

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            os.sync()
        except (AttributeError, OSError):
            pass
        if self.owned and self.mountpoint is not None:
            _unmount(self.mountpoint)
        if self._temp_dir is not None:
            try:
                self._temp_dir.rmdir()
            except OSError:
                shutil.rmtree(self._temp_dir, ignore_errors=True)
        self.mountpoint = None


def _progress_copy(
    src: Path, dst: Path, label: str, out: Callable[[str], None] = print
) -> None:
    total = src.stat().st_size
    interactive = sys.stdout.isatty()
    started = time.monotonic()
    done = 0
    last = 0.0
    last_bucket = -1
    with src.open("rb") as reader, dst.open("wb") as writer:
        while True:
            chunk = reader.read(COPY_CHUNK)
            if not chunk:
                break
            writer.write(chunk)
            done += len(chunk)
            now = time.monotonic()
            pct = done * 100.0 / total if total else 100.0
            if interactive:
                if now - last >= 0.2 or done >= total:
                    last = now
                    speed = done / max(now - started, 0.001)
                    line = f"  {label}: {pct:5.1f}%  {human_bytes(done)} of {human_bytes(total)}  {human_speed(speed)}"
                    sys.stdout.write("\r" + line[:110])
                    sys.stdout.flush()
            else:
                bucket = int(pct // 20)
                if bucket > last_bucket:
                    last_bucket = bucket
                    out(f"  {label}: {pct:.0f}%")
        writer.flush()
        os.fsync(writer.fileno())
    if interactive:
        sys.stdout.write("\n")
        sys.stdout.flush()
    else:
        out(f"  {label}: copied ({human_bytes(total)}).")


def copy_isos(
    mountpoint: Path,
    isos: List[Iso],
    catalog: Catalog,
    cache: Path,
    out: Callable[[str], None] = print,
) -> None:
    """Copy verified ISOs into /ISO/<category>/ on the mounted drive."""
    iso_root = cache / "isos"
    needed = sum(iso.size_bytes for iso in isos) + MIN_COPY_HEADROOM
    try:
        free = shutil.disk_usage(mountpoint).free
    except OSError as exc:
        raise VentoyError(f"Cannot check free space on the USB drive: {exc}") from exc
    if free < needed:
        raise VentoyError(
            f"The Ventoy partition has {human_bytes(free)} free, but the selected systems "
            f"need {human_bytes(needed)} including headroom. Pick smaller systems and run again."
        )

    for iso in isos:
        src = iso_root / iso.filename
        if not src.is_file() or src.stat().st_size != iso.size_bytes:
            raise VentoyError(
                f"The verified download for {iso.label} is missing from the cache: {src}"
            )
        category = catalog.categories_by_id[iso.category]
        dest_dir = mountpoint / "ISO" / category.name
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise VentoyError(f"Cannot create {dest_dir}: {exc}") from exc
        dest = dest_dir / iso.filename
        temp = dest.with_name(iso.filename + ".part")
        try:
            _progress_copy(src, temp, iso.label, out=out)
            if temp.stat().st_size != iso.size_bytes:
                raise VentoyError(f"The copied file for {iso.label} has the wrong size.")
            os.replace(temp, dest)
            try:
                dir_fd = os.open(dest_dir, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
        except OSError as exc:
            raise VentoyError(f"Copy failed for {iso.label}: {exc}") from exc
        out(f"  {iso.label}: saved to /ISO/{category.name}/{iso.filename}")
    try:
        os.sync()
    except (AttributeError, OSError):
        pass
