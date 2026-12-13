"""Compact terminal display for the AI admin watcher."""

from collections import deque

from base64 import b64decode
from dataclasses import replace
from io import BytesIO

from PIL import Image, ImageOps
from rich.color import Color
from rich.console import Group
from rich.panel import Panel
from rich.style import Style
from rich.table import Table
from rich.text import Text


def make_thumbnail(jpeg):
    with Image.open(BytesIO(b64decode(jpeg))) as source:
        preview = ImageOps.contain(source, (20, 12), Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (20, 12), (27, 30, 35))
        canvas.paste(preview, ((canvas.width - preview.width) // 2, (canvas.height - preview.height) // 2))
    return tuple(tuple(canvas.getpixel((x, y)) for x in range(canvas.width)) for y in range(canvas.height))


def render_thumbnail(pixels):
    lines = []
    for top, bottom in zip(pixels[::2], pixels[1::2]):
        line = Text(no_wrap=True)
        for upper, lower in zip(top, bottom):
            line.append("▀", Style(color=Color.from_rgb(*upper), bgcolor=Color.from_rgb(*lower)))
        lines.append(line)
    return Group(*lines)


class Dashboard:
    def __init__(self, gallery, model):
        self.gallery = gallery
        self.model = model
        self.health = "첫 글 목록 확인 중"
        self.received = 0
        self.active = {}
        self.done = 0
        self.incomplete = 0
        self.alerts = 0
        self.total_seconds = 0.0
        self.model_calls = 0
        self.model_seconds = 0.0
        self.recent = deque(maxlen=5)
        self.error = None
        self.gallery_input = None
        self.gallery_message = None
        self.candidates = {}
        self.selected = None
        self.moderation_message = None
        self.moderation_busy = False
        self.preview_enabled = True

    def offer(self, candidate):
        prior = self.candidates.get(candidate.post_id)
        if prior is not None and (prior.policy[0] == "31d" or candidate.policy[0] != "31d"):
            candidate, prior = prior, candidate
        if prior is not None:
            candidate = replace(candidate, thumbnail=candidate.thumbnail or prior.thumbnail,
                                evidence_url=candidate.evidence_url or prior.evidence_url)
        self.candidates[candidate.post_id] = candidate
        if self.selected is None:
            self.selected = candidate.post_id

    def move_selection(self, step):
        options = list(self.candidates)
        if options:
            self.selected = options[(options.index(self.selected) + step) % len(options)]

    def remove(self, post_id):
        self.candidates.pop(post_id, None)
        if self.selected not in self.candidates:
            self.selected = next(iter(self.candidates), None)

    def gallery_key(self, key):
        if self.gallery_input is None:
            if key.lower() == "g":
                self.gallery_input = ""
                self.gallery_message = None
            return None
        if key == "\x1b":
            self.gallery_input = None
        elif key in ("\r", "\n"):
            gallery = self.gallery_input
            self.gallery_input = None
            return gallery
        elif key == "\b":
            self.gallery_input = self.gallery_input[:-1]
        elif key.isprintable():
            self.gallery_input += key
        return None

    def finish(self, post_id, seconds, incomplete):
        self.active.pop(post_id, None)
        self.done += 1
        self.incomplete += incomplete
        self.total_seconds += seconds

    def summary(self):
        return {
            "received": self.received, "waiting": max(0, self.received - self.done - len(self.active)),
            "processing": len(self.active), "processed": self.done, "incomplete": self.incomplete,
            "alerts": self.alerts, "average_seconds": round(self.total_seconds / max(self.done, 1), 2),
            "model_calls": self.model_calls,
            "average_model_seconds": round(self.model_seconds / max(self.model_calls, 1), 2),
        }

    def render(self, *, can_switch=False, moderation=False):
        values = self.summary()
        status = Text()
        status.append(self.gallery, "bold cyan")
        status.append(f"  {self.health}  ·  {self.model}", "dim")
        counts = Text()
        for name, key, color in (
            ("접수", "received", "cyan"), ("대기", "waiting", "yellow"), ("검사 중", "processing", "cyan"),
            ("처리", "processed", "green"), ("보류", "incomplete", "yellow"), ("알림", "alerts", "bold red"),
        ):
            counts.append(f"{name} {values[key]:,}   ", color)
        if self.done:
            counts.append(f"글당 평균 {values['average_seconds']:.1f}초", "dim")
        if self.model_calls:
            counts.append(f"  판정 평균 {values['average_model_seconds']:.1f}초", "dim")
        lines = [status, counts]
        if self.active:
            for post_id, stage in list(self.active.items())[:6]:
                lines.append(Text.assemble((f"#{post_id} ", "cyan"), stage, overflow="ellipsis", no_wrap=True))
        if self.recent:
            lines.append(Text("최근 알림", style="bold"))
            lines.extend(self.recent)
        if moderation and self.selected is not None:
            candidate = self.candidates[self.selected]
            position = list(self.candidates).index(self.selected) + 1
            heading = Text(f"차단 검토 {position}/{len(self.candidates)}", style="bold yellow")
            target = Text(f"#{candidate.post_id} · {candidate.user_id} · {candidate.duration} · {candidate.policy[1]}")
            detail = Text(candidate.title, no_wrap=True, overflow="ellipsis")
            if candidate.thumbnail and self.preview_enabled:
                preview = Table.grid(padding=(0, 1))
                preview.add_column(ratio=1)
                preview.add_column(width=20, no_wrap=True)
                preview.add_row(Group(heading, target, detail), render_thumbnail(candidate.thumbnail))
                lines.append(preview)
            else:
                lines.extend((heading, target, detail))
            shortcuts = "[ ] 선택 · O 글 · H 차단 내역 · A 승인 · X 제외"
            if candidate.evidence_url:
                shortcuts += " · P 근거"
            if candidate.thumbnail:
                shortcuts += " · V 이미지"
            lines.append(Text(shortcuts, style="dim"))
        if self.moderation_message:
            lines.append(Text(self.moderation_message, style="yellow", overflow="ellipsis", no_wrap=True))
        if self.error:
            lines.append(Text(self.error, style="yellow", overflow="ellipsis", no_wrap=True))
        if self.gallery_message:
            lines.append(Text(self.gallery_message, style="yellow", overflow="ellipsis", no_wrap=True))
        subtitle = "G  갤러리 변경  ·  Ctrl+C  종료" if can_switch else "Ctrl+C  종료"
        if self.gallery_input is not None:
            lines.append(Text.assemble(("갤러리 코드  ", "bold cyan"), self.gallery_input, ("▏", "cyan")))
            subtitle = "Enter  전환  ·  Esc  취소"
        return Panel(Group(*lines), title="AI 관리자", subtitle=subtitle, border_style="cyan")
