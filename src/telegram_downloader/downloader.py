"""Collects and downloads videos from a Telegram channel."""

from __future__ import annotations

import asyncio
import logging
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from telethon import TelegramClient
from telethon.errors import (
    FloodWaitError,
    InviteHashEmptyError,
    InviteHashExpiredError,
    InviteHashInvalidError,
    UserAlreadyParticipantError,
)
from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest
from telethon.tl.types import (
    ChatInviteAlready,
    ChatInvitePeek,
    InputMessagesFilterDocument,
    InputMessagesFilterVideo,
)
from tqdm import tqdm

from .config import DEFAULT_CONCURRENCY, DEFAULT_DOWNLOAD_DIR, Settings
from .converter import ConversionError, convert_to_mp3
from .locking import lock_output_dir

logger = logging.getLogger(__name__)

_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_MAX_STEM_LENGTH = 120

# The API serves aligned blocks; resuming on a multiple avoids re-reading data.
_OFFSET_ALIGNMENT = 4096

# Invite links for private channels: https://t.me/+HASH, t.me/joinchat/HASH or just +HASH
_INVITE_PATTERN = re.compile(
    r"^(?:(?:https?://)?(?:t\.me|telegram\.me)/(?:joinchat/|\+)|\+)([\w-]+)/?$"
)


class ChannelResolutionError(RuntimeError):
    """The given channel could not be reached."""


class IncompleteDownloadError(RuntimeError):
    """The stream ended before delivering the whole file."""


@dataclass
class DownloadOptions:
    channel: str
    output_dir: Path | None = None
    limit: int | None = None
    delay: float = 1.5
    concurrency: int = DEFAULT_CONCURRENCY
    to_mp3: bool = False
    mp3_bitrate: str = "192k"
    delete_video: bool = False
    overwrite: bool = False
    join: bool = False
    max_flood_retries: int = 5


@dataclass
class DownloadStats:
    found: int = 0
    downloaded: int = 0
    skipped: int = 0
    converted: int = 0
    failed: int = 0


def slugify(value: str) -> str:
    """Turn a channel title or handle into a valid folder name."""
    slug = _INVALID_FILENAME_CHARS.sub("_", value.strip())
    slug = re.sub(r"\s+", "_", slug).strip("._ ")
    return slug[:_MAX_STEM_LENGTH] or "channel"


def invite_hash(channel: str) -> str | None:
    """Extract the hash from an invite link, or None when it is not an invite."""
    match = _INVITE_PATTERN.match(channel.strip())
    return match.group(1) if match else None


async def resolve_channel(client: TelegramClient, channel: str, join: bool = False):
    """Resolve @username, public link, numeric id or private invite link."""
    hash_value = invite_hash(channel)
    if hash_value is None:
        try:
            return await client.get_entity(channel)
        except ValueError as error:
            raise ChannelResolutionError(
                f"Could not resolve {channel!r}: {error}. "
                "For private channels use the invite link (https://t.me/+...)."
            ) from error

    try:
        invite = await client(CheckChatInviteRequest(hash_value))
    except (InviteHashInvalidError, InviteHashExpiredError, InviteHashEmptyError) as error:
        raise ChannelResolutionError(
            f"Invalid or expired invite link: {channel}. Ask the admin for a fresh one."
        ) from error

    if isinstance(invite, (ChatInviteAlready, ChatInvitePeek)):
        return invite.chat

    title = getattr(invite, "title", None) or channel
    if not join:
        raise ChannelResolutionError(
            f"You are not a member of {title!r} yet. Join the channel from the Telegram app, "
            "or re-run with --join to join automatically."
        )

    logger.info("Joining channel %r through the invite link...", title)
    try:
        updates = await client(ImportChatInviteRequest(hash_value))
    except UserAlreadyParticipantError:
        invite = await client(CheckChatInviteRequest(hash_value))
        return invite.chat
    return updates.chats[0]


def _channel_slug(entity, fallback: str) -> str:
    username = getattr(entity, "username", None)
    if username:
        return slugify(username)
    title = getattr(entity, "title", None)
    if title:
        return slugify(title)
    # No title available: reduce the argument itself (@name, link or id) to its last segment.
    return slugify(fallback.strip().rstrip("/").split("/")[-1].lstrip("@+"))


def _is_video(message) -> bool:
    if message.video is not None:
        return True
    document = message.document
    if document is None:
        return False
    return bool(document.mime_type and document.mime_type.startswith("video/"))


