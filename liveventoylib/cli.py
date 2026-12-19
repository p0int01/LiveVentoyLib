"""Interactive command-line wizard for LiveVentoyLib."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import textwrap
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from . import __version__
from .catalog import (
    Catalog,
    CatalogError,
    Iso,
    budget_bytes,
    drive_fits_size,
    format_gb,
    format_gib,
    load_catalog,
    select_all_that_fit,
    selection_total,
    try_add_iso,
    try_toggle_category,
)
from .disks import (
    Disk,
    DiskError,
    assert_block_device,
    list_usb_disks,
    validate_target,
)
from .download import DownloadError, cache_dir, download_file, free_space_for, human_bytes
from .ui import (
    Cancelled,
    ask,
    bold,
    cyan,
    dim,
    green,
    is_exact_confirmation,
    print_rule,
    red,
    yellow,
)
from .ventoy import (
    MountedVentoy,
    VentoyError,
    copy_isos,
    install_ventoy,
    missing_tools,
    prepare_ventoy,
    wait_for_ventoy_partition,
)

LIVE_BOOT_TEXT = (
    "Live boot lets you run a complete operating system straight from a USB drive without "
    "installing it or changing the system on your computer. Plug in the drive, boot from it, "
    "and use the OS as normal. When you reboot and remove the drive, your PC is back as it was."
)
BACK = object()
PREFLIGHT_FREE_HEADROOM = 256 * 1024 * 1024


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="liveventoy",
        description=(
            "Install Ventoy and a choice of Linux live systems on one USB drive. "
            "You pick the drive and pass two safety warnings by typing YEs."
        ),
        epilog=(
            "Examples:\n"
            "  ./liveventoy                 build a USB drive (asks for administrator rights)\n"
            "  ./liveventoy --dry-run       try the menus and see the plan, with no writes\n"
            "  ./liveventoy --list-drives   show removable USB drives\n"
            "  ./liveventoy --list-isos     show groups, systems, checksums, and mixes\n"
            "  ./liveventoy --cache /data/lv  keep downloads in another folder"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="run the menus and print the plan without downloading or changing any disk",
    )
    parser.add_argument(
        "--list-drives",
        action="store_true",
        help="list removable USB drives, then exit",
    )
    parser.add_argument(
        "--list-isos",
        action="store_true",
        help="list the catalog, checksums, and size mixes, then exit",
    )
    parser.add_argument(
        "--cache",
        metavar="DIR",
        help="folder for downloads (default: /var/cache/liveventoy as root, else ~/.cache/liveventoy)",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"LiveVentoyLib {__version__}",
    )
    return parser


def ensure_linux() -> bool:
    if sys.platform.startswith("linux"):
        return True
    print(red("Error: LiveVentoyLib runs on Linux only."))
    print("This version uses the Linux Ventoy installer and Linux drive tools.")
    return False


def ensure_root(argv: Sequence[str]) -> None:
    """Re-run through sudo when the launcher was not used."""
    if os.geteuid() == 0:
        return
    sudo = shutil.which("sudo")
    if not sudo:
        raise SystemExit(
            "Error: administrator rights are needed to format a USB drive, and sudo was not found.\n"
            "Run the tool as root (for example: su -c './liveventoy')."
        )
    print("Administrator rights are needed to format the USB drive.")
    print("sudo may ask for your password. The drive is not touched until the plan is confirmed.")
    sys.stdout.flush()
    try:
        os.execvp(sudo, [sudo, sys.executable, "-m", "liveventoylib", *argv])
    except OSError as exc:
        raise SystemExit(f"Error: could not start sudo: {exc}") from exc


def print_banner(catalog: Catalog) -> None:
    print()
    print(bold("LiveVentoyLib"))
    print("One Ventoy USB drive with a bundle of Linux live systems.")
    print(
        f"Ventoy {catalog.ventoy.version}  |  {len(catalog.isos)} systems in "
        f"{len(catalog.categories)} groups  |  catalog checked {catalog.checked_on}"
    )
    print_rule("=")


def print_drives(drives: List[Disk], title: str = "Removable USB drives") -> None:
    if not drives:
        return
    print(bold(title))
    for index, disk in enumerate(drives, 1):
        serial = f"  S/N {disk.serial}" if disk.serial else ""
        mounted = "  [mounted]" if disk.mounts else ""
        print(
            f"  {index}) {disk.path:<13} {disk.display_name}  "
            f"{format_gb(disk.size_bytes)} ({format_gib(disk.size_bytes)}){serial}{mounted}"
        )


def print_catalog(catalog: Catalog) -> None:
    print(bold("Live systems by group"))
    for category in catalog.categories:
        print()
        print(cyan(category.name) + " - " + category.summary)
        for iso in catalog.isos_in(category.id):
            print(f"  {iso.id:<12} {iso.label:<32} {format_gb(iso.size_bytes):>9}")
            print(f"               {dim(iso.description)}")
            print(f"               file: {iso.filename}")
            print(f"               url:  {iso.url}")
            print(f"               sha256: {iso.sha256}")

    print()
    print(bold("Size mixes"))
    for size_gb in catalog.size_options_gb:
        preset = catalog.preset(size_gb)
        isos = catalog.ordered(preset.iso_ids)
        total = selection_total(catalog, preset.iso_ids)
        print(
            f"  {size_gb:>2} GB  {preset.label:<14} {format_gb(total):>9} of "
            f"{format_gb(budget_bytes(size_gb))} budget  ({len(isos)} systems)"
        )
        print("         " + ", ".join(iso.label for iso in isos))

    print()
    print(
        f"Ventoy {catalog.ventoy.version}: {catalog.ventoy.url}\n"
        f"  sha256: {catalog.ventoy.sha256}\n"
        f"Catalog checked on {catalog.checked_on}. A 10 percent space reserve is kept for "
        "Ventoy and the filesystem."
    )


def pick_drive(drives: List[Disk]) -> Disk:
    print(bold("Step 1 of 5: Pick the USB drive"))
    print("Only removable USB disks are listed. The disk that holds your running system is never shown.")
    print()
    print_drives(drives)
    print()
    while True:
        answer = ask(f"Pick a drive [1-{len(drives)}] (0 to cancel): ").strip().lower()
        if answer in ("0", "q", "quit", "cancel"):
            raise Cancelled("Cancelled. Nothing was written to any drive.", code=0)
        if answer.isdigit():
            index = int(answer)
            if 1 <= index <= len(drives):
                return drives[index - 1]
        print(yellow(f"Enter a number from 1 to {len(drives)}, or 0 to cancel."))


def confirm_warnings(target: Disk) -> None:
    print()
    print(bold("Step 2 of 5: Safety checks"))
    print()
    print(red("=" * 72))
    print(red("SAFETY WARNING 1 OF 2: THE DRIVE WILL BE ERASED"))
    print(red("=" * 72))
    print(f"Drive:  {target.path}  {target.display_name}  ({format_gb(target.size_bytes)} / {format_gib(target.size_bytes)})")
    if target.serial:
        print(f"Serial: {target.serial}")
    print()
    print("Ventoy will reformat this drive. Every file, partition, and operating system")
    print("on it will be destroyed. This cannot be undone.")
    print("Other drives are not touched by this tool. Unplug other USB drives if you are unsure.")
    print()
    print(yellow("To pass this warning, type exactly: YEs"))
    print(dim("Capital Y, capital E, lowercase s. Any other answer stops the tool."))
    answer = ask("Type YEs to continue: ")
    if not is_exact_confirmation(answer):
        raise Cancelled(
            "Confirmation failed. You must type YEs exactly. Nothing was written to any drive.",
            code=1,
        )

    print()
    print(red("=" * 72))
    print(red("SAFETY WARNING 2 OF 2: LIVE BOOT"))
    print(red("=" * 72))
    print(textwrap.fill(LIVE_BOOT_TEXT, width=76))
    print()
    print(f"If you continue, {target.path} ({target.display_name}) will be erased.")
    print("It will hold Ventoy and the live systems you pick in the next steps.")
    print("The operating system on your computer will not be installed or changed.")
    print()
    print(yellow("To pass this warning, type exactly: YEs"))
    answer = ask("Type YEs to continue: ")
    if not is_exact_confirmation(answer):
        raise Cancelled(
            "Confirmation failed. You must type YEs exactly. Nothing was written to any drive.",
            code=1,
        )
    print()
    print(green("Both safety checks passed. No disk has been changed yet."))


def choose_size(catalog: Catalog, target: Disk) -> int:
    options = catalog.size_options_gb
    fitting = [gb for gb in options if drive_fits_size(target.size_bytes, gb)]
    matching = max(fitting) if fitting else None

    print()
    print(bold("Step 3 of 5: Choose the USB size"))
    print(
        f"Your drive: {target.path}  {target.display_name}  "
        f"{format_gb(target.size_bytes)} ({format_gib(target.size_bytes)})"
    )
    print("This sets the space budget for live systems. Pick your drive's size class, or a smaller one.")
    print("A 10 percent reserve stays free for Ventoy and the filesystem.")
    print()
    for index, size_gb in enumerate(options, 1):
        fits = drive_fits_size(target.size_bytes, size_gb)
        tag = ""
        if size_gb == matching:
            tag = "  <- matches this drive"
        elif not fits:
            tag = "  (too small for this drive)"
        print(f"  {index}) {size_gb:>2} GB{tag}")
    print("  0) Cancel")
    print()

    while True:
        answer = ask(f"Pick a size [1-{len(options)}] (0 to cancel): ").strip().lower()
        if answer in ("0", "q", "quit", "cancel"):
            raise Cancelled("Cancelled. Nothing was written to any drive.", code=0)
        if answer.isdigit():
            index = int(answer)
            if 1 <= index <= len(options):
                size_gb = options[index - 1]
                if not drive_fits_size(target.size_bytes, size_gb):
                    print(
                        yellow(
                            f"{target.path} is too small for the {size_gb} GB option. "
                            "Pick a smaller size or use a larger drive."
                        )
                    )
                    continue
                return size_gb
        print(yellow(f"Enter a number from 1 to {len(options)}, or 0 to cancel."))


def show_preset(catalog: Catalog, size_gb: int) -> None:
    preset = catalog.preset(size_gb)
    isos = catalog.ordered(preset.iso_ids)
    total = selection_total(catalog, preset.iso_ids)
    budget = budget_bytes(size_gb)
    print(bold(f"Recommended for {size_gb} GB: {preset.label}"))
    for iso in isos:
        category = catalog.categories_by_id[iso.category]
        print(
            f"  - {iso.label:<30} {category.name:<16} {format_gb(iso.size_bytes):>9}"
        )
    print(
        f"  Total: {format_gb(total)} of {format_gb(budget)} budget  "
        f"({format_gb(budget - total)} free)"
    )
    print()


def customize_selection(catalog: Catalog, size_gb: int, preset_label: str, preset_ids: Sequence[str]):
    budget = budget_bytes(size_gb)
    selected: Set[str] = set(preset_ids)
    index_by_id = {iso.id: index for index, iso in enumerate(catalog.isos, 1)}
    categories = catalog.categories

    while True:
        total = selection_total(catalog, selected)
        print()
        print(bold(f"Customize the {size_gb} GB plan"))
        print(
            f"Selected: {len(selected)} of {len(catalog.isos)} systems  |  "
            f"{format_gb(total)} of {format_gb(budget)}  |  {format_gb(budget - total)} free"
        )
        print()
        for category in categories:
            members = catalog.isos_in(category.id)
            chosen = sum(1 for iso in members if iso.id in selected)
            print(cyan(category.name) + f"  ({chosen}/{len(members)} selected)")
            for iso in members:
                mark = "x" if iso.id in selected else " "
                print(
                    f"  {index_by_id[iso.id]:>2}) [{mark}] {iso.label:<31} "
                    f"{format_gb(iso.size_bytes):>9}"
                )
        print()
        print("Commands:")
        print("  number   add or remove one system (for example: 3)")
        toggle_help = "   ".join(
            f"t{index}={category.name}" for index, category in enumerate(categories, 1)
        )
        print(f"  {toggle_help}")
        print("           toggle every system in that group")
        print("  s        add every system that still fits")
        print("  n        select none")
        print(f"  r        reset to the {preset_label}")
        print("  i        install the selected systems")
        print("  b        go back")
        print("  q        cancel")
        print()
        command = ask("Command: ").strip()
        low = command.lower()

        if low in ("q", "quit", "cancel", "0"):
            raise Cancelled("Cancelled. Nothing was written to any drive.", code=0)
        if low in ("b", "back"):
            return BACK
        if low in ("i", "install", "done"):
            if not selected:
                print(yellow("Select at least one system first."))
                continue
            return catalog.ordered(selected)
        if low in ("n", "none"):
            selected.clear()
            print("Selection cleared.")
            continue
        if low in ("r", "reset"):
            selected = set(preset_ids)
            print(f"Reset to the {preset_label}.")
            continue
        if low in ("s", "all"):
            added = 0
            running = total
            for iso in catalog.isos:
                if iso.id not in selected and running + iso.size_bytes <= budget:
                    selected.add(iso.id)
                    running += iso.size_bytes
                    added += 1
            print(f"Added {added} system(s) that fit." if added else "No more systems fit in the free space.")
            continue
        if low.startswith("t") and low[1:].isdigit():
            cat_index = int(low[1:])
            if 1 <= cat_index <= len(categories):
                _, message = try_toggle_category(catalog, selected, categories[cat_index - 1].id, budget)
                print(message)
                continue
        if command.isdigit():
            iso_index = int(command)
            if 1 <= iso_index <= len(catalog.isos):
                _, message = try_add_iso(catalog, selected, catalog.isos[iso_index - 1].id, budget)
                print(message)
                continue
        print(
            yellow(
                f"Unknown command. Use a number from 1 to {len(catalog.isos)}, "
                f"t1-t{len(categories)}, s, n, r, i, b, or q."
            )
        )


def choose_bundle(catalog: Catalog, size_gb: int):
    preset = catalog.preset(size_gb)
    preset_ids = list(preset.iso_ids)
    article = "an" if size_gb in (8, 11, 18) else "a"
    while True:
        print()
        print(bold(f"Step 4 of 5: Choose live systems for {article} {size_gb} GB USB"))
        show_preset(catalog, size_gb)
        print(f"  1) Install the {preset.label} ({len(preset_ids)} systems)")
        print("  2) Customize (choose groups or single systems)")
        print("  3) Change the USB size")
        print("  0) Cancel")
        print()
        while True:
            answer = ask("Pick one [1-3] (0 to cancel): ").strip().lower()
            if answer in ("0", "q", "quit", "cancel"):
                raise Cancelled("Cancelled. Nothing was written to any drive.", code=0)
            if answer == "1":
                return catalog.ordered(preset_ids)
            if answer == "2":
                result = customize_selection(catalog, size_gb, preset.label, preset_ids)
                if result is BACK:
                    break  # Show the bundle menu again.
                return result
            if answer == "3":
                return BACK
            print(yellow("Enter 1, 2, 3, or 0 to cancel."))


def print_plan(catalog: Catalog, target: Disk, isos: List[Iso], size_gb: int) -> None:
    budget = budget_bytes(size_gb)
    total = sum(iso.size_bytes for iso in isos)
    print()
    print_rule("=")
    print(bold("Installation plan"))
    print(
        f"  Drive:      {target.path}  {target.display_name}  "
        f"({format_gb(target.size_bytes)} / {format_gib(target.size_bytes)})"
    )
    if target.serial:
        print(f"  Serial:     {target.serial}")
    print(f"  Size plan:  {size_gb} GB  (ISO budget {format_gb(budget)}, {format_gb(budget - total)} free)")
    print(f"  Ventoy:     {catalog.ventoy.version}  (MBR partition style, Secure Boot support on)")
    print(f"  Live systems ({len(isos)}, {format_gb(total)}):")
    for iso in isos:
        category = catalog.categories_by_id[iso.category]
        print(
            f"    - {iso.label:<31} {category.name:<16} {format_gb(iso.size_bytes):>9}  ->  /ISO/{category.name}/"
        )
    print_rule("=")


def print_dry_run(catalog: Catalog, target: Disk, isos: List[Iso], cache: Path) -> None:
    print()
    print(green("DRY RUN: no files were downloaded and no disk was changed."))
    print("A real run would now:")
    print(f"  1. Download and SHA-256 check Ventoy {catalog.ventoy.version} and {len(isos)} live systems.")
    print(f"     Downloads are kept in: {cache}")
    print(f"  2. Erase and format {target.path} ({target.display_name}) with Ventoy.")
    print("  3. Copy the systems to these folders on the drive:")
    for iso in isos:
        category = catalog.categories_by_id[iso.category]
        print(f"       /ISO/{category.name}/{iso.filename}")
    print("  4. Sync and unmount the drive.")
    print()
    print("Run ./liveventoy without --dry-run to do it for real.")


def estimated_download_bytes(cache: Path, isos: List[Iso], catalog: Catalog) -> int:
    """Bytes that are probably missing from the cache. Used for the free-space check."""
    needed = 0
    iso_dir = cache / "isos"
    for iso in isos:
        path = iso_dir / iso.filename
        try:
            present = path.is_file() and path.stat().st_size == iso.size_bytes
        except OSError:
            present = False
        if not present:
            needed += iso.size_bytes
    ventoy_root = cache / "ventoy" / f"ventoy-{catalog.ventoy.version}"
    if not (ventoy_root / "Ventoy2Disk.sh").is_file():
        needed += catalog.ventoy.size_bytes
    return needed


def run_wizard(catalog: Catalog, args: argparse.Namespace, phase: Dict[str, str]) -> int:
    print_banner(catalog)

    drives = list_usb_disks()
    if not drives:
        print(yellow("No removable USB drive was found."))
        print("Plug in the USB drive, wait a few seconds, and run again. Only USB disks are listed.")
        return 1
    target = pick_drive(drives)
    confirm_warnings(target)

    while True:
        size_gb = choose_size(catalog, target)
        selection = choose_bundle(catalog, size_gb)
        if selection is BACK:
            continue
        isos: List[Iso] = selection  # type: ignore[assignment]
        break

    total = sum(iso.size_bytes for iso in isos)
    if total > budget_bytes(size_gb):
        raise CatalogError("The selected systems do not fit in the chosen size. Nothing was written.")
    print_plan(catalog, target, isos, size_gb)

    cache = cache_dir(args.cache)
    if args.dry_run:
        print_dry_run(catalog, target, isos, cache)
        return 0

    print()
    print(bold("Step 5 of 5: Download, verify, and write"))
    print("The drive is NOT erased until every download has passed its SHA-256 check.")

    try:
        cache.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DownloadError(f"Cannot create the download cache {cache}: {exc}") from exc
    needed_free = estimated_download_bytes(cache, isos, catalog) + PREFLIGHT_FREE_HEADROOM
    free = free_space_for(cache)
    if free < needed_free:
        raise DownloadError(
            f"Not enough free space in the download cache {cache}.\n"
            f"  Need about {human_bytes(needed_free)} free, found {human_bytes(free)}.\n"
            f"  Free some space or choose another folder with --cache DIR.\n"
            "The USB drive was not erased."
        )

    # Check the drive again before doing any long work.
    assert_block_device(target.path)
    target = validate_target(target, list_usb_disks())

    phase["name"] = "downloading"
    print()
    print(bold("Downloading and checking files (the drive is still untouched)"))
    ventoy_dir = prepare_ventoy(cache, catalog, out=print)
    iso_dir = cache / "isos"
    for iso in isos:
        download_file(
            iso.url,
            iso_dir / iso.filename,
            iso.sha256,
            size_bytes=iso.size_bytes,
            label=iso.label,
            out=print,
        )

    print()
    print(green("All files are downloaded and verified. No errors found."))

    # The drive may have been unplugged or swapped while the downloads ran.
    assert_block_device(target.path)
    target = validate_target(target, list_usb_disks())

    phase["name"] = "formatting"
    print()
    print(bold(f"Erasing {target.path} and installing Ventoy {catalog.ventoy.version}..."))
    log_path = cache / "ventoy-install.log"
    install_ventoy(ventoy_dir, target.path, log_path, out=print)
    print("Waiting for the Ventoy data partition...")
    partition = wait_for_ventoy_partition(target.path)
    print(f"Ventoy data partition is ready: {partition}")
    # Give a desktop automounter a moment to mount the new partition.
    time.sleep(1.0)

    phase["name"] = "copying"
    print()
    print(bold("Copying live systems onto the USB drive..."))
    with MountedVentoy(partition) as mountpoint:
        print(f"Target folder: {mountpoint}/ISO/")
        copy_isos(mountpoint, isos, catalog, cache, out=print)

    phase["name"] = "done"
    print()
    print(green("Done. The USB drive is ready."))
    print(f"  Ventoy {catalog.ventoy.version} and {len(isos)} live systems are on {target.path}.")
    print("  The drive was synced. You can unplug it now.")
    print()
    print("How to use it:")
    print("  1. Reboot the computer and open its boot menu (often F12, F10, F11, Esc, or Del).")
    print("  2. Pick the USB drive, then pick a live system in the Ventoy menu.")
    print("  3. Reboot and remove the drive when you are finished. Your PC stays as it was.")
    print()
    print(f"Downloads stay in {cache} so a later run can reuse them.")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(raw_argv)

    try:
        catalog = load_catalog()
    except CatalogError as exc:
        print(red(f"Catalog error: {exc}"))
        return 1

    if args.list_isos:
        print_catalog(catalog)
        return 0

    if not ensure_linux():
        return 1

    if args.list_drives:
        try:
            drives = list_usb_disks()
        except DiskError as exc:
            print(red(f"Drive error: {exc}"))
            return 1
        if not drives:
            print("No removable USB drives found. Only USB disks are listed.")
            return 0
        print_drives(drives)
        return 0

    if not args.dry_run:
        ensure_root(raw_argv)
        missing = missing_tools()
        if missing:
            print(red("Error: some required Linux tools are missing:"))
            print("  " + ", ".join(missing))
            print("On Debian or Ubuntu: sudo apt install util-linux parted dosfstools exfatprogs")
            print("On Fedora:           sudo dnf install util-linux parted dosfstools exfatprogs")
            print("No disk was changed.")
            return 1

    phase = {"name": "planning"}
    try:
        return run_wizard(catalog, args, phase)
    except Cancelled as exc:
        print()
        print(exc.message)
        return exc.code
    except KeyboardInterrupt:
        print()
        if phase["name"] in ("formatting", "copying"):
            print(red("Interrupted during a write."))
            print("The USB drive may be incomplete. Do not trust its data. Run the tool again to rebuild it.")
        elif phase["name"] == "downloading":
            print("Interrupted. The USB drive was not erased. Partial downloads are kept for resume.")
        else:
            print("Interrupted. Nothing was written to any drive.")
        return 130
    except (DiskError, DownloadError, VentoyError, CatalogError) as exc:
        print()
        print(red("Error:") + f" {exc}")
        if phase["name"] in ("formatting", "copying"):
            print("The USB drive may be incomplete. Do not trust its data. Fix the problem and run again.")
        else:
            print("No disk was changed.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
