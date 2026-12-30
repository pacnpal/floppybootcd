"""Tests for the syslinux tarball fetcher / extractor."""
from __future__ import annotations

import builtins
import io
import tarfile
from pathlib import Path

import pytest

from floppybootcd.core import syslinux_fetcher
from floppybootcd.core.syslinux_fetcher import (
    REQUIRED_BIOS_FILES,
    clear_cache,
    fetch_syslinux,
    have_syslinux_files,
    syslinux_cache_dir,
    syslinux_tarball_url,
)


@pytest.fixture
def isolated_cache(tmp_path, monkeypatch):
    """Redirect the cache_dir to a temp path."""
    monkeypatch.setattr(
        syslinux_fetcher, "cache_dir", lambda app_name="FloppyBootCD": tmp_path
    )
    return tmp_path


class TestPaths:
    def test_cache_dir_creates_versioned_subdir(self, isolated_cache):
        d = syslinux_cache_dir("6.03")
        assert d.is_dir()
        assert d.name == "6.03"

    def test_tarball_url_includes_version(self):
        url = syslinux_tarball_url("6.04")
        assert "syslinux-6.04.tar.gz" in url
        assert url.startswith("https://")


class TestHaveSyslinuxFiles:
    def test_false_when_empty(self, isolated_cache):
        assert have_syslinux_files("6.03") is False

    def test_true_when_all_present(self, isolated_cache):
        d = syslinux_cache_dir("6.03")
        for f in REQUIRED_BIOS_FILES:
            (d / f).write_bytes(b"\0")
        assert have_syslinux_files("6.03") is True

    def test_false_when_one_missing(self, isolated_cache):
        d = syslinux_cache_dir("6.03")
        for f in REQUIRED_BIOS_FILES[:-1]:
            (d / f).write_bytes(b"\0")
        assert have_syslinux_files("6.03") is False


def _make_tarball(path: Path, members: dict[str, bytes]) -> None:
    """Build a .tar.gz with the given {member_path: bytes}."""
    with tarfile.open(path, "w:gz") as tar:
        for name, data in members.items():
            buf = io.BytesIO(data)
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, buf)


class TestFetchSyslinux:
    def test_uses_cache_when_present(self, isolated_cache, monkeypatch):
        """If files are already cached, fetch must not download."""
        d = syslinux_cache_dir("6.03")
        for f in REQUIRED_BIOS_FILES:
            (d / f).write_bytes(b"\0")

        def boom(*args, **kwargs):
            raise AssertionError("Should not download when cached")

        monkeypatch.setattr(syslinux_fetcher, "_download_to", boom)
        result = fetch_syslinux("6.03")
        assert result == d

    def test_downloads_and_extracts(self, isolated_cache, monkeypatch):
        d = syslinux_cache_dir("6.03")

        def fake_download(url, dest, label=None, progress=None):
            members = {
                # The fetcher only uses basenames and skips efi32/efi64
                f"syslinux-6.03/bios/core/{f}": b"BIOS-" + f.encode()
                for f in REQUIRED_BIOS_FILES
            }
            _make_tarball(Path(dest), members)
            if progress:
                progress(label or "", 1.0)

        monkeypatch.setattr(syslinux_fetcher, "_download_to", fake_download)
        result = fetch_syslinux("6.03")
        assert result == d
        for f in REQUIRED_BIOS_FILES:
            assert (d / f).is_file()
            assert (d / f).read_bytes() == b"BIOS-" + f.encode()

    def test_skips_efi_variants(self, isolated_cache, monkeypatch):
        """efi32/efi64 paths must be ignored even when basename matches."""
        d = syslinux_cache_dir("6.03")

        def fake_download(url, dest, label=None, progress=None):
            members = {}
            # Add EFI variants FIRST so they would win if not filtered
            for f in REQUIRED_BIOS_FILES:
                members[f"syslinux-6.03/efi64/com32/{f}"] = b"EFI-WRONG"
            # Then BIOS variants
            for f in REQUIRED_BIOS_FILES:
                members[f"syslinux-6.03/bios/com32/{f}"] = b"BIOS-OK"
            _make_tarball(Path(dest), members)

        monkeypatch.setattr(syslinux_fetcher, "_download_to", fake_download)
        fetch_syslinux("6.03")
        for f in REQUIRED_BIOS_FILES:
            assert (d / f).read_bytes() == b"BIOS-OK", f"EFI variant leaked for {f}"

    def test_missing_files_raises_clear_error(self, isolated_cache, monkeypatch):
        def fake_download(url, dest, label=None, progress=None):
            # Only put one of the required files in the tarball.
            _make_tarball(Path(dest), {"syslinux-6.03/bios/isolinux.bin": b"x"})

        monkeypatch.setattr(syslinux_fetcher, "_download_to", fake_download)
        with pytest.raises(RuntimeError, match="Could not find these files"):
            fetch_syslinux("6.03")

    def test_download_failure_cleans_up_partial_tarball(self, isolated_cache, monkeypatch):
        d = syslinux_cache_dir("6.03")
        partial = d / "syslinux-6.03.tar.gz"

        def failing_download(url, dest, label=None, progress=None):
            Path(dest).write_bytes(b"partial")
            raise OSError("network down")

        monkeypatch.setattr(syslinux_fetcher, "_download_to", failing_download)
        with pytest.raises(RuntimeError, match="Failed to download"):
            fetch_syslinux("6.03")
        assert not partial.exists()

    def test_progress_callback_called(self, isolated_cache, monkeypatch):
        d = syslinux_cache_dir("6.03")
        for f in REQUIRED_BIOS_FILES:
            (d / f).write_bytes(b"\0")

        events = []
        fetch_syslinux("6.03", progress=lambda m, f: events.append((m, f)))
        assert any("cached" in m.lower() for m, _ in events)


