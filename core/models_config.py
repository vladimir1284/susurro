"""Which models the core uses, when the console may change them.

``core.toml`` stays the file a person edits, with its comments. What the
console saves goes to a separate overlay, ``models.json`` in the state
directory, and wins over the file for the model settings only:

    command line  >  overlay  >  core.toml  >  defaults in the code

(No command-line flag sets a model today; the order is the rule for when one
does.) The overlay holds whole slots -- ``stt``, ``llm``, ``assistant`` -- as
the console sent them. Keys of a section that are not about which model
answers (``[llm]`` memory sizes, the transcript budget) always come from the
file.

The overlay may hold an API key, so it is written ``0600`` and atomically, and
a key never leaves the core: what the console sees is ``api_key_set``.

An endpoint off this machine's networks would receive the transcript and the
profile, which is what the project promises not to do. ``locality`` classifies
each one, and saving a remote one needs explicit confirmation.
"""

from __future__ import annotations

import contextlib
import copy
import ipaddress
import json
import logging
import os
import socket
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from core.factory import ModelsError

log = logging.getLogger("susurro.models")

#: Per slot, the keys that say which model answers and how. Saved in the
#: overlay; everything else in the section is left to the file.
STT_KEYS = frozenset({"backend", "base_url", "model", "device", "compute_type"})
LLM_KEYS = frozenset(
    {"backend", "base_url", "model", "temperature", "api_key", "chunk_delay_s", "context_tokens"}
)
ASSISTANT_SLOT_KEYS = LLM_KEYS - {"context_tokens"}

#: Networks that count as this machine's: loopback, the private ranges, link
#: local, and the carrier-grade NAT range Tailscale uses. A unique-local IPv6
#: address (``fc00::/7``) is a private network too; Tailscale's IPv6 is one.
LOCAL_NETWORKS = tuple(
    ipaddress.ip_network(net)
    for net in (
        "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
        "169.254.0.0/16", "100.64.0.0/10",
        "::1/128", "fe80::/10", "fc00::/7",
    )
)


def overlay_path(setting: Any) -> Path | None:
    """``[server] models_overlay``: empty or absent is the default path,
    ``false`` keeps nothing between runs, a string is a path."""
    if setting is False:
        return None
    if setting in (None, "", True):
        base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
        return Path(base) / "susurro" / "models.json"
    return Path(str(setting)).expanduser()


Resolver = Callable[[str], list[str]]


def _resolve(host: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, None)]


def _is_local_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip in net for net in LOCAL_NETWORKS)


def locality(base_url: str | None, resolve: Resolver = _resolve) -> str:
    """``local`` or ``remote``. In doubt, remote.

    A host name is local only if every address it resolves to is. Resolution
    blocks: call this off the event loop. It is checked when saving and when
    testing; a name that later resolves elsewhere is not checked again.
    """
    if not base_url:
        return "local"  # runs inside the core, or is a fake
    host = urlsplit(base_url).hostname or ""
    if host == "localhost":
        return "local"
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        try:
            addresses = resolve(host)
        except OSError:
            return "remote"
    if not addresses:
        return "remote"
    return "local" if all(_is_local_address(a) for a in addresses) else "remote"


def endpoints(config: dict[str, Any]) -> dict[str, str | None]:
    """The URL each model slot talks to, ``None`` for one that runs in the core."""
    from core.factory import assistant_config

    out: dict[str, str | None] = {}
    stt = config.get("stt", {})
    out["stt"] = stt.get("base_url", "http://127.0.0.1:8081") if stt.get("backend") == "whispercpp" else None
    llm = config.get("llm", {})
    out["llm"] = llm.get("base_url", "http://127.0.0.1:8080") if llm.get("backend") == "openai" else None
    assistant = assistant_config(config)
    if assistant is not None:
        out["assistant"] = (
            assistant.get("base_url", "http://127.0.0.1:8080")
            if assistant.get("backend") == "openai" else None
        )
    return out


