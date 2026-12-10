"""Privacy-preserving checks for new Desk Sentry releases.

The check only ever tells the user that a release exists and opens its page:
nothing is downloaded or installed. Because that notice reaches every user who
opted in, a release is offered only when all of these hold:

* it is the repository's published, non-draft, non-prerelease "latest" release
  (a maintainer publishes it by hand; merging a pull request never does);
* its tag is a plain ``MAJOR.MINOR.PATCH`` version newer than the running one;
* it carries the complete set of files the release workflow builds, checksum
  file included (a half-uploaded or hand-made release is not offered);
* it has been public for ``MIN_RELEASE_AGE_SECONDS``. During that cooling-off
  period a bad release can be withdrawn before anyone is told about it:
  deleting it, or marking it a prerelease, makes GitHub's "latest" fall back.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from desk_sentry.project import GITHUB_REPOSITORY

_CHECK_INTERVAL_SECONDS = 24 * 60 * 60
# Three days: long enough for early adopters to report a broken release.
MIN_RELEASE_AGE_SECONDS = 72 * 60 * 60
# What packaging/build_release.py uploads; {version} is the tag without "v".
REQUIRED_ASSETS = (
    "DeskSentry-{version}-Setup.exe",
    "DeskSentry-{version}-portable.zip",
    "SHA256SUMS.txt",
)
_GITHUB_REPOSITORY_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
_SEMVER_RE = re.compile(
    r"(?:v)?"
    r"(?P<major>0|[1-9]\d*)\."
    r"(?P<minor>0|[1-9]\d*)\."
    r"(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<prerelease>"
    r"(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*"
    r"))?"
    r"(?:\+(?P<build>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?\Z"
)

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class AvailableRelease:
    """A newer stable release that can be offered to the user."""

    version: str
    url: str


@dataclass(frozen=True)
class UpdateCheckResult:
    """The observable outcome of one update-check decision."""

    attempted: bool
    checked_at: float
    available: AvailableRelease | None
    status: str = "latest"
    latest: AvailableRelease | None = None


@dataclass(frozen=True)
class _SemVer:
    major: int
    minor: int
    patch: int
    prerelease: tuple[str, ...]


def _parse_semver(version: str) -> _SemVer:
    match = _SEMVER_RE.fullmatch(version)
    if match is None:
        raise ValueError(f"invalid semantic version: {version!r}")
    prerelease = match.group("prerelease")
    return _SemVer(
        major=int(match.group("major")),
        minor=int(match.group("minor")),
        patch=int(match.group("patch")),
        prerelease=tuple(prerelease.split(".")) if prerelease else (),
    )


def _compare_prerelease(left: tuple[str, ...], right: tuple[str, ...]) -> int:
    if not left or not right:
        return (not left) - (not right)
    for left_part, right_part in zip(left, right, strict=False):
        if left_part == right_part:
            continue
        left_numeric = left_part.isdigit()
        right_numeric = right_part.isdigit()
        if left_numeric and right_numeric:
            return (int(left_part) > int(right_part)) - (int(left_part) < int(right_part))
        if left_numeric != right_numeric:
            return -1 if left_numeric else 1
        return (left_part > right_part) - (left_part < right_part)
    return (len(left) > len(right)) - (len(left) < len(right))


def is_newer_version(candidate: str, current: str) -> bool:
    """Return whether ``candidate`` has higher SemVer precedence than ``current``."""
    candidate_version = _parse_semver(candidate)
    current_version = _parse_semver(current)
    candidate_core = (
        candidate_version.major,
        candidate_version.minor,
        candidate_version.patch,
    )
    current_core = (current_version.major, current_version.minor, current_version.patch)
    if candidate_core != current_core:
        return candidate_core > current_core
    return _compare_prerelease(candidate_version.prerelease, current_version.prerelease) > 0


def _without_v_prefix(version: str) -> str:
    return version[1:] if version.startswith("v") else version


@dataclass(frozen=True)
class _Published:
    release: AvailableRelease
    published_at: float | None  # epoch seconds; None when GitHub did not say
    complete: bool  # every file of REQUIRED_ASSETS is attached and uploaded


def _published_at(payload: dict[str, Any]) -> float | None:
    value = payload.get("published_at")
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.timestamp()


def _has_required_assets(payload: dict[str, Any], version: str) -> bool:
    assets = payload.get("assets")
    if not isinstance(assets, list):
        return False
    uploaded = {
        asset.get("name")
        for asset in assets
        if isinstance(asset, dict) and asset.get("state", "uploaded") == "uploaded"
    }
    return all(name.format(version=version) in uploaded for name in REQUIRED_ASSETS)


def _latest_release(current_version: str) -> _Published | None:
    if _GITHUB_REPOSITORY_RE.fullmatch(GITHUB_REPOSITORY) is None:
        raise ValueError("invalid GitHub repository")
    api_url = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/releases/latest"
    request = urllib.request.Request(
        api_url,
        headers={"User-Agent": f"DeskSentry/{current_version}"},
    )
    with urllib.request.urlopen(request, timeout=5.0) as response:
        payload: Any = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("GitHub response is not an object")
    if payload.get("draft") is True or payload.get("prerelease") is True:
        return None
    tag_name = payload.get("tag_name")
    if not isinstance(tag_name, str):
        raise ValueError("GitHub response has no release tag")
    release_version = _without_v_prefix(tag_name)
    if _parse_semver(release_version).prerelease:
        return None  # a "-rc1" tag is never a stable release, whatever its flag says
    release_url = (
        f"https://github.com/{GITHUB_REPOSITORY}/releases/tag/"
        f"{urllib.parse.quote(tag_name, safe='')}"
    )
    return _Published(
        AvailableRelease(version=release_version, url=release_url),
        _published_at(payload),
        _has_required_assets(payload, release_version),
    )


def check_for_update(
    current_version: str,
    enabled: bool,
    last_checked: float = 0,
    ignored_version: str = "",
    now: float | None = None,
    manual: bool = False,
) -> UpdateCheckResult:
    """Check for an update when policy allows it.

    Automatic checks require opt-in. A manual action grants consent for this
    request only, including development builds, and never changes the setting.
    """
    development = "+" in current_version
    if not manual and (not enabled or development):
        return UpdateCheckResult(False, 0.0, None, status="skipped")
    checked_at = time.time() if now is None else now
    if not manual and last_checked > 0 and checked_at - last_checked < _CHECK_INTERVAL_SECONDS:
        return UpdateCheckResult(False, 0.0, None, status="skipped")
    try:
        _parse_semver(current_version)
        published = _latest_release(current_version.split("+", 1)[0])
        latest = published.release if published is not None else None
        status = "latest"
        available = None
        if development:
            status = "development"
        elif (
            published is not None
            and latest is not None
            and is_newer_version(latest.version, current_version)
        ):
            if latest.version == _without_v_prefix(ignored_version):
                status = "ignored"
            elif not published.complete:
                status = "incomplete"
            elif (
                published.published_at is None
                or checked_at - published.published_at < MIN_RELEASE_AGE_SECONDS
            ):
                # Also when the date is missing or in the future: not provably old enough.
                status = "cooling"
            else:
                status, available = "available", latest
    except Exception as exc:
        _LOGGER.info("Update check failed: %s", exc)
        return UpdateCheckResult(True, checked_at, None, status="error")
    return UpdateCheckResult(True, checked_at, available, status=status, latest=latest)
