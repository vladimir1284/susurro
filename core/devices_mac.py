"""The device inventory on macOS, in the shape :mod:`core.devices` already uses.

:class:`~core.devices.DeviceManager` does not know PulseAudio: it takes an
``inventory_reader`` and an ``open_source``. On macOS both go through the
``susurro-mac-audio`` helper (see :mod:`capture.backends.coreaudio`).

macOS has no sink monitors, so the far lane's sources are process taps, mapped
onto the same model:

* every tap is a ``monitor`` source whose "sink" is itself, so the console
  lists the apps playing on it as it lists those on a Linux sink;
* ``tap:system`` stands for the default sink: the fallback when no call
  application can be told apart;
* a call application that plays (``tap:app:chrome``) is what ``auto``
  follows, through the same :func:`~core.devices.recommend_far`.

``tap:system`` reports no apps of its own. Listing the call application there
too would put it on two "sinks", and :meth:`~core.devices.Inventory.call_sink`
rightly refuses to choose between two.
"""

from __future__ import annotations

from typing import Any

from capture.backends.coreaudio import (
    CoreAudioSource,
    app_of,
    available,
    group_taps,
    read_list,
)
from core.devices import FrameSource, Inventory, Source

SYSTEM = "tap:system"
SYSTEM_SINK = "system"

LABELS: dict[str, str] = {
    "chrome": "Google Chrome",
    "firefox": "Firefox",
    "msedge": "Microsoft Edge",
    "brave": "Brave",
    "opera": "Opera",
    "vivaldi": "Vivaldi",
    "arc": "Arc",
    "safari": "Safari",
    "zoom": "Zoom",
    "teams": "Microsoft Teams",
    "slack": "Slack",
    "discord": "Discord",
}


def parse_mac_inventory(data: dict[str, Any]) -> Inventory:
    """Build an inventory from ``susurro-mac-audio list``."""
    sources: list[Source] = []
    default_source: str | None = None
    for device in data.get("inputs") or ():
        uid = device.get("uid") or ""
        if not uid:
            continue
        name = f"mic:{uid}"
        sources.append(Source(name=name, label=device.get("name") or uid, kind="input"))
        if device.get("default"):
            default_source = name

    sources.append(
        Source(name=SYSTEM, label="All system audio", kind="monitor", sink=SYSTEM_SINK)
    )
    playing: dict[str, tuple[str, ...]] = {}
    for name, is_playing in group_taps(list(data.get("processes") or [])).items():
        app = name.removeprefix("tap:app:") if name.startswith("tap:app:") else None
        bundle = name.removeprefix("tap:bundle:")
        label = LABELS.get(app, app) if app else bundle
        sources.append(Source(name=name, label=label, kind="monitor", sink=name))
        if is_playing:
            playing[name] = (app or app_of(bundle) or bundle,)

    return Inventory(
        sources=tuple(sources),
        default_source=default_source,
        default_sink=SYSTEM_SINK,
        playing=playing,
    )


def read_mac_inventory() -> Inventory:
    """Ask the helper. Blocking: call it on a worker thread."""
    return parse_mac_inventory(read_list())


def mac_source(name: str) -> FrameSource:
    return CoreAudioSource(name, label=name)


def mac_available() -> bool:
    return available()