def _target_filename(message) -> str:
    """Stable, filesystem-safe name for the file, prefixed with the message id."""
    original = message.file.name if message.file is not None else None
    if original:
        cleaned = _INVALID_FILENAME_CHARS.sub("_", original).strip(". ")
    else:
        cleaned = ""

    if not cleaned:
        extension = (message.file.ext if message.file is not None else None) or ".mp4"
        cleaned = f"video{extension}"

    path = Path(cleaned)
    stem = path.stem[:_MAX_STEM_LENGTH] or "video"
    suffix = path.suffix or ".mp4"
    return f"{message.id:07d}_{stem}{suffix}"


async def collect_videos(client: TelegramClient, entity, limit: int | None) -> list:
    """Gather video messages, covering both videos and files sent as documents."""
    found: dict[int, object] = {}

    for message_filter in (InputMessagesFilterVideo, InputMessagesFilterDocument):
        async for message in client.iter_messages(entity, filter=message_filter, limit=limit):
            if message.id not in found and _is_video(message):
                found[message.id] = message

    ordered = sorted(found.values(), key=lambda message: message.id, reverse=True)
    if limit is not None:
        ordered = ordered[:limit]
    ordered.reverse()
    return ordered


async def list_chats(client: TelegramClient) -> list[tuple[int, str, str | None]]:
    """List channels and groups the account belongs to: (id, title, username)."""
    chats: list[tuple[int, str, str | None]] = []
    async for dialog in client.iter_dialogs():
        if dialog.is_channel or dialog.is_group:
            entity = dialog.entity
            title = getattr(entity, "title", None) or str(dialog.id)
            chats.append((dialog.id, title, getattr(entity, "username", None)))
    return chats


class _SlotPool:
    """Hands out screen lines to the concurrent progress bars."""

    def __init__(self, size: int) -> None:
        self._free = list(range(size))

    def take(self) -> int:
        return self._free.pop(0) if self._free else 0

    def give(self, slot: int) -> None:
        self._free.insert(0, slot)


class _StartGate:
    """Spaces download starts over time, even with several running in parallel."""

    def __init__(self, delay: float) -> None:
        self._delay = delay
        self._next_start = 0.0

    async def wait(self) -> None:
        if self._delay <= 0:
            return
        loop = asyncio.get_running_loop()
        now = loop.time()
        start = max(now, self._next_start)
        self._next_start = start + self._delay
        if start > now:
            await asyncio.sleep(start - now)


def _resume_offset(partial: Path, expected_size: int | None) -> int:
    """Byte to resume an existing .part from."""
    if not partial.exists():
        return 0

    size = partial.stat().st_size
    # Larger than expected only happens with inconsistent data (leftovers from another
    # file, for instance); starting over is safer than splicing onto it.
    if expected_size is not None and size > expected_size:
        return 0
    return size - (size % _OFFSET_ALIGNMENT)


async def _promote(partial: Path, destination: Path, attempts: int = 8) -> None:
    """Rename the .part to its final name.

    On Windows, antivirus software and indexers routinely hold a large file for a
    moment right after it is closed, which makes the rename fail with WinError 32.
    The content is already intact on disk, so retrying beats downloading it again.
    """
    for attempt in range(1, attempts + 1):
        try:
            partial.replace(destination)
            return
        except PermissionError:
            if attempt == attempts:
                raise
            await asyncio.sleep(0.25 * attempt)


async def _stream_to_partial(
    client: TelegramClient,
    message,
    partial: Path,
    offset: int,
    total: int | None,
    description: str,
    slot: int,
) -> None:
    with open(partial, "r+b" if offset else "wb") as handle:
        if offset:
            handle.seek(offset)
            handle.truncate(offset)

        with tqdm(
            total=total,
            initial=offset,
            unit="B",
            unit_scale=True,
            unit_divisor=1024,
            desc=description,
            position=slot,
            leave=False,
        ) as bar:
            async for chunk in client.iter_download(message, offset=offset):
                handle.write(chunk)
                bar.update(len(chunk))


