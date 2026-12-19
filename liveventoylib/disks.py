"""Find USB drives and keep the target honest between planning and writing."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

GIB = 1 << 30


class DiskError(RuntimeError):
    """A disk could not be listed or is not safe to use."""


class DiskChangedError(DiskError):
    """The selected drive is not the same as it was a moment ago."""


@dataclass(frozen=True)
class Disk:
    path: str
    name: str
    size_bytes: int
    model: str
    serial: str
    tran: str
    rm: bool
    mounts: Tuple[str, ...]

    @property
    def size_gib(self) -> float:
        return self.size_bytes / GIB

    @property
    def display_name(self) -> str:
        return self.model or "USB drive"

    def same_as(self, other: "Disk") -> bool:
        return (
            self.path == other.path
            and self.name == other.name
            and self.serial == other.serial
            and self.size_bytes == other.size_bytes
        )


def _truthy(value: Any) -> bool:
    return value in (True, 1, "1", "true", "True")


def _clean_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())


def _mountpoints(node: Dict[str, Any]) -> Tuple[str, ...]:
    raw = node.get("mountpoints")
    if raw is None:
        raw = node.get("mountpoint")
    if raw is None:
        return ()
    if isinstance(raw, str):
        return (raw,) if raw else ()
    if isinstance(raw, list):
        return tuple(m for m in raw if isinstance(m, str) and m)
    return ()


def _is_system_mount(mountpoint: str) -> bool:
    if mountpoint == "/":
        return True
    if mountpoint in ("/boot", "/boot/efi", "/usr", "/var", "/home"):
        return True
    return mountpoint.startswith(("/boot/", "/usr/", "/var/", "/home/"))


def _parent_disk_name(source: str) -> Optional[str]:
    """Turn /dev/sda2, /dev/nvme0n1p2, or /dev/mmcblk0p1 into a disk name."""
    source = source.strip()
    if not source or not source.startswith("/dev/"):
        return None
    source = re.sub(r"\[.*$", "", source)
    base = os.path.basename(source)
    if re.fullmatch(r"(sd|vd|hd|xvd)[a-z]+\d*", base):
        return re.sub(r"\d+$", "", base)
    if base.startswith("nvme") or base.startswith("mmcblk"):
        stripped = re.sub(r"p\d+$", "", base)
        return stripped if stripped != base else base
    return None


def parent_disk_path(partition: str) -> Optional[str]:
    """Return the whole-disk device for a partition, for example /dev/sdb1 -> /dev/sdb."""
    name = _parent_disk_name(partition)
    return f"/dev/{name}" if name else None


def _protected_from_tree(data: Dict[str, Any]) -> Set[str]:
    protected: Set[str] = set()

    def walk(node: Dict[str, Any], top: str) -> None:
        for mountpoint in _mountpoints(node):
            if _is_system_mount(mountpoint):
                protected.add(top)
        for child in node.get("children") or []:
            if isinstance(child, dict):
                walk(child, top)

    for node in data.get("blockdevices") or []:
        if isinstance(node, dict) and node.get("type") == "disk":
            walk(node, str(node.get("name", "")))
    return protected


def _protected_from_findmnt() -> Set[str]:
    exe = shutil.which("findmnt")
    if not exe:
        return set()
    protected: Set[str] = set()
    for target in ("/", "/boot", "/boot/efi", "/home", "/usr", "/var"):
        try:
            proc = subprocess.run(
                [exe, "-n", "-o", "SOURCE", "--target", target],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode != 0:
            continue
        for line in proc.stdout.splitlines():
            name = _parent_disk_name(line)
            if name:
                protected.add(name)
    return protected


def _run_lsblk_json(lsblk: str, columns: str, device: Optional[str] = None) -> Dict[str, Any]:
    cmd = [lsblk, "-J", "-b", "-o", columns]
    if device:
        cmd.append(device)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DiskError(f"Could not run lsblk: {exc}") from exc
    if proc.returncode != 0:
        message = (proc.stderr or proc.stdout or "").strip()
        raise DiskError(f"lsblk failed: {message or 'unknown error'}")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise DiskError(f"lsblk returned data that is not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise DiskError("lsblk returned an unexpected structure")
    return data


def lsblk_with_columns(
    columns: str,
    fallback_columns: Optional[str] = None,
    device: Optional[str] = None,
) -> Dict[str, Any]:
    """Run lsblk as JSON, with an older-column fallback when needed."""
    lsblk = shutil.which("lsblk")
    if not lsblk:
        raise DiskError("The 'lsblk' command is missing. Install util-linux and try again.")
    try:
        return _run_lsblk_json(lsblk, columns, device)
    except DiskError:
        if not fallback_columns:
            raise
        return _run_lsblk_json(lsblk, fallback_columns, device)


def _lsblk_with_fallback(device: Optional[str] = None) -> Dict[str, Any]:
    return lsblk_with_columns(
        "NAME,PATH,TYPE,SIZE,MODEL,SERIAL,TRAN,RM,RO,MOUNTPOINTS",
        "NAME,TYPE,SIZE,MODEL,SERIAL,TRAN,RM,RO,MOUNTPOINT",
        device,
    )


def parse_disks(data: Dict[str, Any], protected_names: Iterable[str]) -> List[Disk]:
    """Pure parser used by the tool and by tests."""
    protected = set(protected_names)
    disks: List[Disk] = []
    for node in data.get("blockdevices") or []:
        if not isinstance(node, dict):
            continue
        if node.get("type") != "disk":
            continue
        name = str(node.get("name") or "")
        path = str(node.get("path") or (f"/dev/{name}" if name else ""))
        if not path:
            continue
        if str(node.get("tran") or "").lower() != "usb":
            continue
        if _truthy(node.get("ro")):
            continue
        if name in protected or path in protected:
            continue
        mounts = _mountpoints(node)
        if any(_is_system_mount(m) for m in mounts):
            continue
        try:
            size_bytes = int(node.get("size") or 0)
        except (TypeError, ValueError):
            size_bytes = 0
        if size_bytes <= 0:
            continue
        disks.append(
            Disk(
                path=path,
                name=name,
                size_bytes=size_bytes,
                model=_clean_text(node.get("model")),
                serial=_clean_text(node.get("serial")),
                tran=str(node.get("tran") or "").lower(),
                rm=_truthy(node.get("rm")),
                mounts=mounts,
            )
        )
    disks.sort(key=lambda d: d.path)
    return disks


def list_usb_disks() -> List[Disk]:
    data = _lsblk_with_fallback()
    protected = _protected_from_tree(data) | _protected_from_findmnt()
    return parse_disks(data, protected)


def validate_target(target: Disk, current_disks: List[Disk]) -> Disk:
    """Confirm the selected drive is still present and unchanged."""
    for disk in current_disks:
        if disk.path == target.path and disk.same_as(target):
            return disk
    raise DiskChangedError(
        f"The drive {target.path} ({target.display_name}) is no longer the same USB "
        "drive. It may have been unplugged, replaced, or changed. Nothing was written."
    )


def assert_block_device(path: str) -> None:
    try:
        mode = os.stat(path).st_mode
    except OSError as exc:
        raise DiskChangedError(f"Cannot open {path}: {exc}") from exc
    if not stat.S_ISBLK(mode):
        raise DiskChangedError(f"{path} is not a block device. Nothing was written.")


def flatten_lsblk(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return all nodes in an lsblk tree, parents before children."""
    result: List[Dict[str, Any]] = []

    def walk(node: Dict[str, Any]) -> None:
        result.append(node)
        for child in node.get("children") or []:
            if isinstance(child, dict):
                walk(child)

    for node in data.get("blockdevices") or []:
        if isinstance(node, dict):
            walk(node)
    return result