class TestClearCache:
    def test_removes_specific_version(self, isolated_cache):
        d = syslinux_cache_dir("6.03")
        (d / "x").write_bytes(b"x")
        clear_cache("6.03")
        assert not d.exists()

    def test_removes_all_versions_when_no_arg(self, isolated_cache):
        d1 = syslinux_cache_dir("6.03")
        d2 = syslinux_cache_dir("6.04")
        (d1 / "x").write_bytes(b"x")
        (d2 / "y").write_bytes(b"y")
        clear_cache()
        assert not d1.exists()
        assert not d2.exists()

    def test_clear_when_nothing_cached_is_noop(self, isolated_cache):
        # Shouldn't raise even when the syslinux dir doesn't exist.
        clear_cache()
        clear_cache("6.03")


def _bios_members(payload: bytes = b"BIOS-") -> dict[str, bytes]:
    return {
        f"syslinux-6.03/bios/core/{name}": payload + name.encode()
        for name in REQUIRED_BIOS_FILES
    }


@pytest.mark.parametrize("corruption", ["empty-archive", "not-gzip", "missing", "empty-member", "truncated"])
def test_replaces_invalid_cached_archive(isolated_cache, monkeypatch, corruption):
    d = syslinux_cache_dir("6.03")
    archive = d / "syslinux-6.03.tar.gz"
    if corruption == "empty-archive":
        archive.write_bytes(b"")
    elif corruption == "not-gzip":
        archive.write_bytes(b"interrupted")
    else:
        members = _bios_members()
        if corruption == "missing":
            del members[next(iter(members))]
        elif corruption == "empty-member":
            members[next(iter(members))] = b""
        _make_tarball(archive, members)
        if corruption == "truncated":
            archive.write_bytes(archive.read_bytes()[:-8])
    calls = []

    def replacement(url, dest, label, progress):
        calls.append(dest)
        _make_tarball(dest, _bios_members())

    monkeypatch.setattr(syslinux_fetcher, "_download_to", replacement)
    assert fetch_syslinux("6.03") == d
    assert len(calls) == 1
    assert calls[0] != archive
    for name in REQUIRED_BIOS_FILES:
        assert (d / name).read_bytes() == b"BIOS-" + name.encode()
    assert fetch_syslinux("6.03") == d
    assert len(calls) == 1


def test_zero_byte_extracted_module_repaired_offline(isolated_cache, monkeypatch):
    d = syslinux_cache_dir("6.03")
    _make_tarball(d / "syslinux-6.03.tar.gz", _bios_members())
    for name in REQUIRED_BIOS_FILES:
        (d / name).write_bytes(b"cached")
    empty = d / REQUIRED_BIOS_FILES[0]
    empty.write_bytes(b"")

    def offline(*args, **kwargs):
        pytest.fail("A valid cached tarball must not need network access")

    monkeypatch.setattr(syslinux_fetcher, "_download_to", offline)
    assert not have_syslinux_files("6.03")
    assert fetch_syslinux("6.03") == d
    assert empty.read_bytes() == b"BIOS-" + empty.name.encode()


