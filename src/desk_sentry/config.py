"""User settings persisted as a small JSON file (no images, no biometrics)."""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field, fields
from datetime import time
from pathlib import Path
from typing import Any

from desk_sentry.hotkey import normalize as hotkey_normalize
from desk_sentry.hotkey import parse as parse_hotkey

SENSITIVITY = {
    # name: (min detector score, ignore people shorter than this,
    #        people at least this tall alert on any movement; smaller ones only
    #        when they come towards the camera). Heights are fractions of the
    #        frame; ~0.3 is roughly 5 m from a typical laptop webcam.
    "low": (0.50, 0.14, 0.40),
    "medium": (0.40, 0.09, 0.30),
    "high": (0.32, 0.05, 0.20),
}
ACTIONS = ("none", "minimize", "minimize_app", "lock", "curtain")
AWAY_ACTIONS = ("none", "lock", "minimize_app")
HIDE_HOTKEY_STYLES = ("minimize", "curtain")
DISCREET_CUES = ("dot", "line", "none")
DEFAULT_SCHEDULE_START = "08:30"
DEFAULT_SCHEDULE_END = "18:30"
DEFAULT_SCHEDULE_DAYS = (0, 1, 2, 3, 4)
CORNERS = ("top-right", "top-left", "bottom-right", "bottom-left")
_SCREEN_REFERENCE_KEYS = frozenset(
    {"serial", "model", "manufacturer", "name", "geometry", "number"}
)
MAX_TARGET_APPS = 8
MAX_EXE_LENGTH = 260
DEFAULT_HIDE_HOTKEY = "Ctrl+Alt+H"
CURRENT_SCHEMA_VERSION = 1


def normalize_schedule_time(value: object, default: str) -> str:
    if isinstance(value, str) and len(value) == 5 and value[2] == ":":
        try:
            return time.fromisoformat(value).strftime("%H:%M")
        except ValueError:
            pass
    return default


def normalize_schedule_days(value: object) -> tuple[int, ...]:
    if not isinstance(value, (tuple, list)):
        return DEFAULT_SCHEDULE_DAYS
    return tuple(sorted({d for d in value if type(d) is int and 0 <= d <= 6}))


def normalize_target_apps(value: object) -> tuple[str, ...]:
    if not isinstance(value, (tuple, list)):
        return ()
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        exe = item.strip().lower()[:MAX_EXE_LENGTH]
        if exe and exe not in result:
            result.append(exe)
        if len(result) == MAX_TARGET_APPS:
            break
    return tuple(result)


