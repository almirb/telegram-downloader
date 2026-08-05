"""Command line interface."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from tqdm import tqdm

from .config import ConfigError, load_settings
from .converter import FFmpegNotFoundError, ensure_ffmpeg
from .downloader import (
    ChannelResolutionError,
    DownloadOptions,
    run,
    run_list_chats,
    run_login,
)
from .locking import OutputLockedError

_INTERACTIVE_LOGIN_HINT = (
    "The first login needs an interactive terminal to type the phone number and code,\n"
    "and this environment has no keyboard input.\n\n"
    "Open a real terminal in the project folder and run:\n"
    "    uv run telegram-downloader --login\n\n"
    "Enter your phone in international format (+15551234567), the code sent to the\n"
    "Telegram app and, if you use one, your two-step password. The session is stored\n"
    "in sessions/ and every later command runs without any interaction."
)


class _TqdmLoggingHandler(logging.Handler):
    """Writes log lines through tqdm so they do not scramble the progress bars."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            tqdm.write(self.format(record))
        except Exception:  # noqa: BLE001 - a log handler must never crash the app
            self.handleError(record)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="telegram-downloader",
        description="Download every video from a Telegram channel.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples (in PowerShell the quotes around @ are required, otherwise it\n"
            "reads the @ as splatting and swallows the argument):\n"
            '  telegram-downloader "@mychannel"\n'
            "  telegram-downloader https://t.me/mychannel --limit 10\n"
            '  telegram-downloader "@mychannel" --mp3 --delete-video\n'
            "\n"
            "Private channels have no @. Use the invite link or the numeric id:\n"
            "  telegram-downloader https://t.me/+AbCdEfGhIjKlMnOp\n"
            "  telegram-downloader --list-chats        (lists what you follow)\n"
        ),
    )
    parser.add_argument(
        "channel",
        nargs="?",
        help=(
            "Telegram channel: @username, https://t.me/username, numeric id "
            "or a private channel invite link (https://t.me/+...)."
        ),
    )
    parser.add_argument(
        "--login",
        action="store_true",
        help="Only authenticate and store the session. Needs an interactive terminal.",
    )
    parser.add_argument(
        "--list-chats",
        action="store_true",
        help="List the channels and groups you follow, with id and @, then exit.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Destination folder (default: downloads/<channel> inside the project).",
    )
    parser.add_argument(
        "-l",
        "--limit",
        type=int,
        default=None,
        help="Download only the N most recent videos (default: all of them).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.5,
        help="Seconds between download starts, lowers the risk of FloodWait (default: 1.5).",
    )
    parser.add_argument(
        "-c",
        "--concurrency",
        type=int,
        default=None,
        help="How many videos to download at once. Overrides DOWNLOAD_CONCURRENCY from .env.",
    )
    parser.add_argument(
        "--join",
        action="store_true",
        help="Join the channel automatically when the invite link points to one "
        "you are not a member of yet.",
    )
    parser.add_argument(
        "--mp3",
        action="store_true",
        help="Extract the audio of each video to MP3 using ffmpeg.",
    )
    parser.add_argument(
        "--mp3-bitrate",
        default="192k",
        help="Bitrate of the generated MP3 (default: 192k).",
    )
    parser.add_argument(
        "--delete-video",
        action="store_true",
        help="Remove the video after the MP3 is created. Requires --mp3.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Download and convert again even for files already present.",
    )
    parser.add_argument(
        "--session",
        default="telegram-downloader",
        help="Name of the Telegram session file (default: telegram-downloader).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show debug logs, including Telethon's.",
    )
    return parser


def _print_chats(chats: list[tuple[int, str, str | None]]) -> None:
    if not chats:
        print(
            "No channels or groups found. If you authenticated with TELEGRAM_BOT_TOKEN, "
            "note that bots have no chat list."
        )
        return

    print(f"\n{len(chats)} channels/groups found:\n")
    print(f"{'ID':>16}  {'@':<24} TITLE")
    print(f"{'-' * 16}  {'-' * 24} {'-' * 40}")
    for chat_id, title, username in chats:
        handle = f"@{username}" if username else "(private)"
        print(f"{chat_id:>16}  {handle:<24} {title}")
    print("\nUse the ID or the @ as the command argument.")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    handler = _TqdmLoggingHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        handlers=[handler],
    )
    if not args.verbose:
        logging.getLogger("telethon").setLevel(logging.WARNING)

    if not args.channel and not (args.list_chats or args.login):
        parser.error("provide a channel or use --login / --list-chats")

    if args.delete_video and not args.mp3:
        print("--delete-video only makes sense together with --mp3.", file=sys.stderr)
        return 2

    if args.mp3:
        try:
            ensure_ffmpeg()
        except FFmpegNotFoundError as error:
            print(str(error), file=sys.stderr)
            return 1

    try:
        settings = load_settings(args.session)
    except ConfigError as error:
        print(str(error), file=sys.stderr)
        return 1

    try:
        if args.login:
            me = asyncio.run(run_login(settings))
            name = " ".join(filter(None, [me.first_name, me.last_name])) or "account"
            handle = f" (@{me.username})" if me.username else ""
            print(f"Signed in as {name}{handle}. Session saved to {settings.session_path}.session")
            return 0

        if args.list_chats:
            _print_chats(asyncio.run(run_list_chats(settings)))
            return 0

        options = DownloadOptions(
            channel=args.channel,
            output_dir=args.output,
            limit=args.limit,
            delay=args.delay,
            concurrency=args.concurrency or settings.concurrency,
            to_mp3=args.mp3,
            mp3_bitrate=args.mp3_bitrate,
            delete_video=args.delete_video,
            overwrite=args.overwrite,
            join=args.join,
        )
        stats = asyncio.run(run(settings, options))
    except EOFError:
        print(_INTERACTIVE_LOGIN_HINT, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(
            "\nInterrupted. Partial progress was kept in the .part files: "
            "run the same command again to continue where it stopped.",
            file=sys.stderr,
        )
        return 130
    except (ChannelResolutionError, OutputLockedError) as error:
        print(str(error), file=sys.stderr)
        return 1

    logging.info(
        "Done: %d found | %d downloaded | %d already there | %d converted | %d failed",
        stats.found,
        stats.downloaded,
        stats.skipped,
        stats.converted,
        stats.failed,
    )
    return 1 if stats.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
