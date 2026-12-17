"""macOS capture, through the ``susurro-mac-audio`` helper.

macOS offers no command-line equivalent of ``parec``, and nothing like a
PulseAudio monitor: what an application plays can only be heard through a Core
Audio *process tap* (macOS 14.2+). ``tools/macos/susurro-mac-audio.swift`` does
that and writes the same 16 kHz mono s16le stream to stdout, so this backend is
:class:`~capture.backends.pipe.PipeSource` with another command.

Source names, shared with :mod:`core.devices_mac`:

``mic:<uid>``
    An input device by its Core Audio UID; ``mic:default`` is the default
    input.
``tap:system``
    Everything the machine plays.
``tap:app:<name>``
    A known call application (see :data:`CALL_APP_BUNDLES`), all its
    processes mixed: Chrome plays from a helper process, not the browser's.
``tap:bundle:<bundle id>``
    Any other process that plays, by bundle id prefix.

The helper exits with 75 when the device under it changes (the default output
switched, the input went away); that ends the source with an error and the
lane reopens it, as it does a ``parec`` that died.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from capture.backends.base import SourceError
from capture.backends.pipe import PipeSource

#: Where ``tools/macos/build.sh`` leaves the helper in a checkout.
BUILT_HELPER = Path(__file__).resolve().parents[2] / "tools" / "macos" / "susurro-mac-audio"

#: Call applications by bundle id prefix, named as in ``core.devices.CALL_APPS``
#: so the far lane can follow them. Safari plays from WebKit's own processes.
CALL_APP_BUNDLES: dict[str, tuple[str, ...]] = {
    "chrome": ("com.google.Chrome",),
    "firefox": ("org.mozilla.firefox",),
    "msedge": ("com.microsoft.edgemac",),
    "brave": ("com.brave.Browser",),
    "opera": ("com.operasoftware.Opera",),
    "vivaldi": ("com.vivaldi.Vivaldi",),
    "arc": ("company.thebrowser.Browser",),
    "safari": ("com.apple.Safari", "com.apple.WebKit"),
    "zoom": ("us.zoom.xos",),
    "teams": ("com.microsoft.teams",),
    "slack": ("com.tinyspeck.slackmacgap",),
    "discord": ("com.hnc.Discord",),
}

MISSING = (
    "susurro-mac-audio not found. Build it with tools/macos/build.sh "
    "(needs Xcode or the Command Line Tools), or point SUSURRO_MAC_AUDIO at it."
)


def helper_path() -> str | None:
    """``$SUSURRO_MAC_AUDIO``, the checkout's build, or one on PATH."""
    explicit = os.environ.get("SUSURRO_MAC_AUDIO")
    if explicit:
        return explicit if os.access(explicit, os.X_OK) else None
    if os.access(BUILT_HELPER, os.X_OK):
        return str(BUILT_HELPER)
    return shutil.which("susurro-mac-audio")


def available() -> bool:
    return sys.platform == "darwin" and helper_path() is not None


def command_for(name: str) -> list[str]:
    """The helper's arguments for a source name. Raises on a name it cannot be."""
    kind, _, rest = name.partition(":")
    if kind == "mic" and rest:
        return ["mic", rest]
    if kind == "tap":
        if rest == "system":
            return ["tap", "--system"]
        sub, _, value = rest.partition(":")
        if sub == "app" and value in CALL_APP_BUNDLES:
            args = ["tap"]
            for bundle in CALL_APP_BUNDLES[value]:
                args += ["--bundle", bundle]
            return args
        if sub == "bundle" and value:
            return ["tap", "--bundle", value]
        if sub == "pid" and value.isdigit():
            return ["tap", "--pid", value]
    raise SourceError(
        f"not a macOS source name: {name!r} (mic:<uid>, tap:system, "
        "tap:app:<name>, tap:bundle:<id> or tap:pid:<pid>)"
    )


class CoreAudioSource(PipeSource):
    program = "susurro-mac-audio"

    def __init__(self, source: str, *, label: str = ""):
        self._args = command_for(source)
        helper = helper_path()
        if helper is None:
            raise SourceError(MISSING)
        super().__init__(label=label or source)
        self.source = source
        self._helper = helper

    @property
    def description(self) -> str:
        return f"coreaudio:{self.label}"

    def command(self) -> list[str]:
        return [self._helper, *self._args]


def read_list() -> dict[str, Any]:
    """The helper's ``list``: inputs, the default output, audio processes."""
    helper = helper_path()
    if helper is None:
        raise SourceError(MISSING)
    result = subprocess.run(
        [helper, "list"], capture_output=True, text=True, timeout=5, check=False
    )
    if result.returncode != 0:
        raise SourceError(f"susurro-mac-audio list failed: {result.stderr.strip()}")
    return json.loads(result.stdout or "{}")


def app_of(bundle: str) -> str | None:
    """The call application a bundle id belongs to, if any."""
    for app, prefixes in CALL_APP_BUNDLES.items():
        if any(bundle.startswith(prefix) for prefix in prefixes):
            return app
    return None


def group_taps(processes: list[dict[str, Any]]) -> dict[str, bool]:
    """Tap source name -> whether any of its processes plays now.

    A known call application is offered whenever it has an audio process, so
    it can be picked before the call starts; any other process only while it
    plays. Processes without a bundle id (``afplay``) and this project's own
    helper are left out.
    """
    taps: dict[str, bool] = {}
    for process in processes:
        bundle = process.get("bundle") or ""
        if not bundle or bundle.startswith("dev.susurro."):
            continue
        playing = bool(process.get("playing"))
        app = app_of(bundle)
        if app is not None:
            name = f"tap:app:{app}"
        elif playing:
            name = f"tap:bundle:{bundle}"
        else:
            continue
        taps[name] = taps.get(name, False) or playing
    return taps


def list_devices() -> str:
    """Print what can be captured, so ``--mic`` and ``--far`` can be filled in."""
    data = read_list()
    lines = ["Inputs (pass one as --mic):"]
    for device in data.get("inputs") or ():
        mark = "  (default)" if device.get("default") else ""
        lines.append(f"  mic:{device.get('uid')}   {device.get('name')}{mark}")
    lines.append("  mic:default")
    lines.append("Application audio (pass one as --far):")
    lines.append("  tap:system   (everything this Mac plays)")
    for name, playing in group_taps(data.get("processes") or []).items():
        lines.append(f"  {name}{'   (playing)' if playing else ''}")
    return "\n".join(lines)