@dataclass(slots=True)
class Settings:
    schema_version: int = CURRENT_SCHEMA_VERSION
    camera_index: int = 0
    camera_id: str = ""
    camera_name: str = ""
    camera_mode: str = "auto"
    auto_yield_camera: bool = True
    armed: bool = True
    sensitivity: str = "medium"
    exclude_self: bool = True
    # Normalized (x1, y1, x2, y2) of the user's own seat; None = auto-calibrate.
    self_zone: tuple[float, float, float, float] | None = None
    # Mute a person who has stayed still this long (0 = never mute).
    stationary_mute_seconds: float = 10.0
    # Also alert for distant people walking past (not towards you).
    alert_far_passersby: bool = False
    # Alert level ("high" / "medium") for people nobody has labelled.
    unknown_level: str = "high"
    show_mirror: bool = False
    mirror_onboarded: bool = False
    # The first-run guided tour has been finished or skipped.
    tour_done: bool = False
    edge_flash: bool = True
    sound: bool = True
    discreet: bool = False
    discreet_cue: str = "dot"
    discreet_corner: str = "top-right"
    # 偽裝: on top of discreet mode, present the app as a small system monitor
    # (neutral name and icon, a floating 系統狀態 bubble whose dot is the cue).
    disguise: bool = False
    bubble_position: tuple[int, int] | None = None  # x, y of the bubble
    # 桌面佈景: also on top of discreet mode. A small street scene whose figures
    # stand where the people behind the user are. Positions only, never a picture.
    scenery: bool = False
    scenery_position: tuple[int, int] | None = None
    discreet_screen_mode: str = "all"
    discreet_screens: tuple[dict[str, str], ...] = ()
    action: str = "none"
    cover_app: str = ""
    mark_false_hotkey: str = ""
    mark_real_hotkey: str = ""
    # Executable names shared by alert minimization and the hide-window hotkey.
    target_apps: tuple[str, ...] = ()
    restore_after_alert: bool = False
    away_action: str = "none"
    away_minutes: int = 5
    # 離座看守: photograph people who come to the desk while the user is away.
    # Every privacy-relevant part is a separate opt-in and starts off.
    away_guard: bool = False
    # Keep the photos on disk (DPAPI-encrypted) instead of in memory until exit.
    away_guard_save: bool = False
    away_guard_keep_days: int = 7
    # Keep watching while Windows is locked (overrides pause_when_locked).
    away_guard_when_locked: bool = False
    # Visit photos taken after this (wall-clock seconds) count as new.
    away_guard_seen_at: float = 0.0
    mirror_corner: str = "top-right"
    mirror_screen: dict[str, str] | None = None
    mirror_width: int = 360
    # Numbers-only diagnostics log (boxes, scores, verdicts); never images.
    diagnostics: bool = False
    # Global hotkey that shows / hides the mini mirror.
    mirror_hotkey: str = "Ctrl+Alt+M"
    hide_hotkey: str = DEFAULT_HIDE_HOTKEY
    hide_hotkey_style: str = "minimize"
    pause_when_locked: bool = True
    schedule_enabled: bool = False
    schedule_start: str = DEFAULT_SCHEDULE_START
    schedule_end: str = DEFAULT_SCHEDULE_END
    schedule_days: tuple[int, ...] = DEFAULT_SCHEDULE_DAYS
    # Mini mirror mode: only a small always-on-top camera window is shown.
    compact_mode: bool = False
    compact_geometry: tuple[int, int, int, int] | None = None  # x, y, w, h
    # Where the user last left the main window, so it reopens on that screen.
    window_geometry: tuple[int, int, int, int] | None = None  # x, y, w, h
    update_check_enabled: bool = False
    update_last_checked: float = 0.0
    update_ignored_version: str = ""
    update_last_status: str = "never"
    update_latest_version: str = ""
    update_release_url: str = ""
    _extra_settings: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def normalized(self) -> Settings:
        s = Settings(**{f.name: getattr(self, f.name) for f in fields(self)})
        if type(s.schema_version) is not int or s.schema_version < 1:
            s.schema_version = CURRENT_SCHEMA_VERSION
        s.camera_index = min(max(int(s.camera_index), 0), 9)
        s.camera_id = s.camera_id if isinstance(s.camera_id, str) else ""
        s.camera_name = s.camera_name if isinstance(s.camera_name, str) else ""
        if s.camera_mode not in ("auto", "exclusive"):
            s.camera_mode = "auto"
        s.auto_yield_camera = s.auto_yield_camera if isinstance(s.auto_yield_camera, bool) else True
        if s.sensitivity not in SENSITIVITY:
            s.sensitivity = "medium"
        s.show_mirror = s.show_mirror if isinstance(s.show_mirror, bool) else False
        s.mirror_onboarded = s.mirror_onboarded if isinstance(s.mirror_onboarded, bool) else False
        s.tour_done = s.tour_done if isinstance(s.tour_done, bool) else False
        if s.action not in ACTIONS:
            s.action = "none"
        s.discreet = s.discreet if isinstance(s.discreet, bool) else False
        if s.discreet_cue not in DISCREET_CUES:
            s.discreet_cue = "dot"
        if s.discreet_corner not in CORNERS:
            s.discreet_corner = "top-right"
        # The disguise is a layer on discreet mode and cannot outlive it.
        s.disguise = s.disguise is True and s.discreet
        s.scenery = s.scenery is True and s.discreet
        for name in ("bubble_position", "scenery_position"):
            saved = getattr(s, name)
            if saved is not None:
                try:
                    saved_x, saved_y = (int(v) for v in saved)
                    setattr(s, name, (saved_x, saved_y))
                except (ValueError, TypeError):
                    setattr(s, name, None)
        if s.discreet_screen_mode not in ("all", "primary", "selected"):
            s.discreet_screen_mode = "all"
        references: list[dict[str, str]] = []
        if isinstance(s.discreet_screens, (tuple, list)):
            for reference in s.discreet_screens:
                if isinstance(reference, dict):
                    clean = {
                        k: v
                        for k, v in reference.items()
                        if k in _SCREEN_REFERENCE_KEYS and isinstance(v, str)
                    }
                    if clean and clean not in references:
                        references.append(clean)
        s.discreet_screens = tuple(references)
        if s.away_action not in AWAY_ACTIONS:
            s.away_action = "none"
        try:
            s.away_minutes = min(60, max(1, int(s.away_minutes)))
        except (ValueError, TypeError):
            s.away_minutes = 5
        if s.hide_hotkey_style not in HIDE_HOTKEY_STYLES:
            s.hide_hotkey_style = "minimize"
        s.pause_when_locked = bool(s.pause_when_locked)
        s.away_guard = s.away_guard if isinstance(s.away_guard, bool) else False
        s.away_guard_save = s.away_guard_save if isinstance(s.away_guard_save, bool) else False
        s.away_guard_when_locked = (
            s.away_guard_when_locked if isinstance(s.away_guard_when_locked, bool) else False
        )
        if type(s.away_guard_keep_days) is not int or s.away_guard_keep_days not in (1, 3, 7, 30):
            s.away_guard_keep_days = 7
        try:
            seen_at = float(s.away_guard_seen_at)
            s.away_guard_seen_at = seen_at if math.isfinite(seen_at) and seen_at > 0 else 0.0
        except (TypeError, ValueError):
            s.away_guard_seen_at = 0.0
        s.schedule_enabled = bool(s.schedule_enabled)
        s.schedule_start = normalize_schedule_time(s.schedule_start, DEFAULT_SCHEDULE_START)
        s.schedule_end = normalize_schedule_time(s.schedule_end, DEFAULT_SCHEDULE_END)
        s.schedule_days = normalize_schedule_days(s.schedule_days)
        if s.mirror_corner not in CORNERS:
            s.mirror_corner = "top-right"
        if (
            not isinstance(s.mirror_screen, dict)
            or not _SCREEN_REFERENCE_KEYS.issubset(s.mirror_screen)
            or not all(isinstance(value, str) for value in s.mirror_screen.values())
        ):
            s.mirror_screen = None
        s.mirror_width = min(max(int(s.mirror_width), 240), 960)
        s.target_apps = normalize_target_apps(s.target_apps)
        cover = normalize_target_apps((s.cover_app,))
        s.cover_app = cover[0] if cover else ""
        if s.unknown_level not in ("high", "medium"):
            s.unknown_level = "high"
        s.mirror_hotkey = hotkey_normalize(str(s.mirror_hotkey or ""))
        hide_text = str(s.hide_hotkey or "").strip()
        hide_chord = parse_hotkey(hide_text)
        s.hide_hotkey = hide_chord.text if hide_chord else DEFAULT_HIDE_HOTKEY if hide_text else ""
        if s.hide_hotkey == s.mirror_hotkey:
            s.hide_hotkey = ""  # Reject a duplicate without changing the existing mirror shortcut.
        used_hotkeys = {s.mirror_hotkey, s.hide_hotkey}
        for field_name in ("mark_false_hotkey", "mark_real_hotkey"):
            parsed = parse_hotkey(str(getattr(s, field_name) or ""))
            chord = parsed.text if parsed is not None else ""
            if chord in used_hotkeys:
                chord = ""
            setattr(s, field_name, chord)
            if chord:
                used_hotkeys.add(chord)
        s.stationary_mute_seconds = min(max(float(s.stationary_mute_seconds), 0.0), 600.0)
        if s.compact_geometry is not None:
            try:
                x, y, w, h = (int(v) for v in s.compact_geometry)
                s.compact_geometry = (x, y, w, h) if w >= 120 and h >= 80 else None
            except (TypeError, ValueError):
                s.compact_geometry = None
        if s.window_geometry is not None:
            try:
                wx, wy, ww, wh = (int(v) for v in s.window_geometry)
                s.window_geometry = (wx, wy, ww, wh) if ww >= 320 and wh >= 240 else None
            except (TypeError, ValueError):
                s.window_geometry = None
        if s.self_zone is not None:
            try:
                x1, y1, x2, y2 = (min(max(float(v), 0.0), 1.0) for v in s.self_zone)
                s.self_zone = (x1, y1, x2, y2) if x2 > x1 and y2 > y1 else None
            except (TypeError, ValueError):
                s.self_zone = None
        s.update_check_enabled = (
            s.update_check_enabled if isinstance(s.update_check_enabled, bool) else False
        )
        if (
            isinstance(s.update_last_checked, bool)
            or not isinstance(s.update_last_checked, (int, float))
            or not math.isfinite(s.update_last_checked)
            or s.update_last_checked < 0
        ):
            s.update_last_checked = 0.0
        else:
            s.update_last_checked = float(s.update_last_checked)
        if not isinstance(s.update_ignored_version, str):
            s.update_ignored_version = ""
        if s.update_last_status not in (
            "never",
            "latest",
            "available",
            "ignored",
            "cooling",
            "incomplete",
            "error",
            "development",
        ):
            s.update_last_status = "never"
        for name in ("update_latest_version", "update_release_url"):
            if not isinstance(getattr(s, name), str):
                setattr(s, name, "")
        return s


