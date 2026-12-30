"""Download syslinux tarball and extract bootloader binaries.

Cross-platform: works on Linux/macOS/Windows since syslinux ships pre-built
x86 boot blobs (they're target binaries, not host binaries).
"""
from __future__ import annotations

import gzip
import shutil
import ssl
import stat
import tarfile
import tempfile
import urllib.request
import zlib
from pathlib import Path
from typing import Callable

import certifi

from .platform import cache_dir


# certifi's CA bundle; portable across host Pythons that may lack a
# usable system trust store (notably the python.org macOS builds and
# PyInstaller-bundled Pythons), where the default SSL context yields
# "CERTIFICATE_VERIFY_FAILED" against any HTTPS URL.
_SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())


# Files we extract from the BIOS variant of syslinux. menu.c32 and
# vesamenu.c32 depend on the lib*.c32 modules since syslinux 5.x.
REQUIRED_BIOS_FILES = [
    "isolinux.bin",
    "memdisk",
    "ldlinux.c32",
    "libcom32.c32",
    "libutil.c32",
    "libmenu.c32",
    "menu.c32",
    "vesamenu.c32",
    "libgpl.c32",
    "chain.c32",
    "reboot.c32",
    # ACPI power-off shim; backs the "Shutdown" menu entry. Issues an
    # ACPI S5 transition via int 15h AX=5307h. Works on any real or
    # virtual BIOS-flavored machine with ACPI (i.e. everything since
    # ~1999); falls through silently on the rare bare hardware where
    # ACPI isn't wired up.
    "poweroff.c32",
]


def syslinux_cache_dir(version: str) -> Path:
    d = cache_dir() / "syslinux" / version
    d.mkdir(parents=True, exist_ok=True)
    return d


def syslinux_tarball_url(version: str) -> str:
    return (
        f"https://mirrors.edge.kernel.org/pub/linux/utils/boot/syslinux/"
        f"syslinux-{version}.tar.gz"
    )


def _nonempty_file(path: Path) -> bool:
    try:
        info = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size > 0


def have_syslinux_files(version: str) -> bool:
    d = syslinux_cache_dir(version)
    return all(_nonempty_file(d / f) for f in REQUIRED_BIOS_FILES)


def _download_to(
    url: str,
    dest: Path,
    label: str,
    progress: Callable[[str, float], None] | None,
) -> None:
    """HTTPS GET `url` into `dest`, streaming with progress callbacks.

    Uses certifi's CA bundle via _SSL_CONTEXT so the download succeeds
    even on hosts without a usable system trust store (notably the
    python.org macOS builds and PyInstaller-bundled Pythons).
    """
    req = urllib.request.Request(url, headers={
        "User-Agent": "floppybootcd/syslinux-fetcher",
    })
    with urllib.request.urlopen(req, context=_SSL_CONTEXT) as resp:
        total = int(resp.headers.get("Content-Length", "0") or 0)
        read = 0
        with open(dest, "wb") as out:
            while True:
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                read += len(chunk)
                if progress and total > 0:
                    progress(label, min(1.0, read / total))


class _InvalidSyslinuxArchive(RuntimeError):
    """The archive is unreadable or lacks nonempty required BIOS members."""


def _extract_modules(
    archive: Path,
    staging: Path,
    progress: Callable[[str, float], None] | None,
) -> None:
    """Validate an archive and write only its required BIOS files to staging."""
    if progress:
        progress("Extracting syslinux modules...", -1.0)

    needed = set(REQUIRED_BIOS_FILES)
    found: set[str] = set()
    try:
        # Keep local filesystem errors distinct from malformed gzip/tar data.
        # Streaming avoids reading the entire tarball into memory.
        with archive.open("rb") as source, gzip.GzipFile(fileobj=source) as decoded:
            with tarfile.open(fileobj=decoded, mode="r|") as tar:
                for member in tar:
                    if not member.isfile() or member.size <= 0:
                        continue
                    name = Path(member.name).name
                    if name not in needed or name in found:
                        continue
                    # Ignore the non-BIOS variants under efi32/efi64.
                    lower = member.name.lower()
                    if "/efi32/" in lower or "/efi64/" in lower:
                        continue
                    f = tar.extractfile(member)
                    if f is None:
                        continue
                    with f, (staging / name).open("wb") as out:
                        shutil.copyfileobj(f, out)
                    found.add(name)
                    if progress:
                        progress(f"Extracted {name}", len(found) / len(needed))
            # tar can stop at its end-of-archive blocks before gzip checks its
            # trailer. Consume through EOF to detect interrupted downloads.
            while decoded.read(64 * 1024):
                pass
    except (tarfile.TarError, gzip.BadGzipFile, EOFError, zlib.error) as e:
        raise _InvalidSyslinuxArchive(f"Invalid syslinux tarball: {e}") from e

    missing = needed - found
    if missing:
        raise _InvalidSyslinuxArchive(
            f"Could not find these files in syslinux tarball: "
            f"{', '.join(sorted(missing))}"
        )


def fetch_syslinux(
    version: str,
    progress: Callable[[str, float], None] | None = None,
    force: bool = False,
) -> Path:
    """Ensure syslinux binaries are cached locally. Returns the cache dir.

    progress(message, fraction) where fraction is 0..1 or -1 for indeterminate.
    """
    d = syslinux_cache_dir(version)
    if not force and have_syslinux_files(version):
        if progress:
            progress("Using cached syslinux binaries.", 1.0)
        return d

    tarball = d / f"syslinux-{version}.tar.gz"
    url = syslinux_tarball_url(version)

    # Use a unique directory on the same filesystem. A killed download never
    # truncates a previous archive or exposes a new partial archive at its
    # final name. Its staged files are ignored by the warm-cache check.
    with tempfile.TemporaryDirectory(prefix=".syslinux-", dir=d) as temporary:
        staging = Path(temporary)
        use_cached = not force and _nonempty_file(tarball)
        if use_cached:
            try:
                _extract_modules(tarball, staging, progress)
            except _InvalidSyslinuxArchive:
                # An older interrupted or incomplete cache gets one retry.
                # Do not touch the original until its replacement validates.
                use_cached = False
                if progress:
                    progress("Cached syslinux archive is incomplete or corrupt; retrying.", -1.0)

        if not use_cached:
            if progress:
                progress(f"Downloading syslinux {version}...", -1.0)
            replacement = staging / tarball.name
            try:
                _download_to(url, replacement,
                             label=f"Downloading syslinux {version}...",
                             progress=progress)
            except Exception as e:
                raise RuntimeError(
                    f"Failed to download syslinux {version} from {url}: {e}"
                ) from e

            _extract_modules(replacement, staging, progress)
            replacement.replace(tarball)

        # Do not publish any module before the entire required set validates.
        # Each individual file is replaced without exposing a partial write.
        for name in REQUIRED_BIOS_FILES:
            (staging / name).replace(d / name)

    if progress:
        progress("Syslinux ready.", 1.0)
    return d


def clear_cache(version: str | None = None) -> None:
    base = cache_dir() / "syslinux"
    if not base.exists():
        return
    if version is None:
        shutil.rmtree(base, ignore_errors=True)
    else:
        shutil.rmtree(base / version, ignore_errors=True)
