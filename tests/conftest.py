import os

import pytest

# Keep test windows off the real desktop; set before any Qt import.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Offscreen Qt has no system fonts; point it at Windows' so metrics match the real UI.
_fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
if os.path.isdir(_fonts):
    os.environ.setdefault("QT_QPA_FONTDIR", _fonts)


@pytest.fixture(autouse=True)
def isolated_camera_list(monkeypatch):
    """Window tests must not enumerate devices on the test host."""
    monkeypatch.setattr("desk_sentry.camera_shared.list_cameras", lambda timeout=3.0: [])


def release_payload(version: str = "2.1.0", **overrides: object) -> dict[str, object]:
    """What GitHub's releases/latest returns for a complete, long-published release."""

    payload: dict[str, object] = {
        "tag_name": f"v{version}",
        "draft": False,
        "prerelease": False,
        # Long before any clock a test injects (some use now=300.0).
        "published_at": "1960-01-01T00:00:00Z",
        "assets": [
            {"name": f"DeskSentry-{version}-Setup.exe", "state": "uploaded"},
            {"name": f"DeskSentry-{version}-portable.zip", "state": "uploaded"},
            {"name": "SHA256SUMS.txt", "state": "uploaded"},
        ],
    }
    payload.update(overrides)
    return payload


def release_bytes(version: str = "2.1.0", **overrides: object) -> bytes:
    import json

    return json.dumps(release_payload(version, **overrides)).encode()
