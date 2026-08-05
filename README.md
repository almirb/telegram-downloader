<div align="center">

<img src="assets/banner.svg" alt="Telegram Downloader" width="880">

<p>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-22C55E?style=flat-square" alt="License: MIT"></a>
  <a href="https://github.com/LonamiWebs/Telethon"><img src="https://img.shields.io/badge/built%20with-Telethon-2CA5E0?style=flat-square&logo=telegram&logoColor=white" alt="Built with Telethon"></a>
  <a href="https://docs.astral.sh/uv/"><img src="https://img.shields.io/badge/uv-managed-DE5FE9?style=flat-square&logo=uv&logoColor=white" alt="Managed with uv"></a>
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-64748B?style=flat-square" alt="Platforms">
</p>

<p>
  <strong>Download every video from a Telegram channel into a local folder, optionally extracting the audio as MP3.</strong>
</p>

<p>
  Built for long channels: it downloads several files at once, skips what it already has,<br>
  and resumes an interrupted file from the exact byte it stopped at.
</p>

</div>

---

## Features

- Works with public channels (`@name`), numeric ids and **private channel invite links** (`https://t.me/+...`)
- **Parallel downloads**, configurable (3 by default)
- **Resume**: stop with Ctrl+C and continue later, mid-file
- Skips files already downloaded, without transferring a single byte
- Optional **MP3 extraction** via ffmpeg, with the option to delete the video afterwards
- Handles **FloodWait** without losing progress
- Refuses to run twice over the same folder, which would corrupt the downloads

## Requirements

