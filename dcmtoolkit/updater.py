"""Self-update from GitHub Releases.

Checks the repository's latest release, and (for the built exe) downloads the
new ``DICOMToolkit.exe`` and swaps it in. Only HTTPS **GET** requests to GitHub
are made - nothing is ever uploaded (no destinations, settings, or logs leave
the machine). Settings live in ``DICOMToolkit-data/`` beside the exe and are
untouched by an update.
"""

from __future__ import annotations

import hashlib
import json
import os
import ssl
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from . import __version__
from .logging_setup import get_logger

log = get_logger("updater")

OWNER = "towbinaj"
REPO = "DCMTools"
ASSET_NAME = "DICOMToolkit.exe"
_API_LATEST = f"https://api.github.com/repos/{OWNER}/{REPO}/releases/latest"
_HEADERS = {"User-Agent": f"DICOMToolkit/{__version__}",
            "Accept": "application/vnd.github+json"}


@dataclass
class UpdateInfo:
    version: str          # e.g. "1.2.0"
    tag: str              # e.g. "v1.2.0"
    url: str              # exe download URL
    size: int
    sha256_url: str | None
    notes: str


def _is_github_https(url: str) -> bool:
    """True only for an ``https://`` URL on a GitHub-owned host.

    Release assets live on ``github.com`` and are served (after redirects) from
    ``*.githubusercontent.com``; the API is ``api.github.com``. Anything else -
    a plain-``http`` link or a foreign host slipped into an API response - is
    refused so a tampered manifest can't point the updater at attacker code.
    """
    try:
        p = urlparse(url)
    except ValueError:
        return False
    if p.scheme != "https" or not p.hostname:
        return False
    host = p.hostname.lower()
    return (host == "github.com" or host.endswith(".github.com")
            or host.endswith(".githubusercontent.com"))


def _parse_ver(s: str) -> tuple:
    out = []
    for part in str(s).strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out or [0])


def is_newer(latest: str, current: str) -> bool:
    return _parse_ver(latest) > _parse_ver(current)


def current_version() -> str:
    return __version__


def can_self_update() -> bool:
    """Self-replacement only works for the built (frozen) exe."""
    return bool(getattr(sys, "frozen", False))


def _get(url: str, timeout: int = 15) -> bytes:
    req = urllib.request.Request(url, headers=_HEADERS)
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        return r.read()


def latest_release(timeout: int = 15) -> UpdateInfo | None:
    """Return the latest release's exe UpdateInfo regardless of version.

    Used both by ``check_latest`` (which then applies the newer-than check) and
    by the component-repair path, which reinstalls the latest official build to
    restore an optional component even when the version is not newer. Never
    raises; returns None if offline, no release, or no verifiable exe asset.
    """
    try:
        data = json.loads(_get(_API_LATEST, timeout))
    except Exception as exc:  # noqa: BLE001 - offline / no releases / rate limit
        log.info("Update check skipped: %s", exc)
        return None
    tag = str(data.get("tag_name", "") or "")
    if not tag:
        return None
    exe_url = sha_url = None
    size = 0
    for a in data.get("assets", []) or []:
        name = a.get("name", "")
        dl = a.get("browser_download_url", "")
        # Only trust asset URLs that are https on a GitHub host.
        if name == ASSET_NAME and _is_github_https(dl):
            exe_url = dl
            size = int(a.get("size", 0) or 0)
        elif name == ASSET_NAME + ".sha256" and _is_github_https(dl):
            sha_url = dl
    if not exe_url:
        log.info("Release %s has no %s asset", tag, ASSET_NAME)
        return None
    return UpdateInfo(version=tag.lstrip("vV"), tag=tag, url=exe_url, size=size,
                      sha256_url=sha_url,
                      notes=str(data.get("body", "") or "")[:4000])


def check_latest(timeout: int = 15) -> UpdateInfo | None:
    """Return UpdateInfo if a *newer* release exists, else None. Never raises."""
    info = latest_release(timeout)
    if info is None or not is_newer(info.tag, __version__):
        return None
    return info


def missing_components() -> list[str]:
    """Friendly names of optional bundles absent from *this built exe*.

    The OHIF viewer and ffmpeg are fetched at build time and baked into the exe;
    a build packaged without them leaves the user stuck. This reports which are
    missing so the app can offer to reinstall the official build that includes
    them. Only meaningful for a frozen exe -- in a dev checkout the components
    come from the fetch scripts, so this returns an empty list.
    """
    from . import paths
    if not paths.is_frozen():
        return []
    missing: list[str] = []
    try:
        from .tools import ohif
        if not ohif.available():
            missing.append("OHIF viewer")
    except Exception:  # noqa: BLE001 - detection must never crash the app
        pass
    try:
        from .print2pacs import ffmpeg_tools
        if not ffmpeg_tools.bundled_ffmpeg_present():
            missing.append("Video support (ffmpeg)")
    except Exception:  # noqa: BLE001
        pass
    return missing


def download(info: UpdateInfo, dest: Path, progress=None,
             timeout: int = 300) -> Path:
    """Download the new exe to ``dest`` and verify its published SHA-256.

    Fails closed: the download URL (and the checksum URL) must be https on a
    GitHub host, and a published checksum is **required** - an update with no
    verifiable checksum is refused rather than installed unverified.
    """
    dest = Path(dest)
    if not _is_github_https(info.url):
        raise ValueError(f"Refusing non-GitHub/HTTPS download URL: {info.url}")
    if not info.sha256_url:
        raise ValueError(
            "No published SHA-256 checksum for this release - refusing to "
            "install an unverified update.")
    if not _is_github_https(info.sha256_url):
        raise ValueError(
            f"Refusing non-GitHub/HTTPS checksum URL: {info.sha256_url}")
    req = urllib.request.Request(info.url, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length", info.size or 0) or 0)
        done = 0
        while True:
            chunk = r.read(262144)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress and total:
                progress(done / total)
    expected = _get(info.sha256_url, 30).decode().split()[0].strip().lower()
    got = hashlib.sha256(dest.read_bytes()).hexdigest()
    if got != expected:
        dest.unlink(missing_ok=True)
        raise ValueError("SHA-256 mismatch - download rejected")
    return dest


def apply_update(info: UpdateInfo, progress=None) -> None:
    """Download the update and launch the swap helper; caller then exits.

    The downloaded exe is run with ``apply-update <target> <pid>``; it waits for
    this process to exit, copies itself over the current exe, and relaunches.
    """
    if not can_self_update():
        raise RuntimeError("Self-update is only available in the built exe.")
    target = Path(sys.executable).resolve()
    tmp = Path(tempfile.gettempdir()) / f"DICOMToolkit-{info.version}.exe"
    download(info, tmp, progress)
    flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0  # DETACHED | NEW_GROUP
    subprocess.Popen([str(tmp), "apply-update", str(target), str(os.getpid())],
                     close_fds=True, creationflags=flags)


def run_apply_update(target: str, pid: int) -> int:
    """Helper mode (invoked on the downloaded exe): swap it into ``target``.

    Waits for the old process to release the file, copies this exe over it, and
    relaunches. Called from main() for the ``apply-update`` CLI verb.
    """
    import shutil
    import time

    target_path = Path(target)
    me = Path(sys.executable).resolve()
    # Wait for the old exe to exit (it locks its own image file).
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            shutil.copy2(me, target_path)
            break
        except OSError:
            time.sleep(0.5)
    else:
        return 1
    try:
        subprocess.Popen([str(target_path)], close_fds=True)
    except OSError:
        return 1
    return 0
