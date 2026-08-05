"""Extracts the audio track of downloaded videos using ffmpeg."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


class FFmpegNotFoundError(RuntimeError):
    """ffmpeg is not available on PATH."""


class ConversionError(RuntimeError):
    """ffmpeg exited with an error."""


def ensure_ffmpeg() -> str:
    executable = shutil.which("ffmpeg")
    if executable is None:
        raise FFmpegNotFoundError(
            "ffmpeg not found on PATH. On Windows: winget install Gyan.FFmpeg"
        )
    return executable


def convert_to_mp3(video: Path, bitrate: str = "192k", overwrite: bool = False) -> Path:
    """Convert the audio of `video` to MP3 next to the original file."""
    executable = ensure_ffmpeg()
    destination = video.with_suffix(".mp3")

    if destination.exists() and not overwrite:
        return destination

    partial = destination.with_name(destination.name + ".part.mp3")
    command = [
        executable,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(video),
        "-vn",
        "-acodec",
        "libmp3lame",
        "-b:a",
        bitrate,
        str(partial),
    ]

    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        partial.unlink(missing_ok=True)
        raise ConversionError(
            f"ffmpeg failed to convert {video.name}: {result.stderr.strip() or 'unknown error'}"
        )

    partial.replace(destination)
    return destination