- Python 3.11+
- [uv](https://docs.astral.sh/uv/)
- `ffmpeg` on PATH (only needed for `--mp3`)

## Install

```bash
git clone https://github.com/almirb/telegram-downloader.git
cd telegram-downloader
uv sync
cp .env.example .env
```

Fill in `.env` with the credentials from https://my.telegram.org (API development tools):

```
TELEGRAM_API_ID=1234567
TELEGRAM_API_HASH=0123456789abcdef0123456789abcdef
```

Then sign in once, **in a real interactive terminal**:

```bash
uv run telegram-downloader --login
```

It asks for your phone in international format (`+15551234567`), the code Telegram sends you, and your two-step password if you have one. The session is stored in `sessions/` and is never asked for again — every later command runs without interaction.

> Environments with no keyboard input (CI, agents) cannot perform this first login. The app detects that and explains what to do instead of raising an error.

`TELEGRAM_BOT_TOKEN` is optional: when set, the app signs in as a bot instead of using your account. Bots can only read channels where they are administrators, so in most cases leave it empty.

## Usage

```bash
uv run telegram-downloader "@mychannel"
uv run telegram-downloader https://t.me/mychannel --limit 10
uv run telegram-downloader "@mychannel" --mp3
uv run telegram-downloader "@mychannel" --mp3 --delete-video
```

Files land in `downloads/<channel>/`. Each one is prefixed with the message id, so the channel order is preserved and names never collide.

> **On PowerShell the quotes are required.** Without them, `@mychannel` is parsed as splatting and the argument is lost. `https://t.me/...` links and numeric ids need no quotes.

### Private channels

Private channels have **no `@`** — the public handle simply does not exist. Use the invite link directly:

```bash
uv run telegram-downloader https://t.me/+AbCdEfGhIjKlMnOp
```

If you are not a member yet, the command tells you and does nothing. Either join from the Telegram app, or pass `--join` to join automatically:

```bash
uv run telegram-downloader https://t.me/+AbCdEfGhIjKlMnOp --join --mp3
```

Joining a channel is visible to its administrators, which is why it never happens without `--join`.

Alternatively, if you are already a member, list what you follow and use the **numeric id** — it stays valid even if the invite link is revoked:

```bash
uv run telegram-downloader --list-chats
```

```
              ID  @                        TITLE
----------------  ------------------------ ----------------------------------------
  -1001234567890  (private)                My Course Channel
  -1009876543210  @otherchannel            Other Channel
```

For private channels the destination folder is named after the channel **title**, since there is no `@`.

### Options

| Option                | Description                                                                               |
| --------------------- | ----------------------------------------------------------------------------------------- |
| `channel`           | `@username`, `https://t.me/username`, numeric id or invite link `https://t.me/+...` |
| `--login`           | Only authenticate and store the session                                                   |
| `--list-chats`      | List the channels and groups you follow, with id and`@`                                 |
| `-o, --output`      | Destination folder (default:`downloads/<channel>`)                                      |
| `-l, --limit`       | Download only the N most recent videos                                                    |
| `--delay`           | Seconds between download starts (default:`1.5`)                                         |
| `-c, --concurrency` | How many videos to download at once (default:`DOWNLOAD_CONCURRENCY`, or 3)              |
| `--join`            | Join the channel through the invite link when you are not a member                        |
| `--mp3`             | Extract the audio of each video to MP3                                                    |
| `--mp3-bitrate`     | MP3 bitrate (default:`192k`)                                                            |
| `--delete-video`    | Delete the video after creating the MP3 (requires`--mp3`)                               |
| `--overwrite`       | Download and convert again even for files already present                                 |
| `--session`         | Name of the session file                                                                  |
| `-v, --verbose`     | Debug logs                                                                                |

MP3 extraction can also be done in a second pass: run without `--mp3` to fetch everything, then run again with `--mp3` and the videos already on disk are converted without being downloaded again.

## Stopping and resuming

Press Ctrl+C whenever you want and run the same command again. Nothing is re-downloaded needlessly, at two levels:

- **Finished files** are skipped. The name is deterministic (`{message id}_{original name}`) and the local size is compared against the size Telegram reports before anything is transferred. If they match, no bytes leave the network.
- **A file interrupted midway** continues where it stopped. Whatever arrived stays in a `.part`, and the resume uses `iter_download(offset=...)` from the last complete 4096-byte block.

The state is the folder itself — there is no index or manifest that could drift out of sync with the files on disk. A `.part` larger than the final size is treated as suspect and downloaded again.

The same applies to FloodWait: getting blocked in the middle of a large file resumes from that point instead of discarding what already arrived.

Use `--overwrite` to force everything to be downloaded again.

### One run per folder

Two simultaneous runs over the same folder corrupt each other's files: both write to the same `.part`, and a `truncate` from one in the middle of the other's write leaves a gap of zeros inside the video — with the correct final size, which makes the corruption easy to miss.

The destination folder is therefore locked while a download runs (`.downloader.lock`). A second run is refused immediately with an explanation. The lock belongs to the operating system, so it is released automatically if the process dies — there is no stale lock after a crash.

To download two channels at the same time, give them separate folders with `--output`.

## Speed

Two things drive throughput:

- **`cryptg`** (a required dependency). All MTProto traffic is encrypted, and without it Telethon decrypts in pure Python, making downloads CPU-bound rather than network-bound. Measured on one machine: `pyaes` 0.87 MB/s versus `cryptg` 916 MB/s of decryption.
- **Parallel downloads** (`--concurrency`, default 3). Telegram appears to rate-limit each connection individually, so a single sequential stream cannot reach your full bandwidth.

Raising concurrency is not free: every stream is another concurrent request against the API, and Telegram answers with FloodWait. 3 is a conservative starting point; 4 to 6 is a reasonable range. Past that the gain fades — your own bandwidth becomes the limit — while the risk keeps growing.

## FloodWait

Telegram temporarily blocks clients that request too fast. This is handled at two levels:

- short waits (up to 60s) are absorbed by Telethon itself;
- longer ones raise `FloodWaitError`, which is caught during the download, waits `e.seconds + 5` and retries — up to 5 attempts per file, resuming rather than restarting.

There is also a 1.5s spacing between download starts (`--delay`). On large channels, raising it further lowers the chance of being blocked.

## Project layout

```
src/telegram_downloader/
  cli.py         # arguments and entry point
  config.py      # credentials and settings from .env
  downloader.py  # message collection, download, resume, FloodWait
  converter.py   # audio extraction via ffmpeg
  locking.py     # folder lock against concurrent runs
```

## Author

Almir Bolduan

## License

MIT — see [LICENSE](LICENSE).

---

<sub>This is an independent project and is not affiliated with, endorsed by, or sponsored by Telegram. "Telegram" and the paper plane mark belong to Telegram FZ-LLC.</sub>