async def _download_with_retry(
    client: TelegramClient,
    message,
    destination: Path,
    options: DownloadOptions,
    slots: _SlotPool,
) -> bool:
    partial = destination.with_name(destination.name + ".part")
    total = message.file.size if message.file is not None else None

    # The whole file may already be in the .part, with only the rename left to do.
    if total is not None and partial.exists() and partial.stat().st_size == total:
        logger.info("%s was already complete in .part, just finalizing", destination.name)
        await _promote(partial, destination)
        return True

    for attempt in range(1, options.max_flood_retries + 1):
        offset = _resume_offset(partial, total)
        if offset:
            logger.info("Resuming %s from %.1f MB", destination.name, offset / 1024 / 1024)

        slot = slots.take()
        try:
            await _stream_to_partial(
                client, message, partial, offset, total, destination.name[:40], slot
            )
        except FloodWaitError as error:
            # The .part is kept on purpose: the next attempt resumes where it stopped.
            wait = error.seconds + 5
            logger.warning(
                "API FloodWait: waiting %ss before resuming (attempt %d/%d) - %s",
                wait,
                attempt,
                options.max_flood_retries,
                destination.name,
            )
            await asyncio.sleep(wait)
            continue
        finally:
            slots.give(slot)

        written = partial.stat().st_size
        if total is not None and written != total:
            raise IncompleteDownloadError(
                f"received {written} of {total} bytes (.part kept so it can resume)"
            )

        await _promote(partial, destination)
        return True

    logger.error(
        "Giving up on %s after %d FloodWait blocks", destination.name, options.max_flood_retries
    )
    return False


async def download_channel_videos(
    client: TelegramClient,
    options: DownloadOptions,
) -> DownloadStats:
    stats = DownloadStats()

    entity = await resolve_channel(client, options.channel, options.join)
    title = getattr(entity, "title", None) or getattr(entity, "username", options.channel)
    logger.info("Channel: %s", title)

    output_dir = options.output_dir or DEFAULT_DOWNLOAD_DIR / _channel_slug(entity, options.channel)
    output_dir.mkdir(parents=True, exist_ok=True)
    logger.info("Destination: %s", output_dir)

    logger.info("Listing videos...")
    messages = await collect_videos(client, entity, options.limit)
    stats.found = len(messages)
    logger.info("%d video(s) found", stats.found)

    concurrency = max(1, options.concurrency)
    semaphore = asyncio.Semaphore(concurrency)
    slots = _SlotPool(concurrency)
    gate = _StartGate(options.delay)
    logger.info("Downloading up to %d file(s) at a time", concurrency)

    async def process(index: int, message) -> None:
        async with semaphore:
            await _process_message(
                client, message, index, stats, options, output_dir, slots, gate
            )

    with lock_output_dir(output_dir):
        await asyncio.gather(*(process(i, m) for i, m in enumerate(messages, start=1)))
    return stats


async def _process_message(
    client: TelegramClient,
    message,
    index: int,
    stats: DownloadStats,
    options: DownloadOptions,
    output_dir: Path,
    slots: _SlotPool,
    gate: _StartGate,
) -> None:
    destination = output_dir / _target_filename(message)
    expected_size = message.file.size if message.file is not None else None

    already_complete = (
        destination.exists()
        and not options.overwrite
        and (expected_size is None or destination.stat().st_size == expected_size)
    )

    if already_complete:
        stats.skipped += 1
        logger.info("[%d/%d] Already there, skipping: %s", index, stats.found, destination.name)
    else:
        await gate.wait()
        logger.info("[%d/%d] Downloading: %s", index, stats.found, destination.name)
        try:
            downloaded = await _download_with_retry(
                client, message, destination, options, slots
            )
        except Exception as error:
            stats.failed += 1
            logger.error("Failed to download %s: %s", destination.name, error)
            return

        if not downloaded:
            stats.failed += 1
            return
        stats.downloaded += 1

    if options.to_mp3:
        try:
            audio = await asyncio.to_thread(
                convert_to_mp3, destination, options.mp3_bitrate, options.overwrite
            )
            stats.converted += 1
            logger.info("Audio extracted: %s", audio.name)
            if options.delete_video:
                destination.unlink(missing_ok=True)
        except ConversionError as error:
            stats.failed += 1
            logger.error("%s", error)


@asynccontextmanager
async def connected_client(settings: Settings):
    client = TelegramClient(str(settings.session_path), settings.api_id, settings.api_hash)
    # Short waits imposed by the API are absorbed by Telethon itself.
    client.flood_sleep_threshold = 60

    if settings.bot_token:
        await client.start(bot_token=settings.bot_token)
    else:
        await client.start()

    try:
        yield client
    finally:
        await client.disconnect()


async def run(settings: Settings, options: DownloadOptions) -> DownloadStats:
    async with connected_client(settings) as client:
        return await download_channel_videos(client, options)


async def run_list_chats(settings: Settings) -> list[tuple[int, str, str | None]]:
    async with connected_client(settings) as client:
        return await list_chats(client)


async def run_login(settings: Settings):
    """Authenticate and return the logged-in account, saving the session for later runs."""
    async with connected_client(settings) as client:
        return await client.get_me()