@dataclass
class ModelSettings:
    """The configuration file plus what the console saved over it."""

    #: The whole configuration file as loaded. Never written.
    toml: dict[str, Any] = field(default_factory=dict)
    #: Where the overlay lives; ``None`` when the console's changes last only
    #: until restart.
    path: Path | None = None
    #: The overlay: any of ``stt``, ``llm``, ``assistant`` (null = the hint
    #: model answers questions). Empty when nothing was saved.
    overlay: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, toml: dict[str, Any], path: Path | None) -> ModelSettings:
        overlay: dict[str, Any] = {}
        if path is not None and path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(loaded, dict):
                    raise ValueError("not a JSON object")
                overlay = {k: v for k, v in loaded.items() if k in {"stt", "llm", "assistant"}}
            except (OSError, ValueError) as exc:
                # A broken overlay must not stop the core: the file still
                # describes working models. It is left where it is.
                log.warning("ignoring the model overlay %s: %s", path, exc)
        return cls(toml=toml, path=path, overlay=overlay)

    # -- what is in effect -------------------------------------------------- #

    def effective(self, overlay: dict[str, Any] | None = None) -> dict[str, Any]:
        """The configuration with the overlay applied. A new dict each time."""
        overlay = self.overlay if overlay is None else overlay
        config = copy.deepcopy(self.toml)
        for slot, keys in (("stt", STT_KEYS), ("llm", LLM_KEYS)):
            if slot in overlay:
                kept = {k: v for k, v in config.get(slot, {}).items() if k not in keys}
                config[slot] = {**kept, **overlay[slot]}
        if "assistant" in overlay:
            if overlay["assistant"] is None:
                config.pop("assistant", None)
            else:
                config["assistant"] = dict(overlay["assistant"])
        return config

    def overlay_state(self) -> str:
        if self.path is None:
            return "off"
        return "active" if self.overlay else "none"

    def source(self, slot: str) -> str:
        if slot in self.overlay:
            return "overlay"
        return "toml" if slot in self.toml else "default"

    def context_tokens(self) -> int:
        return int(self.effective().get("llm", {}).get("context_tokens", 0) or 0)

    # -- changing it -------------------------------------------------------- #

    def staged(
        self,
        stt: dict[str, Any],
        llm: dict[str, Any],
        assistant: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """The overlay a save would write. Nothing is written.

        An ``api_key`` left out keeps the key in effect for that slot; ``""``
        removes it, and stays written as ``""`` so that a questions model does
        not inherit the hint model's key.
        """
        current = self.effective()
        from core.factory import assistant_config

        kept = {
            "llm": current.get("llm", {}).get("api_key", ""),
            "assistant": (assistant_config(current) or {}).get("api_key", ""),
        }
        overlay: dict[str, Any] = {"stt": dict(stt), "llm": dict(llm)}
        overlay["assistant"] = None if assistant is None else dict(assistant)
        for slot in ("llm", "assistant"):
            section = overlay[slot]
            if section is None or section.get("backend") != "openai":
                if section is not None:
                    section.pop("api_key", None)
                continue
            if "api_key" not in section and kept[slot]:
                section["api_key"] = kept[slot]
        return overlay

    def commit(self, overlay: dict[str, Any]) -> None:
        """Make ``overlay`` the one in effect, writing it first if persisted."""
        if self.path is not None:
            self._write(overlay)
        self.overlay = overlay

    def reset(self) -> None:
        """Back to what core.toml says."""
        if self.path is not None:
            try:
                self.path.unlink(missing_ok=True)
            except OSError as exc:
                raise ModelsError(f"could not remove {self.path}: {exc}") from exc
        self.overlay = {}

    def _write(self, overlay: dict[str, Any]) -> None:
        """Atomic and owner-only: the file may hold an API key."""
        assert self.path is not None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".models-", suffix=".json")
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as out:
                    json.dump(overlay, out, indent=2, ensure_ascii=False)
                    out.write("\n")
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(tmp, self.path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise
        except OSError as exc:
            raise ModelsError(f"could not write {self.path}: {exc}") from exc

    # -- what the console sees ---------------------------------------------- #

    def public(self, localities: dict[str, str]) -> dict[str, Any]:
        """The slots as the ``models`` event carries them, keys redacted."""
        from core.factory import assistant_config

        config = self.effective()

        def describe(slot: str, section: dict[str, Any], keys: frozenset[str]) -> dict[str, Any]:
            out = {k: v for k, v in section.items() if k in keys and k != "api_key"}
            out.setdefault("backend", "fake")
            if slot != "stt":
                out["api_key_set"] = bool(section.get("api_key"))
            out["locality"] = localities.get(slot, "local")
            out["source"] = self.source(slot)
            return out

        assistant = assistant_config(config)
        return {
            "stt": describe("stt", config.get("stt", {}), STT_KEYS),
            "llm": describe("llm", config.get("llm", {}), LLM_KEYS),
            "assistant": (
                None if assistant is None
                else describe("assistant", assistant, ASSISTANT_SLOT_KEYS)
            ),
        }
