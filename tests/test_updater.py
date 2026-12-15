"""Updater version comparison (pure, no network)."""

from __future__ import annotations

import json

import pytest

from dcmtoolkit import updater


def _release_json(tag: str, with_exe: bool = True, with_sha: bool = True) -> bytes:
    base = "https://github.com/towbinaj/DCMTools/releases/download"
    assets = []
    if with_exe:
        assets.append({"name": updater.ASSET_NAME, "size": 123,
                       "browser_download_url": f"{base}/{tag}/{updater.ASSET_NAME}"})
    if with_sha:
        assets.append({"name": updater.ASSET_NAME + ".sha256",
                       "browser_download_url":
                           f"{base}/{tag}/{updater.ASSET_NAME}.sha256"})
    return json.dumps({"tag_name": tag, "body": "notes", "assets": assets}).encode()


def test_is_newer():
    assert updater.is_newer("v1.1.0", "1.0.0")
    assert updater.is_newer("1.0.1", "1.0.0")
    assert updater.is_newer("v2.0", "1.9.9")
    assert not updater.is_newer("1.0.0", "1.0.0")
    assert not updater.is_newer("v1.0.0", "1.0.1")
    assert not updater.is_newer("v0.9", "1.0.0")


def test_parse_ver_tolerant():
    assert updater._parse_ver("v1.2.3") == (1, 2, 3)
    assert updater._parse_ver("1.2.3-beta") == (1, 2, 3)
    assert updater._parse_ver("") == (0,)


def test_can_self_update_is_false_in_dev():
    # Running under the interpreter (not frozen) -> no self-update.
    assert updater.can_self_update() is False


def test_is_github_https_accepts_only_github_over_https():
    ok = [
        "https://github.com/towbinaj/DCMTools/releases/download/v1/DICOMToolkit.exe",
        "https://api.github.com/repos/towbinaj/DCMTools/releases/latest",
        "https://objects.githubusercontent.com/github-production-release/x",
    ]
    bad = [
        "http://github.com/towbinaj/DCMTools/releases/download/v1/x.exe",  # not https
        "https://evil.example.com/DICOMToolkit.exe",                       # wrong host
        "https://github.com.evil.example/x.exe",                           # look-alike
        "ftp://github.com/x.exe",
        "",
        "not a url",
    ]
    for u in ok:
        assert updater._is_github_https(u), u
    for u in bad:
        assert not updater._is_github_https(u), u


def test_download_fails_closed_without_checksum(tmp_path):
    # Assessment F02/T20: an update with no published SHA-256 is refused before
    # any network access, rather than installed unverified.
    info = updater.UpdateInfo(
        version="9.9.9", tag="v9.9.9",
        url="https://github.com/towbinaj/DCMTools/releases/download/v9/DICOMToolkit.exe",
        size=0, sha256_url=None, notes="")
    with pytest.raises(ValueError):
        updater.download(info, tmp_path / "x.exe")


def test_download_rejects_non_github_url(tmp_path):
    info = updater.UpdateInfo(
        version="9.9.9", tag="v9.9.9",
        url="http://evil.example.com/DICOMToolkit.exe",
        size=0,
        sha256_url="https://github.com/towbinaj/DCMTools/releases/download/v9/DICOMToolkit.exe.sha256",
        notes="")
    with pytest.raises(ValueError):
        updater.download(info, tmp_path / "x.exe")


def test_latest_release_ignores_version(monkeypatch):
    # The component-repair path needs the latest release even when it is NOT
    # newer than what is installed, so the official (component-bundled) build
    # can be reinstalled. latest_release() must not apply the newer-than gate.
    monkeypatch.setattr(updater, "_get",
                        lambda url, timeout=15: _release_json("v0.0.1"))
    info = updater.latest_release()
    assert info is not None
    assert info.version == "0.0.1"
    assert updater._is_github_https(info.url)
    assert info.sha256_url and updater._is_github_https(info.sha256_url)


def test_latest_release_requires_verifiable_exe_asset(monkeypatch):
    monkeypatch.setattr(updater, "_get",
                        lambda url, timeout=15: _release_json("v9.9.9",
                                                              with_exe=False))
    assert updater.latest_release() is None


def test_check_latest_still_gates_on_newer(monkeypatch):
    # Older/equal release -> no update offered; a much newer one -> offered.
    monkeypatch.setattr(updater, "_get",
                        lambda url, timeout=15: _release_json("v0.0.1"))
    assert updater.check_latest() is None
    monkeypatch.setattr(updater, "_get",
                        lambda url, timeout=15: _release_json("v999.0.0"))
    info = updater.check_latest()
    assert info is not None and info.version == "999.0.0"


def test_missing_components_detects_absent_bundles(monkeypatch):
    import dcmtoolkit.paths as paths_mod
    import dcmtoolkit.tools.ohif as ohif_mod
    import dcmtoolkit.print2pacs.ffmpeg_tools as ff_mod

    monkeypatch.setattr(paths_mod, "is_frozen", lambda: True)

    # Both present -> nothing missing.
    monkeypatch.setattr(ohif_mod, "available", lambda: True)
    monkeypatch.setattr(ff_mod, "bundled_ffmpeg_present", lambda: True)
    assert updater.missing_components() == []

    # OHIF absent only.
    monkeypatch.setattr(ohif_mod, "available", lambda: False)
    assert updater.missing_components() == ["OHIF viewer"]

    # Both absent.
    monkeypatch.setattr(ff_mod, "bundled_ffmpeg_present", lambda: False)
    assert updater.missing_components() == ["OHIF viewer", "Video support (ffmpeg)"]


def test_missing_components_empty_in_dev(monkeypatch):
    # Not frozen -> components come from the fetch scripts; never prompt.
    import dcmtoolkit.paths as paths_mod
    monkeypatch.setattr(paths_mod, "is_frozen", lambda: False)
    assert updater.missing_components() == []
