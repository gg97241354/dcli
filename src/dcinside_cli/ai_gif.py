"""Extract bounded time samples from GIF attachments for image review."""

from bisect import bisect_right
from io import BytesIO
import warnings

from PIL import Image

from .images import MAX_IMAGE_PIXELS

GIFS_PER_REQUEST = 2
TILE_SIZE = 256
MAX_GIF_FRAMES = 480
MAX_GIF_PASS_PIXELS = 240_000_000


def sample_times(duration_ms: int) -> list[int]:
    if duration_ms >= 5000:
        return [duration_ms * (2 * segment + 1) // 10 for segment in range(5)]
    return list(range(0, duration_ms, 1000))


def gif_samples(data: bytes) -> tuple[list[Image.Image], bool]:
    """Return downscaled frames and whether the decoding limit cut coverage short."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(BytesIO(data)) as source:
            pixels = source.width * source.height
            if pixels > MAX_IMAGE_PIXELS:
                raise ValueError("GIF 해상도가 너무 큽니다.")
            max_frames = min(MAX_GIF_FRAMES, max(1, MAX_GIF_PASS_PIXELS // pixels))
            ends = []
            elapsed = 0
            for index in range(max_frames):
                try:
                    source.seek(index)
                except EOFError:
                    break
                delay = source.info.get("duration") or 100
                elapsed += max(20, delay)
                ends.append(elapsed)
            truncated = False
            if len(ends) == max_frames:
                try:
                    source.seek(max_frames)
                except EOFError:
                    pass
                else:
                    truncated = True
            indexes = dict.fromkeys(bisect_right(ends, timestamp) for timestamp in sample_times(elapsed))
            samples = []
            for index in indexes:
                source.seek(index)
                frame = source.convert("RGBA")
                frame.thumbnail((TILE_SIZE, TILE_SIZE), Image.Resampling.LANCZOS)
                samples.append(frame)
            return samples, truncated


def frame_sheet(groups: list[list[Image.Image]], tile_size: int = TILE_SIZE) -> Image.Image:
    columns = min(3, max(map(len, groups)))
    rows = sum((len(frames) + columns - 1) // columns for frames in groups)
    sheet = Image.new("RGB", (columns * tile_size, rows * tile_size), "white")
    row_offset = 0
    for frames in groups:
        for index, frame in enumerate(frames):
            row, column = divmod(index, columns)
            x = column * tile_size + (tile_size - frame.width) // 2
            y = (row_offset + row) * tile_size + (tile_size - frame.height) // 2
            sheet.paste(frame, (x, y), frame if frame.mode == "RGBA" else None)
        row_offset += (len(frames) + columns - 1) // columns
    return sheet
