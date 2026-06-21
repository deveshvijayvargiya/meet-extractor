"""ffmpeg detection + optional audio extraction (mono 16 kHz mp3)."""

import os
import shutil
import subprocess

import config


def ffmpeg_path():
    """Return ffmpeg executable path if on PATH, else None."""
    return shutil.which("ffmpeg")


def prepare_audio(video_path, work_dir):
    """
    If ffmpeg is available and enabled, extract a mono 16 kHz mp3 and return its
    path. Otherwise return the original video path (uploaded directly to Soniox).
    """
    ff = ffmpeg_path()
    if not (config.USE_FFMPEG and ff):
        return video_path, False

    base = os.path.splitext(os.path.basename(video_path))[0]
    out_path = os.path.join(work_dir, base + ".mp3")
    cmd = [
        ff, "-y", "-i", video_path,
        "-vn",                       # drop video
        "-ac", "1",                  # mono
        "-ar", "16000",              # 16 kHz
        "-b:a", config.FFMPEG_AUDIO_BITRATE,
        out_path,
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    return out_path, True