def default_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(base) / "DeskSentry" / "settings-v2.json"


def diagnostics_dir(settings_path: Path) -> Path:
    return settings_path.parent / "diagnostics"


def load(path: Path) -> Settings:
    try:
        raw: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Settings()
    if not isinstance(raw, dict):
        return Settings()
    known = {f.name for f in fields(Settings) if not f.name.startswith("_")}
    values = {k: v for k, v in raw.items() if k in known}
    if "show_mirror" in raw and "mirror_onboarded" not in raw:
        values["mirror_onboarded"] = True
    values["_extra_settings"] = {
        k: v for k, v in raw.items() if k not in known and k != "target_app"
    }
    targets = normalize_target_apps(values.get("target_apps", ()))
    if not targets and isinstance(raw.get("target_app"), str):
        targets = normalize_target_apps((raw["target_app"],))
    values["target_apps"] = targets
    for key in (
        "self_zone",
        "compact_geometry",
        "schedule_days",
        "bubble_position",
        "scenery_position",
        "window_geometry",
    ):
        if isinstance(values.get(key), list):
            values[key] = tuple(values[key])
    schema_version = raw.get("schema_version", CURRENT_SCHEMA_VERSION)
    if type(schema_version) is not int or schema_version < 1:
        schema_version = CURRENT_SCHEMA_VERSION
    values["schema_version"] = schema_version
    try:
        return Settings(**values).normalized()
    except (TypeError, ValueError):
        return Settings(
            schema_version=schema_version,
            _extra_settings=values["_extra_settings"],
        )


def save(settings: Settings, path: Path) -> None:
    # A newer app owns future schemas; a downgrade must leave its bytes untouched.
    if settings.schema_version > CURRENT_SCHEMA_VERSION:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    payload = dict(settings._extra_settings)
    payload.update(
        {f.name: getattr(settings, f.name) for f in fields(settings) if not f.name.startswith("_")}
    )
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
