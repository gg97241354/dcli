"""Bounded image downloads and terminal-sized ASCII conversion."""

from __future__ import annotations

from collections import OrderedDict
from io import BytesIO
import time
from urllib.parse import urljoin, urlparse
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError
import requests

from .errors import DCInsideError

MAX_IMAGE_BYTES = 16 * 1024 * 1024
MAX_IMAGE_PIXELS = 32_000_000
ASCII_RAMP = " .:-=+*#%@"


def validate_image_url(url):
    parsed = urlparse(url)
    host = parsed.hostname or ""
    try:
        port = parsed.port
    except ValueError as exc:
        raise DCInsideError("잘못된 이미지 주소입니다.") from exc
    if (parsed.scheme not in {"http", "https"} or parsed.username or parsed.password
            or port not in {None, 80, 443}
            or not any(host == domain or host.endswith("." + domain)
                       for domain in ("dcinside.com", "dcinside.co.kr"))):
        raise DCInsideError("디시인사이드 이미지 서버의 주소가 아닙니다.")


def download_image(session, url, referer, timeout=20, cancel_event=None):
    return download_media(session, url, referer, size_limit=MAX_IMAGE_BYTES, label="이미지",
                          timeout=timeout, cancel_event=cancel_event)


def download_media(session, url, referer, *, size_limit, label, timeout, cancel_event=None, deadline=None):
    def check_cancelled():
        if cancel_event is not None and cancel_event.is_set():
            raise DCInsideError(f"{label} 로드를 취소했습니다.")
        if deadline is not None and time.monotonic() >= deadline:
            raise DCInsideError(f"{label} 다운로드 시간 한도를 넘었습니다.")

    try:
        for _ in range(6):
            check_cancelled()
            validate_image_url(url)
            with session.get(url, headers={"Referer": referer}, timeout=timeout,
                             stream=True, allow_redirects=False) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("Location")
                    if not location:
                        raise DCInsideError(f"{label} 이동 주소가 없습니다.")
                    url = urljoin(url, location)
                    continue
                response.raise_for_status()
                length = response.headers.get("Content-Length", "")
                limit_mb = size_limit // (1024 * 1024)
                if length.isdigit() and int(length) > size_limit:
                    raise DCInsideError(f"{label} 용량이 {limit_mb}MB를 넘습니다.")
                data = bytearray()
                for chunk in response.iter_content(64 * 1024):
                    check_cancelled()
                    data.extend(chunk)
                    if len(data) > size_limit:
                        raise DCInsideError(f"{label} 용량이 {limit_mb}MB를 넘습니다.")
                return bytes(data)
    except requests.RequestException as exc:
        particle = "를" if label == "이미지" else "을"
        raise DCInsideError(f"{label}{particle} 다운로드하지 못했습니다.") from exc
    raise DCInsideError(f"{label} 주소 이동이 너무 많습니다.")


def image_to_ascii(data: bytes, columns: int, max_rows=100) -> str:
    """Render the first frame; compensate for terminal cells being taller than wide."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as original:
                if original.width * original.height > MAX_IMAGE_PIXELS:
                    raise DCInsideError("이미지 해상도가 너무 큽니다.")
                frame = ImageOps.exif_transpose(original).convert("RGBA")
                background = Image.new("RGBA", frame.size, (255, 255, 255, 255))
                background.alpha_composite(frame)
                width = max(1, min(int(columns), 120, frame.width))
                height = max(1, round(frame.height / frame.width * width * 0.5))
                if height > max_rows:
                    width = max(1, round(width * max_rows / height))
                    height = max_rows
                inverted = ImageOps.invert(background.convert("RGB"))
                gray = inverted.convert("L").resize((width, height), Image.Resampling.LANCZOS)
                pixels = gray.tobytes()
                return "\n".join("".join(ASCII_RAMP[p * (len(ASCII_RAMP) - 1) // 255]
                                         for p in pixels[start:start + width])
                                 for start in range(0, len(pixels), width))
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombWarning,
            Image.DecompressionBombError) as exc:
        raise DCInsideError("지원하지 않거나 손상된 이미지입니다.") from exc


class ImageCache:
    """Session-local byte cache, evicting oldest images at a fixed memory budget."""
    def __init__(self, budget=32 * 1024 * 1024):
        self.budget = budget
        self.items = OrderedDict()
        self.size = 0

    def get(self, url):
        data = self.items.get(url)
        if data is not None:
            self.items.move_to_end(url)
        return data

    def put(self, url, data):
        old = self.items.pop(url, None)
        if old is not None:
            self.size -= len(old)
        if len(data) <= self.budget:
            self.items[url] = data
            self.size += len(data)
        while self.size > self.budget:
            _, removed = self.items.popitem(last=False)
            self.size -= len(removed)
