"""A release is only announced once it is complete, stable-tagged and three days old."""

import io
import json
import re
from pathlib import Path

import pytest

import desk_sentry.update_check as updates
from conftest import release_payload
from desk_sentry.config import Settings
from desk_sentry.ui.main_window import MainWindow

DAY = 24 * 60 * 60
PUBLISHED = 1_600_000_000.0  # 2020-09-13T12:26:40Z
STAMP = "2020-09-13T12:26:40Z"
ROOT = Path(__file__).parents[1]


def _check(monkeypatch: pytest.MonkeyPatch, payload: dict[str, object], *, age: float, **kwargs):
    monkeypatch.setattr(
        updates.urllib.request,
        "urlopen",
        lambda *_a, **_k: io.BytesIO(json.dumps(payload).encode()),
    )
    return updates.check_for_update("2.0.0", True, now=PUBLISHED + age, **kwargs)


def test_a_fresh_release_waits_three_days_before_anyone_is_told(monkeypatch) -> None:
    payload = release_payload("2.1.0", published_at=STAMP)
    early = _check(monkeypatch, payload, age=3 * DAY - 60)
    assert early.status == "cooling" and early.available is None
    assert early.latest is not None and early.latest.version == "2.1.0"
    # A manual check does not jump the queue either.
    assert _check(monkeypatch, payload, age=3600, manual=True).status == "cooling"
    later = _check(monkeypatch, payload, age=3 * DAY + 60)
    assert later.status == "available"
    assert later.available is not None and later.available.version == "2.1.0"


@pytest.mark.parametrize("stamp", [None, "", "yesterday", 12345, "2999-01-01T00:00:00Z"])
def test_a_release_whose_age_cannot_be_proven_is_not_offered(monkeypatch, stamp) -> None:
    payload = release_payload("2.1.0", published_at=stamp)
    result = _check(monkeypatch, payload, age=30 * DAY)
    assert result.status == "cooling" and result.available is None


@pytest.mark.parametrize(
    "assets",
    [
        None,
        [],
        [{"name": "DeskSentry-2.1.0-Setup.exe", "state": "uploaded"}],
        # The checksum file is missing.
        [
            {"name": "DeskSentry-2.1.0-Setup.exe", "state": "uploaded"},
            {"name": "DeskSentry-2.1.0-portable.zip", "state": "uploaded"},
        ],
        # Files of another version.
        [
            {"name": "DeskSentry-9.9.9-Setup.exe", "state": "uploaded"},
            {"name": "DeskSentry-9.9.9-portable.zip", "state": "uploaded"},
            {"name": "SHA256SUMS.txt", "state": "uploaded"},
        ],
        # An upload that never finished.
        [
            {"name": "DeskSentry-2.1.0-Setup.exe", "state": "starter"},
            {"name": "DeskSentry-2.1.0-portable.zip", "state": "uploaded"},
            {"name": "SHA256SUMS.txt", "state": "uploaded"},
        ],
    ],
)
def test_a_release_without_the_full_set_of_files_is_not_offered(monkeypatch, assets) -> None:
    payload = release_payload("2.1.0", published_at=STAMP, assets=assets)
    result = _check(monkeypatch, payload, age=30 * DAY)
    assert result.status == "incomplete" and result.available is None


@pytest.mark.parametrize("tag", ["v2.1.0-rc1", "v2.1.0-beta.2"])
def test_a_prerelease_tag_is_never_offered_even_if_marked_stable(monkeypatch, tag) -> None:
    payload = release_payload("2.1.0", published_at=STAMP, tag_name=tag)
    result = _check(monkeypatch, payload, age=30 * DAY)
    assert result.status == "latest" and result.available is None and result.latest is None


def test_withdrawing_a_release_makes_the_notice_go_away(monkeypatch) -> None:
    # Deleting the bad release (or marking it prerelease) makes GitHub's
    # "latest" answer with the previous one, which is not newer.
    bad = release_payload("2.1.0", published_at=STAMP)
    assert _check(monkeypatch, bad, age=30 * DAY).status == "available"
    previous = release_payload("2.0.0", published_at=STAMP)
    after = _check(monkeypatch, previous, age=30 * DAY)
    assert after.status == "latest" and after.available is None


def test_nothing_is_ever_downloaded_or_run() -> None:
    source = (ROOT / "src" / "desk_sentry" / "update_check.py").read_text(encoding="utf-8")
    for forbidden in ("browser_download_url", "subprocess", "os.startfile", "urlretrieve"):
        assert forbidden not in source
    # One fixed endpoint of the one configured repository.
    assert source.count("urllib.request.urlopen(") == 1
    assert "api.github.com/repos/{GITHUB_REPOSITORY}/releases/latest" in source


def test_waiting_and_incomplete_releases_are_explained_not_offered(qtbot) -> None:
    for status, expected in (
        ("cooling", "新版 2.1.0 剛發佈，滿 3 天確認穩定後再提醒"),
        ("incomplete", "新版 2.1.0 的檔案不完整，暫不提供"),
    ):
        window = MainWindow(
            Settings(update_last_status=status, update_latest_version="2.1.0"),
            lambda _settings: None,
            display_version="2.0.0",
        )
        qtbot.addWidget(window)
        assert window.update_status_label.text() == expected
        assert window.check_updates_button.text() == "立即檢查"  # never 前往下載
        assert window.skip_update_button.isHidden()


def test_settings_keep_the_new_statuses() -> None:
    assert Settings(update_last_status="cooling").normalized().update_last_status == "cooling"
    assert Settings(update_last_status="bogus").normalized().update_last_status == "never"


def test_workflows_pin_actions_and_release_only_from_main() -> None:
    for name in ("ci.yml", "release.yml"):
        text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        uses = re.findall(r"uses:\s*(\S+)", text)
        assert uses, name
        for action in uses:
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", action), (name, action)
        assert "pull_request_target" not in text
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "merge-base --is-ancestor" in release and "origin/main" in release
    assert "--draft" in release  # a person publishes it; the workflow never does
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "contents: read" in ci and "contents: write" not in ci


def test_sensitive_paths_have_an_owner() -> None:
    owners = (ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
    for path in (
        "/.github/",
        "/packaging/",
        "/src/desk_sentry/update_check.py",
        "/src/desk_sentry/project.py",
        "/tools/fetch_model.py",
        "/pyproject.toml",
    ):
        assert path in owners, path
