# LiveVentoyLib

Build one Ventoy USB drive with a bundle of Linux live systems, using one command.

`./liveventoy` lists the USB drives on your computer. You pick a drive, pass two safety warnings, pick a USB size (4, 8, 12, 16, or 32 GB), and pick a ready-made mix or build your own from five groups. The tool downloads and checks every file first. Only then does it format the drive, install Ventoy, and copy the live systems into grouped folders.

> **Live boot:** Live boot lets you run a complete operating system straight from a USB drive without installing it or changing the system on your computer. Plug in the drive, boot from it, and use the OS as normal. When you reboot and remove the drive, your PC is back as it was.

## Quick start

Requirements:

- A Linux computer. Windows and macOS are not supported as the host in this version.
- Python 3.9 or newer, Bash, and `sudo`.
- Internet access. The mixes are 3-27 GB of downloads.
- These Linux tools: `lsblk`, `parted`, `fdisk`, `blkid`, `blockdev`, `mount`, `umount`, `sync`, `dd`, `swapon`, `findmnt`.
- A target PC with a 64-bit x86 (amd64) processor. All systems in the catalog are amd64 live images.
- Free space for the download cache. The 4 GB mix needs about 3.2 GB; the 32 GB mix needs about 27 GB. Set `--cache DIR` to use another disk.

Run it from this folder:

```bash
./liveventoy
```

The launcher asks for administrator rights through `sudo` when needed. That is required to format a USB drive. You can try all menus and see the plan without changing anything or downloading anything:

```bash
./liveventoy --dry-run
```

Other read-only commands:

```bash
./liveventoy --list-drives   # show removable USB drives
./liveventoy --list-isos     # show groups, files, URLs, checksums, and mixes
./liveventoy --help
```

## What the command does

1. **Pick the drive.** Only whole disks with USB transport are listed. The disk that holds your running system (`/`, `/boot`, `/home`, `/usr`, or `/var` mounts) is never listed, even if it is connected by USB. The system checks the drive again before writing.
2. **Pass two safety warnings.** Each warning accepts only `YEs` (capital Y, capital E, lowercase s). Any other answer stops the tool before anything is written. There is no flag to skip these warnings.
3. **Choose the USB size.** Pick 4, 8, 12, 16, or 32 GB. The choice sets the space budget. An option that is too large for the real drive is rejected.
4. **Choose the live systems.** Install the recommended mix, or customize by group or by single system. The plan never goes over the size budget.
5. **Download, verify, format, copy.** Ventoy and every selected ISO are downloaded and checked against pinned SHA-256 values. If a download fails, the drive is still untouched. After all files pass, Ventoy formats the drive, and the files are copied to `/ISO/<Group>/<file>.iso`. Finally the drive is synced and unmounted.

Warning 1 covers erasing the selected drive. Warning 2 shows the live boot text above. Both are required, in order.

## Safety design

- **USB disks only.** Internal SATA, NVMe, and other non-USB disks are filtered out.
- **System disk protection.** A USB disk that holds the running system is excluded.
- **No raw device argument.** The only way to choose a target is from the scanned list.
- **Drive identity is checked again.** Before the long download, and again before formatting, the tool confirms the same path, disk name, serial number, and size are still present.
- **Downloads happen before the erase.** A network error, bad checksum, or full disk leaves the USB drive as it was.
- **All downloads are checked.** ISO sizes and SHA-256 hashes are pinned in the catalog. Ventoy's package is checked too.
- **Space reserve.** A plan may use at most 90 percent of the chosen size. The rest is headroom for Ventoy and the filesystem.
- **Honest failure messages.** If the power fails or you stop during formatting or copying, the tool says the drive may be incomplete.
- **Dry run.** `--dry-run` runs the full wizard, including both warnings, without root, downloads, or writes.

Formatting a drive is destructive. Keep backups. Unplug other USB drives before you start if you are not sure which one is which.

## Size options and mixes

Sizes use the common decimal GB label. The budget is 90 percent of the selected size.

| USB size | Mix | Live systems | ISO size | Budget |
| ---: | --- | --- | ---: | ---: |
| 4 GB | Starter Mix | Tails, GParted Live, Clonezilla Live | 3.14 GB | 3.60 GB |
| 8 GB | Everyday Mix | Linux Mint, antiX, GParted Live, Clonezilla Live | 6.79 GB | 7.20 GB |
| 12 GB | Balanced Mix | Kubuntu, Linux Mint, Tails, Clonezilla Live | 10.59 GB | 10.80 GB |
| 16 GB | Power Mix | Zorin OS, BackBox Linux, Tails, GParted Live, Clonezilla Live | 13.79 GB | 14.40 GB |
| 32 GB | Full Mix | Ubuntu, Zorin OS, Kubuntu, Parrot Security, Tails, GParted Live, Clonezilla Live | 26.70 GB | 28.80 GB |