@pytest.mark.parametrize("failure", ["network-error", "interrupted", "missing", "corrupt"])
def test_failed_refresh_preserves_old_cache(isolated_cache, monkeypatch, failure):
    d = syslinux_cache_dir("6.03")
    archive = d / "syslinux-6.03.tar.gz"
    _make_tarball(archive, _bios_members(b"OLD-"))
    original = archive.read_bytes()
    for name in REQUIRED_BIOS_FILES:
        (d / name).write_bytes(b"OLD-" + name.encode())

    def bad_download(url, dest, label, progress):
        if failure == "missing":
            _make_tarball(dest, {next(iter(_bios_members())): b"NEW"})
        else:
            dest.write_bytes(b"partial")
        if failure == "network-error":
            raise OSError("offline")
        if failure == "interrupted":
            raise KeyboardInterrupt

    monkeypatch.setattr(syslinux_fetcher, "_download_to", bad_download)
    with pytest.raises(KeyboardInterrupt if failure == "interrupted" else RuntimeError):
        fetch_syslinux("6.03", force=True)

    assert archive.read_bytes() == original
    for name in REQUIRED_BIOS_FILES:
        assert (d / name).read_bytes() == b"OLD-" + name.encode()
    assert sorted(p.name for p in d.iterdir()) == sorted([archive.name, *REQUIRED_BIOS_FILES])


def test_bad_replacement_not_published_or_retried(isolated_cache, monkeypatch):
    d = syslinux_cache_dir("6.03")
    archive = d / "syslinux-6.03.tar.gz"
    archive.write_bytes(b"bad old cache")
    old = archive.read_bytes()
    calls = []

    def bad_download(url, dest, label, progress):
        calls.append(dest)
        _make_tarball(dest, {"syslinux-6.03/bios/isolinux.bin": b"only one"})

    monkeypatch.setattr(syslinux_fetcher, "_download_to", bad_download)
    with pytest.raises(RuntimeError, match="Could not find these files"):
        fetch_syslinux("6.03")
    assert len(calls) == 1
    assert archive.read_bytes() == old
    assert sorted(p.name for p in d.iterdir()) == [archive.name]


def test_cached_archive_permission_error_is_not_retried(isolated_cache, monkeypatch):
    d = syslinux_cache_dir("6.03")
    archive = d / "syslinux-6.03.tar.gz"
    _make_tarball(archive, _bios_members())
    original_open = Path.open
    original_builtin_open = builtins.open

    def denied(path, *args, **kwargs):
        if path == archive:
            raise PermissionError("denied")
        return original_open(path, *args, **kwargs)

    def denied_builtin(path, *args, **kwargs):
        if isinstance(path, (str, Path)) and Path(path) == archive:
            raise PermissionError("denied")
        return original_builtin_open(path, *args, **kwargs)

    def no_download(*args, **kwargs):
        pytest.fail("A local permission error is not a corrupt archive")

    monkeypatch.setattr(Path, "open", denied)
    monkeypatch.setattr(builtins, "open", denied_builtin)
    monkeypatch.setattr(syslinux_fetcher, "_download_to", no_download)
    with pytest.raises(PermissionError):
        fetch_syslinux("6.03")

def test_refresh_publishes_complete_replacement(isolated_cache, monkeypatch):
    d = syslinux_cache_dir("6.03")
    archive = d / "syslinux-6.03.tar.gz"
    _make_tarball(archive, _bios_members(b"OLD-"))
    old = archive.read_bytes()
    for name in REQUIRED_BIOS_FILES:
        (d / name).write_bytes(b"OLD-" + name.encode())

    def replacement(url, dest, label, progress):
        assert dest != archive
        _make_tarball(dest, _bios_members(b"NEW-"))
        assert archive.read_bytes() == old

    def check_during_extraction(message, fraction):
        if message.startswith("Extracted "):
            assert archive.read_bytes() == old
            for name in REQUIRED_BIOS_FILES:
                assert (d / name).read_bytes() == b"OLD-" + name.encode()

    monkeypatch.setattr(syslinux_fetcher, "_download_to", replacement)
    assert fetch_syslinux("6.03", force=True, progress=check_during_extraction) == d
    assert archive.read_bytes() != old
    for name in REQUIRED_BIOS_FILES:
        assert (d / name).read_bytes() == b"NEW-" + name.encode()
    assert sorted(p.name for p in d.iterdir()) == sorted([archive.name, *REQUIRED_BIOS_FILES])


def test_local_staging_failure_does_not_fetch_again(isolated_cache, monkeypatch):
    d = syslinux_cache_dir("6.03")
    archive = d / "syslinux-6.03.tar.gz"
    _make_tarball(archive, _bios_members())
    old = archive.read_bytes()
    original_open = Path.open

    def fail_write(path, mode="r", *args, **kwargs):
        if mode == "wb" and path.name in REQUIRED_BIOS_FILES:
            raise OSError("disk full")
        return original_open(path, mode, *args, **kwargs)

    def no_download(*a, **k):
        pytest.fail("Local staging failure must not cause a network retry")

    monkeypatch.setattr(Path, "open", fail_write)
    monkeypatch.setattr(syslinux_fetcher, "_download_to", no_download)
    with pytest.raises(OSError, match="disk full"):
        fetch_syslinux("6.03")
    assert archive.read_bytes() == old
    assert sorted(p.name for p in d.iterdir()) == [archive.name]
