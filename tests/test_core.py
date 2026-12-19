"""Tests for the catalog, safety checks, drives, planner, downloader, and dry-run CLI."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from liveventoylib.catalog import (  # noqa: E402
    budget_bytes,
    drive_fits_size,
    load_catalog,
    select_all_that_fit,
    selection_total,
    try_add_iso,
    try_toggle_category,
)
from liveventoylib.cli import LIVE_BOOT_TEXT  # noqa: E402
from liveventoylib.disks import (  # noqa: E402
    DiskChangedError,
    parent_disk_path,
    parse_disks,
    validate_target,
)
from liveventoylib.download import DownloadError, download_file  # noqa: E402
from liveventoylib.ui import is_exact_confirmation  # noqa: E402

EXPECTED_LIVE_BOOT_TEXT = (
    "Live boot lets you run a complete operating system straight from a USB drive without "
    "installing it or changing the system on your computer. Plug in the drive, boot from it, "
    "and use the OS as normal. When you reboot and remove the drive, your PC is back as it was."
)

SAMPLE_LSBLK = {
    "blockdevices": [
        {
            "name": "sda",
            "path": "/dev/sda",
            "type": "disk",
            "size": 512110190592,
            "model": "System Disk",
            "serial": "SYS123",
            "tran": "sata",
            "rm": False,
            "ro": False,
            "mountpoints": [None],
            "children": [
                {
                    "name": "sda2",
                    "path": "/dev/sda2",
                    "type": "part",
                    "mountpoints": ["/"],
                }
            ],
        },
        {
            "name": "sdb",
            "path": "/dev/sdb",
            "type": "disk",
            "size": 15900000000,
            "model": "Test USB Drive",
            "serial": "TEST123",
            "tran": "usb",
            "rm": False,
            "ro": False,
            "mountpoints": [None],
        },
        {
            "name": "sdc",
            "path": "/dev/sdc",
            "type": "disk",
            "size": 8000000000,
            "model": "Read Only USB",
            "serial": "RO1",
            "tran": "usb",
            "rm": True,
            "ro": True,
            "mountpoints": [None],
        },
        {
            "name": "nvme0n1",
            "path": "/dev/nvme0n1",
            "type": "disk",
            "size": 1000204886016,
            "model": "NVMe Disk",
            "serial": "NVME1",
            "tran": "nvme",
            "rm": False,
            "ro": False,
            "mountpoints": [None],
        },
    ]
}

FAKE_LSBLK = """#!/bin/sh
cat <<'JSON'
%s
JSON
"""


class CatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = load_catalog()

    def test_size_options_and_groups(self) -> None:
        self.assertEqual(self.catalog.size_options_gb, (4, 8, 12, 16, 32))
        names = [c.name for c in self.catalog.categories]
        for required in ("Windows Like", "Pentesting", "Lightweight", "Everyday Linux", "Rescue & Privacy"):
            self.assertIn(required, names)
        self.assertGreaterEqual(len(self.catalog.isos), 10)

    def test_every_preset_fits_its_budget(self) -> None:
        for size_gb in self.catalog.size_options_gb:
            preset = self.catalog.preset(size_gb)
            self.assertTrue(preset.iso_ids, size_gb)
            total = selection_total(self.catalog, preset.iso_ids)
            self.assertLessEqual(total, budget_bytes(size_gb), size_gb)
            self.assertEqual(len(preset.iso_ids), len(set(preset.iso_ids)))

    def test_every_group_has_at_least_one_iso(self) -> None:
        for category in self.catalog.categories:
            self.assertTrue(self.catalog.isos_in(category.id), category.id)

    def test_live_boot_text_is_exact(self) -> None:
        self.assertEqual(LIVE_BOOT_TEXT, EXPECTED_LIVE_BOOT_TEXT)

    def test_size_boundaries(self) -> None:
        self.assertTrue(drive_fits_size(14_400_000_000, 16))
        self.assertFalse(drive_fits_size(14_399_999_999, 16))
        self.assertEqual(budget_bytes(4), 3_600_000_000)

    def test_add_iso_checks_budget(self) -> None:
        selected: set = set()
        budget = budget_bytes(8)
        changed, _ = try_add_iso(self.catalog, selected, "ubuntu", budget)
        self.assertTrue(changed)
        changed, message = try_add_iso(self.catalog, selected, "gparted", budget)
        self.assertFalse(changed)
        self.assertIn("Cannot add", message)
        self.assertEqual(selected, {"ubuntu"})

    def test_toggle_category_skips_systems_that_do_not_fit(self) -> None:
        selected: set = set()
        changed, message = try_toggle_category(self.catalog, selected, "lightweight", budget_bytes(4))
        self.assertTrue(changed)
        self.assertIn("antix", selected)
        self.assertNotIn("lubuntu", selected)
        self.assertIn("No room", message)

    def test_select_all_that_fit_stays_inside_budget(self) -> None:
        for size_gb in self.catalog.size_options_gb:
            selected = select_all_that_fit(self.catalog, budget_bytes(size_gb))
            self.assertTrue(selected)
            self.assertLessEqual(selection_total(self.catalog, selected), budget_bytes(size_gb))


class WarningTests(unittest.TestCase):
    def test_only_exact_yes_passes(self) -> None:
        self.assertTrue(is_exact_confirmation("YEs"))
        for wrong in ("yes", "YES", "YEs ", " YEs", "yEs", "YeS", "", "YEs\n", "yea"):
            self.assertFalse(is_exact_confirmation(wrong), repr(wrong))


class DiskTests(unittest.TestCase):
    def test_parser_lists_only_safe_usb_disks(self) -> None:
        disks = parse_disks(SAMPLE_LSBLK, {"sda"})
        self.assertEqual([d.path for d in disks], ["/dev/sdb"])
        self.assertEqual(disks[0].serial, "TEST123")

    def test_parser_keeps_usb_disk_with_rm_false(self) -> None:
        # USB SSDs and bridges often report rm=0. They must still be usable.
        disks = parse_disks(SAMPLE_LSBLK, {"sda"})
        self.assertFalse(disks[0].rm)

    def test_parser_excludes_usb_disk_that_holds_root_even_without_protected_list(self) -> None:
        data = json.loads(json.dumps(SAMPLE_LSBLK))
        data["blockdevices"][1]["mountpoints"] = ["/"]
        disks = parse_disks(data, set())
        self.assertEqual(disks, [])

    def test_validate_target_detects_changes(self) -> None:
        disk = parse_disks(SAMPLE_LSBLK, {"sda"})[0]
        self.assertEqual(validate_target(disk, [disk]), disk)
        for change in ({"serial": "OTHER"}, {"size_bytes": 16000000000}, {"path": "/dev/sde"}):
            changed = dataclasses.replace(disk, **change)
            with self.assertRaises(DiskChangedError):
                validate_target(disk, [changed])

    def test_parent_disk_path(self) -> None:
        self.assertEqual(parent_disk_path("/dev/sdb1"), "/dev/sdb")
        self.assertEqual(parent_disk_path("/dev/nvme0n1p2"), "/dev/nvme0n1")
        self.assertEqual(parent_disk_path("/dev/mmcblk0p1"), "/dev/mmcblk0")
        self.assertEqual(parent_disk_path("/dev/sdb"), "/dev/sdb")


def run_cli(input_text: str, fake_lsblk: bool = True, extra_args=()):
    with tempfile.TemporaryDirectory() as temp:
        temp_path = Path(temp)
        env = os.environ.copy()
        env["NO_COLOR"] = "1"
        env["PYTHONPATH"] = str(ROOT)
        if fake_lsblk:
            bindir = temp_path / "bin"
            bindir.mkdir()
            fake = bindir / "lsblk"
            fake.write_text(FAKE_LSBLK % json.dumps(SAMPLE_LSBLK), encoding="utf-8")
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
        cache = temp_path / "cache"
        proc = subprocess.run(
            [sys.executable, "-m", "liveventoylib", "--dry-run", "--cache", str(cache), *extra_args],
            input=input_text,
            capture_output=True,
            text=True,
            env=env,
            cwd=str(ROOT),
            timeout=30,
        )
        return proc, cache


def run_list_drives():
    with tempfile.TemporaryDirectory() as temp:
        temp_path = Path(temp)
        bindir = temp_path / "bin"
        bindir.mkdir()
        fake = bindir / "lsblk"
        fake.write_text(FAKE_LSBLK % json.dumps(SAMPLE_LSBLK), encoding="utf-8")
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        env = os.environ.copy()
        env["NO_COLOR"] = "1"
        env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
        return subprocess.run(
            [sys.executable, "-m", "liveventoylib", "--list-drives"],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(ROOT),
            timeout=30,
        )


class DryRunCliTests(unittest.TestCase):
    def test_full_dry_run_shows_both_warnings_and_grouped_folders(self) -> None:
        proc, cache = run_cli("1\nYEs\nYEs\n4\n1\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        out = proc.stdout
        self.assertIn("SAFETY WARNING 1 OF 2", out)
        self.assertIn("SAFETY WARNING 2 OF 2", out)
        self.assertIn(" ".join(EXPECTED_LIVE_BOOT_TEXT.split()), " ".join(out.split()))
        self.assertIn("DRY RUN", out)
        self.assertIn("Power Mix", out)
        self.assertIn("/ISO/Windows Like/Zorin-OS-18.2-Core-64-bit.iso", out)
        self.assertIn("/ISO/Pentesting/backbox-10-desktop-amd64.iso", out)
        self.assertIn("/ISO/Rescue & Privacy/tails-amd64-7.19.1.iso", out)
        self.assertFalse(cache.exists(), "dry-run must not download or create the cache")

    def test_wrong_confirmation_stops_before_the_plan(self) -> None:
        for wrong in ("YES", "yes", "YEs ", "yEs", ""):
            proc, _ = run_cli(f"1\nYEs\n{wrong}\n")
            self.assertEqual(proc.returncode, 1, repr(wrong))
            self.assertIn("Confirmation failed", proc.stdout)
            self.assertNotIn("DRY RUN", proc.stdout)
            self.assertNotIn("Installation plan", proc.stdout)

    def test_first_warning_also_stops(self) -> None:
        proc, _ = run_cli("1\nYes\n")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("SAFETY WARNING 1 OF 2", proc.stdout)
        self.assertNotIn("SAFETY WARNING 2 OF 2", proc.stdout)
        self.assertNotIn("DRY RUN", proc.stdout)

    def test_drive_list_hides_system_disk_and_non_usb(self) -> None:
        proc = run_list_drives()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("/dev/sdb", proc.stdout)
        self.assertIn("Test USB Drive", proc.stdout)
        self.assertNotIn("/dev/sda", proc.stdout)
        self.assertNotIn("/dev/sdc", proc.stdout)
        self.assertNotIn("/dev/nvme0n1", proc.stdout)

    def test_size_too_large_for_drive_is_rejected(self) -> None:
        proc, _ = run_cli("1\nYEs\nYEs\n5\n4\n1\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("too small for the 32 GB option", proc.stdout)
        self.assertIn("Choose live systems for a 16 GB USB", proc.stdout)
        self.assertIn("DRY RUN", proc.stdout)

    def test_customize_cannot_exceed_budget(self) -> None:
        # 8 GB budget, clear the mix, add Ubuntu (6.48), try GParted (0.72, no room), add Clonezilla.
        proc, _ = run_cli("1\nYEs\nYEs\n2\n2\nn\n1\n11\n12\ni\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("Cannot add GParted Live", proc.stdout)
        self.assertIn("Added Clonezilla Live", proc.stdout)
        plan = proc.stdout.split("Installation plan", 1)[1]
        self.assertIn("Ubuntu Desktop 26.04.1 LTS", plan)
        self.assertIn("Clonezilla Live 3.3.5-11", plan)
        self.assertNotIn("GParted Live", plan.split("DRY RUN", 1)[0])

    def test_category_toggle_and_back_to_size_menu(self) -> None:
        # Pick 4 GB, customize, go back, change to 8 GB, install the mix.
        proc, _ = run_cli("1\nYEs\nYEs\n1\n2\nb\n3\n2\n1\n")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("Choose live systems for an 8 GB USB", proc.stdout)
        self.assertIn("Everyday Mix", proc.stdout)
        self.assertIn("DRY RUN", proc.stdout)

    def test_cancel_at_size_menu(self) -> None:
        proc, _ = run_cli("1\nYEs\nYEs\n0\n")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("Cancelled", proc.stdout)
        self.assertNotIn("DRY RUN", proc.stdout)

    def test_closed_input_does_not_claim_success(self) -> None:
        proc, _ = run_cli("1\nYEs\n")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Nothing was written", proc.stdout)
        self.assertNotIn("DRY RUN", proc.stdout)


class _RangeHandler(BaseHTTPRequestHandler):
    payload = b"LiveVentoyLib test payload\n" * 4000
    ranges: list = []

    def log_message(self, *args) -> None:  # noqa: D401
        return

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/html":
            body = b"<html><body>not a file</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        range_header = self.headers.get("Range")
        start = 0
        if range_header and range_header.startswith("bytes="):
            start = int(range_header[6:].split("-", 1)[0])
        self.ranges.append(start)
        body = self.payload[start:]
        if start > 0:
            self.send_response(206)
            self.send_header(
                "Content-Range", f"bytes {start}-{len(self.payload) - 1}/{len(self.payload)}"
            )
        else:
            self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class DownloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _RangeHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.payload = _RangeHandler.payload
        cls.sha = hashlib.sha256(cls.payload).hexdigest()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self) -> None:
        _RangeHandler.ranges.clear()

    def test_resumes_partial_file_and_verifies(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            dest = Path(temp) / "file.iso"
            part = dest.with_name(dest.name + ".part")
            part.write_bytes(self.payload[:3000])
            messages: list = []
            download_file(
                self.base + "/file.iso",
                dest,
                self.sha,
                size_bytes=len(self.payload),
                label="Test ISO",
                out=messages.append,
            )
            self.assertEqual(dest.read_bytes(), self.payload)
            self.assertFalse(part.exists())
            self.assertEqual(_RangeHandler.ranges, [3000])

            # A second run reuses the verified file without asking the server.
            download_file(
                self.base + "/file.iso",
                dest,
                self.sha,
                size_bytes=len(self.payload),
                label="Test ISO",
                out=messages.append,
            )
            self.assertEqual(_RangeHandler.ranges, [3000])
            self.assertTrue(any("already in cache" in m for m in messages))

    def test_bad_checksum_is_rejected_and_partial_removed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            dest = Path(temp) / "bad.iso"
            with self.assertRaises(DownloadError) as ctx:
                download_file(
                    self.base + "/file.iso",
                    dest,
                    "0" * 64,
                    size_bytes=len(self.payload),
                    label="Bad ISO",
                    out=lambda _: None,
                )
            self.assertIn("SHA-256", str(ctx.exception))
            self.assertFalse(dest.exists())
            self.assertFalse(dest.with_name(dest.name + ".part").exists())

    def test_html_page_is_not_saved_as_an_iso(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            dest = Path(temp) / "page.iso"
            with self.assertRaises(DownloadError) as ctx:
                download_file(
                    self.base + "/html",
                    dest,
                    self.sha,
                    size_bytes=len(self.payload),
                    label="Fake ISO",
                    out=lambda _: None,
                )
            self.assertIn("web page", str(ctx.exception))
            self.assertFalse(dest.exists())


if __name__ == "__main__":
    unittest.main()
