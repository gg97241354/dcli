"""Sample direct DCInside video attachments with bounded local FFmpeg work."""

from io import BytesIO
import json
import math
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time

from PIL import Image

from .ai_gif import sample_times
from .errors import DCInsideError
from .images import MAX_IMAGE_PIXELS, download_media

VIDEO_TILE_SIZE = 384
MAX_VIDEO_BYTES = 64 * 1024 * 1024
VIDEO_DECODE_SECONDS = 15


def _run_tool(executable, options, timeout):
    if timeout <= 0:
        raise subprocess.TimeoutExpired(executable, timeout)
    return subprocess.run(
        [executable, *options], stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout


def video_samples(session, url, referer) -> tuple[list[Image.Image], bool]:
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise DCInsideError("동영상 검사에는 PATH에서 실행할 수 있는 ffmpeg와 ffprobe가 필요합니다.")
    data = download_media(session, url, referer, size_limit=MAX_VIDEO_BYTES, label="동영상",
                          timeout=(3, 5), deadline=time.monotonic() + 15)
    if data[4:8] == b"ftyp":
        format_args = ["-f", "mov", "-enable_drefs", "0"]
    elif data.startswith(b"\x1a\x45\xdf\xa3"):
        format_args = ["-f", "matroska"]
    else:
        raise DCInsideError("MP4 또는 WebM 형식의 첨부 동영상만 검사할 수 있습니다.")

    with TemporaryDirectory(prefix="dcinside-video-") as directory:
        path = Path(directory) / "attachment"
        path.write_bytes(data)
        del data
        input_args = ["-protocol_whitelist", "file", *format_args, "-i", str(path)]
        try:
            raw = _run_tool(ffprobe, ["-v", "error", "-select_streams", "V:0", "-show_entries",
                                     "stream=width,height,duration:format=duration", "-of", "json", *input_args], 4)
            metadata = json.loads(raw)
            stream = metadata["streams"][0]
            duration_value = stream.get("duration")
            if duration_value in {None, "N/A"}:
                duration_value = metadata.get("format", {}).get("duration")
            seconds = float(duration_value)
            pixels = int(stream["width"]) * int(stream["height"])
        except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError) as exc:
            raise DCInsideError("첨부 동영상의 길이와 해상도를 확인할 수 없습니다.") from exc
        if not math.isfinite(seconds) or not 0 < seconds or not 0 < pixels <= MAX_IMAGE_PIXELS:
            raise DCInsideError("첨부 동영상의 길이 또는 해상도가 검사 범위를 벗어났습니다.")

        deadline = time.monotonic() + VIDEO_DECODE_SECONDS
        times = sample_times(max(1, round(seconds * 1000)))
        side = VIDEO_TILE_SIZE
        scale = f"scale=w='min(iw,{side})':h='min(ih,{side})':force_original_aspect_ratio=decrease"
        frames = []
        for timestamp in times:
            try:
                png = _run_tool(ffmpeg, ["-v", "error", "-nostdin", "-threads", "2", "-filter_threads", "1",
                                         "-ss", f"{timestamp / 1000:.3f}", *input_args, "-map", "0:V:0",
                                         "-frames:v", "1", "-vf", scale, "-c:v", "png", "-threads", "1",
                                         "-f", "image2pipe", "pipe:1"], min(4, deadline - time.monotonic()))
                with Image.open(BytesIO(png)) as frame:
                    frames.append(frame.convert("RGB"))
            except (OSError, ValueError, subprocess.SubprocessError):
                if time.monotonic() >= deadline:
                    break
        if not frames:
            raise DCInsideError("첨부 동영상의 대표 프레임을 추출하지 못했습니다.")
        return frames, len(frames) < len(times)
