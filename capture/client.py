"""The capture client's network half.

One WebSocket connection per lane, because the protocol establishes a lane in
the hello and never mixes two in one stream. Two connections is also what makes
a split setup possible later — one machine capturing the microphone, another
capturing the meeting audio — without changing anything here.

Frames are stamped with this client's monotonic clock at the moment they leave
the source. Wall-clock time is not used: it can step backwards, and the core
only needs ordering and jitter within a lane.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Iterator

import websockets

from capture.backends.base import AudioSource, SourceError
from capture.codec import OpusEncoder
from core import protocol as p

log = logging.getLogger("susurro.capture")

CLIENT_NAME = "susurro-capture/0.1.0"

#: One second of audio. If the link cannot keep up with that, the backlog is
#: not going to be caught up with -- audio arrives in real time and so does
#: more of it.
QUEUE_FRAMES = 50

#: How long to wait before reconnecting, and the ceiling it grows to. A core
#: restart or a Wi-Fi blip should not end a session: a capture client that dies
#: quietly mid-call is worse than one that keeps trying, because nobody looks
#: at the terminal during a meeting.
RECONNECT_DELAY_S = 1.0
RECONNECT_MAX_S = 15.0

#: Frames a reopened device must deliver before its retry delay resets: 1 s.
#: One that opens, says a little and ends again keeps backing off.
HEALTHY_FRAMES = 50


class CaptureError(Exception):
    pass


class LaneBusy(CaptureError):
    """The core still holds a connection for this lane.

    Fatal on a first connection -- it means a second client is running, which
    is a mistake to report. Not fatal on a reconnection: a link that died
    without a close frame looks alive to the core until its keepalive gives up,
    so the client's own retry arrives while its dead socket still holds the lane.
    """


async def stream_lane(
    core_url: str,
    token: str,
    session_id: str,
    lane: p.Lane,
    source: AudioSource,
    *,
    client_name: str = CLIENT_NAME,
    on_open: Callable[[], None] | None = None,
) -> int:
    """Open one lane and pump it until the source ends. Returns frames sent."""
    url = f"{core_url.rstrip('/')}/capture?token={token}"
    encoder = OpusEncoder()
    sent = 0
    dropped = 0

    async with websockets.connect(url) as connection:
        await connection.send(
            p.Hello(session_id=session_id, lane=lane, client=client_name).to_json()
        )
        reply = await connection.recv()
        acknowledged = _parse_ready(reply)
        if not acknowledged:
            if _is_lane_busy(reply):
                raise LaneBusy(f"core refused lane {lane!r}: {reply}")
            raise CaptureError(f"core refused lane {lane!r}: {reply}")
        log.info("lane %s open: %s", lane, source.description)
        if on_open is not None:
            on_open()

        # The source is a blocking iterator by design -- device backends read
        # from a pipe or a device. Pulling it on a worker thread keeps the event
        # loop free to flush the socket.
        queue: asyncio.Queue[bytes | BaseException | None] = asyncio.Queue(
            maxsize=QUEUE_FRAMES
        )
        loop = asyncio.get_running_loop()

        def offer(frame: bytes | BaseException | None) -> None:
            """Hand a frame to the loop, dropping the oldest if the link lags.

            Blocking here would be worse than dropping. The device keeps
            producing regardless, so a stalled pump means its buffer overruns
            and audio is lost anyway -- silently, and in a burst. Dropping the
            oldest frame loses the same amount, sooner, and keeps the stream
            closest to live.
            """
            nonlocal dropped
            if queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
                    dropped += 1
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(frame)

        def pump(frames: Iterator[bytes]) -> None:
            # The end, or what ended it, always reaches the loop: an exception
            # left in this thread kept the lane waiting on the queue for ever.
            try:
                for frame in frames:
                    loop.call_soon_threadsafe(offer, frame)
            except BaseException as exc:  # noqa: BLE001 - handed to the loop
                loop.call_soon_threadsafe(offer, exc)
            else:
                loop.call_soon_threadsafe(offer, None)

        reader = asyncio.create_task(asyncio.to_thread(pump, source.frames()))
        try:
            while True:
                pcm = await queue.get()
                if pcm is None:
                    break
                if isinstance(pcm, BaseException):
                    raise pcm
                packet = encoder.encode(pcm)
                frame = p.AudioFrame(
                    timestamp_us=time.monotonic_ns() // 1000, payload=packet
                )
                await connection.send(frame.encode())
                sent += 1
        finally:
            source.close()
            reader.cancel()
            if dropped:
                log.warning(
                    "lane %s dropped %d frames (%.1fs) keeping up with the link",
                    lane, dropped, dropped * 0.02,
                )
    return sent


async def stream_lane_forever(
    core_url: str,
    token: str,
    session_id: str,
    lane: p.Lane,
    source_factory,
    *,
    client_name: str = CLIENT_NAME,
    max_attempts: int | None = None,
) -> int:
    """Keep a lane open across disconnections, and across a device going away.

    A core restart or a dropped Wi-Fi link should not end a session. Nobody
    watches the capture terminal during a meeting, so a client that exits
    quietly looks exactly like one that is working.

    Reconnection is for transport failures only. A refused lane or a bad token
    is a configuration mistake, and retrying it forever would bury the message
    that says so. The one refusal that is retried is a busy lane *after* this
    client has held it: that is its own dead connection, not someone else's.

    A live device (a source with ``live`` set) that ends or fails is reopened
    too, with a warning each time: on 2026-11-23 a Bluetooth headset dropped,
    parec ended, and the far lane stayed dead for eight minutes with nothing
    said anywhere. A file that ends is the end of the lane.
    """
    total = 0
    delay = RECONNECT_DELAY_S
    device_delay = RECONNECT_DELAY_S
    attempts = 0
    opened = False

    def was_opened() -> None:
        nonlocal opened, delay
        opened = True
        delay = RECONNECT_DELAY_S  # a lane that connected has earned a short retry

    while True:
        attempts += 1
        source = source_factory()
        live = bool(getattr(source, "live", False))
        try:
            sent = await stream_lane(
                core_url, token, session_id, lane, source,
                client_name=client_name, on_open=was_opened,
            )
            total += sent
            if not live:
                return total
            problem: str | SourceError = "ended"
        except SourceError as exc:
            if not live:
                raise
            sent = 0
            problem = exc
        except LaneBusy as exc:
            if not opened or (max_attempts is not None and attempts >= max_attempts):
                raise
            log.warning(
                "lane %s still held by its previous connection (%s); retrying in %.0fs",
                lane, exc, delay,
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECONNECT_MAX_S)
            continue
        except (OSError, websockets.exceptions.WebSocketException) as exc:
            if max_attempts is not None and attempts >= max_attempts:
                raise
            log.warning(
                "lane %s lost (%s); reconnecting in %.0fs", lane, exc, delay
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECONNECT_MAX_S)
            continue
        # The device ended or failed. Same name again: a headset that comes
        # back, or an audio server that restarted, answers to it.
        if sent >= HEALTHY_FRAMES:
            device_delay = RECONNECT_DELAY_S
        if max_attempts is not None and attempts >= max_attempts:
            if isinstance(problem, SourceError):
                raise problem
            raise CaptureError(f"lane {lane}: {source.description} kept ending")
        log.warning(
            "lane %s: %s %s; reopening in %.0fs",
            lane, source.description,
            "ended" if problem == "ended" else f"failed ({problem})", device_delay,
        )
        await asyncio.sleep(device_delay)
        device_delay = min(device_delay * 2, RECONNECT_MAX_S)


def _is_lane_busy(reply: str | bytes) -> bool:
    import json

    try:
        return json.loads(reply).get("code") == "lane_busy"
    except (json.JSONDecodeError, AttributeError):
        return False


def _parse_ready(reply: str | bytes) -> bool:
    import json

    try:
        return json.loads(reply).get("type") == "ready"
    except (json.JSONDecodeError, AttributeError):
        return False


async def stream_session(
    core_url: str,
    token: str,
    session_id: str,
    sources: dict[p.Lane, AudioSource] | dict[p.Lane, object],
    *,
    reconnect: bool = False,
) -> dict[str, int]:
    """Run every lane concurrently.

    One lane failing for good takes the session down. Running on with a dead
    lane would be worse than stopping: the transcript would silently become
    one-sided, which looks like the other party going quiet rather than like a
    bug.

    With ``reconnect``, ``sources`` maps a lane to a *factory* rather than a
    source, because a reconnecting lane needs a fresh one each time -- a
    closed file or a terminated subprocess cannot be reopened.
    """
    if reconnect:
        runners = [
            stream_lane_forever(core_url, token, session_id, lane, factory)
            for lane, factory in sources.items()
        ]
    else:
        runners = [
            stream_lane(core_url, token, session_id, lane, source)
            for lane, source in sources.items()
        ]
    results = await asyncio.gather(*runners)
    return dict(zip(sources, results, strict=True))