You can pick a smaller size than the real drive. For example, choose 8 GB on a 16 GB drive to make a lighter build. Any space above the plan stays usable for other files on the Ventoy partition.

## Live systems by group

Files are copied to a folder named after the group, so the Ventoy boot menu stays tidy.

| Group | System | Version | Size | Folder on the drive |
| --- | --- | --- | ---: | --- |
| Everyday Linux | Ubuntu Desktop | 26.04.1 LTS | 6.48 GB | `/ISO/Everyday Linux/` |
| Everyday Linux | Linux Mint | 22.3 Cinnamon | 3.09 GB | `/ISO/Everyday Linux/` |
| Everyday Linux | Fedora Workstation | 45 | 2.93 GB | `/ISO/Everyday Linux/` |
| Windows Like | Zorin OS | 18.2 Core | 4.23 GB | `/ISO/Windows Like/` |
| Windows Like | Kubuntu | 26.04.1 LTS | 5.07 GB | `/ISO/Windows Like/` |
| Lightweight | Lubuntu | 26.04.1 LTS | 3.93 GB | `/ISO/Lightweight/` |
| Lightweight | antiX | 26.1 Full | 2.45 GB | `/ISO/Lightweight/` |
| Pentesting | Parrot Security | 7.5 | 7.77 GB | `/ISO/Pentesting/` |
| Pentesting | BackBox Linux | 10 | 6.42 GB | `/ISO/Pentesting/` |
| Rescue & Privacy | Tails | 7.19.1 | 1.90 GB | `/ISO/Rescue & Privacy/` |
| Rescue & Privacy | GParted Live | 1.8.1-6 | 0.72 GB | `/ISO/Rescue & Privacy/` |
| Rescue & Privacy | Clonezilla Live | 3.3.5-11 | 0.53 GB | `/ISO/Rescue & Privacy/` |

Ventoy version: **1.1.19**. Catalog checked on **2026-12-19**.

"Lightweight" means the system asks less of the computer. It does not mean 32-bit support. Use Pentesting systems only on machines and networks you own or are authorized to test.

## Customizing

Choose `Customize` after picking a size. The recommended mix starts selected. Commands are:

| Command | Action |
| --- | --- |
| a number, for example `3` | Add or remove that system |
| `t1` to `t5` | Toggle every system in that group |
| `s` | Add every system that still fits |
| `n` | Select none |
| `r` | Reset to the recommended mix |
| `i` | Install the selected systems |
| `b` | Go back to the mix menu |
| `q` | Cancel |

A system that does not fit is not added, and the menu says so. `b` in the mix menu changes the USB size.

## Options

| Option | Meaning |
| --- | --- |
| `--dry-run` | Run the menus and show the plan. No root, no downloads, no disk changes. |
| `--list-drives` | List removable USB drives and exit. |
| `--list-isos` | List groups, systems, URLs, SHA-256 values, and mixes. |
| `--cache DIR` | Store downloads in `DIR`. |
| `--version` | Show the tool version. |
| `--help` | Show help. |

The default download cache is `/var/cache/liveventoy` when running as root, or `~/.cache/liveventoy` otherwise. Set `LIVEVENTOY_CACHE` or `--cache` to change it. Verified files are reused. Stopped downloads keep a `.part` file and resume on the next run. Do not edit files in the cache; the SHA-256 check catches any change and downloads the file again.

## Booting a finished drive

1. Reboot the target computer and open its boot menu. The key is often F12, F10, F11, Esc, or Del.
2. Pick the USB drive, then pick a live system in the Ventoy menu.
3. Use the system as normal. Reboot and remove the drive when you are done.

Ventoy is installed with the default MBR partition style and Secure Boot support enabled. Some computers need you to enroll Ventoy's key (MOK) the first time Secure Boot is on, or to turn Secure Boot off in the firmware settings. A few distributions may need a different Ventoy boot mode from the menu.

## Updating the catalog

`liveventoylib/catalog.json` holds the Ventoy release, groups, ISO records, presets, sizes, URLs, file sizes, and SHA-256 values. Every ISO is an official download or an official mirror link. The tool rejects a catalog where a preset is over budget, a checksum is malformed, a filename is unsafe, or a group is missing. Update the file, then run the tests and `--list-isos`. Distro names and images belong to their projects; this tool is not affiliated with them.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The tests cover catalog and budget checks, exact `YEs` confirmation, drive filtering and target revalidation, download resume and checksum rejection, and the full dry-run wizard through a fake `lsblk`. They do not need root, a USB drive, or the internet.

## Status and limits

- Linux host only. Windows and macOS host support is not included.
- The target computer must boot amd64 live images (64-bit x86).
- Menus, catalog checks, the dry-run flow, the Ventoy download and extraction, and a real SourceForge/GParted download with SHA-256 verification were tested in the build environment.
- The physical steps (formatting a real USB drive with Ventoy, mounting the new partition, and copying ISOs to it) are implemented but were not run here because the build environment has no USB drive. Try the finished drive on a computer you can recover before you depend on it.
