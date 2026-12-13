"""Parse public board HTML without inferring account IDs from nicknames or IPs."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import unicodedata
from urllib.parse import parse_qs, urljoin, urlparse

from bs4 import BeautifulSoup, NavigableString

from .errors import DCInsideError
from .comment_format import parse_comments, dccon_is_big

BASE_URL = "https://gall.dcinside.com"


@dataclass(frozen=True)
class Entry:
    page: int
    post_id: int
    title: str
    user_id: str | None
    subject: str | None = None
    author: str | None = None
    is_notice: bool = False
    row_kind: str | None = None
    fixed_nickname: bool | None = None
    has_media: bool = field(default=False, compare=False, repr=False)
    source_url: str | None = field(default=None, compare=False, repr=False)
    comment_count: int | None = field(default=None, compare=False, repr=False)

    def to_dict(self) -> dict:
        # Keep internal review metadata out of list/search JSON.
        return {
            "page": self.page,
            "post_id": self.post_id,
            "title": self.title,
            "user_id": self.user_id,
            "subject": self.subject,
            "author": self.author,
        }


def soup_of(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def public_user_id(writer) -> str | None:
    if writer is None or writer.get("data-ip", "").strip():
        return None
    # This attribute is explicitly published by DCInside for the author.
    value = writer.get("data-uid", "").strip()
    return value or None


def subject_text(node) -> str | None:
    if node is None:
        return None
    if 'gall_subject' in node.get('class', []):
        # Full names are hover/hidden content beside the site's abbreviation.
        # Read only the visible short label, without mutating the page soup.
        node = soup_of(str(node)).select_one('.gall_subject')
        for extra in node.select('[class*="full"], .tooltip, [role="tooltip"], [hidden], [aria-hidden="true"], [style*="display:none"], [style*="display: none"]'):
            extra.decompose()
        short = node.select_one('[class*="short"], .subject_inner')
        if short is not None:
            node = short
    value = node.get_text(" ", strip=True)
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1].strip()
    return value or None


def public_author(writer) -> str | None:
    if writer is None:
        return None
    nickname = writer.get("data-nick") or writer.get("user_name")
    if not nickname:
        node = writer.select_one(".nickname")
        nickname = node.get("title") or node.get_text(strip=True) if node is not None else writer.get_text(" ", strip=True)
    return nickname.strip() or None


def fixed_nickname(writer) -> bool | None:
    if writer is None:
        return None
    badge = writer.select_one(".writer_nikcon img[src], img[src*='nik'], img[src*='bestcon']")
    if badge is None:
        return None
    name = urlparse(badge["src"]).path.rsplit("/", 1)[-1].lower()
    if name == "bestcon_fix.png":
        return True
    stem, _, extension = name.rpartition(".")
    if extension in {"gif", "png"} and stem.removeprefix("fix_") in {"nik", "newnik", "managernik", "sub_managernik"}:
        return stem.startswith("fix_")
    return None


def author_label(author, user_id):
    return f"{author or '-'}({user_id})" if user_id else author or "-"


def normalise_list_title(link) -> str:
    """Collapse Unicode whitespace and invisible separators in list titles."""
    raw = link.get_text(" ", strip=False)
    raw = unicodedata.normalize("NFKC", raw)
    normalized = []
    for char in raw:
        category = unicodedata.category(char)
        if char.isspace() or category in {"Zs", "Zl", "Zp"} or char in {"\u200b", "\u2060", "\ufeff"}:
            normalized.append(" ")
        else:
            normalized.append(char)
    title = " ".join("".join(normalized).split())
    if title:
        return title
    for candidate in (link.get("title"), link.get("aria-label")):
        if candidate:
            value = unicodedata.normalize("NFKC", str(candidate))
            value = " ".join(value.replace("\u200b", " ").replace("\u2060", " ").replace("\ufeff", " ").split())
            if value:
                return value
    image_alt = " ".join(image.get("alt", "") for image in link.select("img") if image.get("alt"))
    return " ".join(unicodedata.normalize("NFKC", image_alt).split())


def parse_entries(
    html: str,
    gallery: str,
    page: int,
    *,
    tolerate_missing_titles: bool = False,
    title_fallbacks: list[int] | None = None,
    include_nickname_kind: bool = False,
) -> list[Entry]:
    soup = soup_of(html)
    table = soup.select_one("table.gall_list")
    if table is None:
        raise DCInsideError(
            f"갤러리 '{gallery}' {page}페이지의 글 목록을 읽을 수 없습니다. "
            "갤러리 코드, 접근 제한 또는 페이지 구조 변경을 확인하세요."
        )
    entries: list[Entry] = []
    seen: set[int] = set()
    for row in table.select("tr"):
        title_cell = row.select_one(".gall_tit")
        if title_cell is None:
            continue
        for link in title_cell.select("a[href]"):
            if "reply_numbox" in link.get("class", []):
                continue
            url = urlparse(urljoin(BASE_URL, link["href"]))
            if url.hostname != "gall.dcinside.com" or not url.path.endswith("/board/view/"):
                continue
            query = parse_qs(url.query)
            if query.get("id", [None])[0] != gallery:
                continue
            post_id = query.get("no", [""])[0]
            if not post_id.isdigit() or int(post_id) <= 0:
                continue
            post_id = int(post_id)
            if post_id not in seen:
                title = normalise_list_title(link)
                if not title:
                    if not tolerate_missing_titles:
                        raise DCInsideError(f"{page}페이지 글 {post_id}의 제목 구조를 읽을 수 없습니다.")
                    title = "[제목 확인 불가]"
                    if title_fallbacks is not None:
                        title_fallbacks.append(post_id)
                number_cell = row.select_one(".gall_num")
                number_text = number_cell.get_text(" ", strip=True) if number_cell else ""
                is_notice = (
                    "notice" in row.get("class", [])
                    or row.select_one(".icon_notice") is not None
                    or bool(number_text and not number_text.replace(",", "").isdigit())
                )
                writer = row.select_one(".gall_writer")
                user_id = public_user_id(writer)
                badge = title_cell.select_one(".reply_numbox, .reply_num")
                replies = (number(badge.get_text(strip=True)) if badge is not None else 0)
                entries.append(Entry(
                    page, post_id, title, user_id,
                    subject_text(row.select_one(".gall_subject")),
                    public_author(writer),
                    is_notice, row.get("data-type"),
                    fixed_nickname(writer) if include_nickname_kind and user_id else None,
                    link.select_one(".icon_pic, .icon_recomimg, .icon_img_pic, .icon_movie, .icon_recomovie") is not None,
                    url.geturl(),
                    replies,
                ))
                seen.add(post_id)
            break
    if not entries:
        body = table.select_one("tbody")
        text = table.get_text(" ", strip=True)
        empty_markers = ("게시물이 없습니다", "게시글이 없습니다", "검색결과가 없습니다", "검색 결과가 없습니다", "등록된 글이 없습니다")
        if not any(marker in text for marker in empty_markers) and (body is None or body.select(".gall_tit")):
            raise DCInsideError(f"{page}페이지의 게시글 링크 구조를 읽을 수 없습니다.")
    return entries


def text_of(soup, selector: str, default: str = "") -> str:
    node = soup.select_one(selector)
    return node.get_text(" ", strip=True) if node is not None else default


def number(value: str | int | None) -> int | None:
    if value is None:
        return None
    match = re.search(r"\d[\d,]*", str(value))
    return int(match.group().replace(",", "")) if match else None


def body_text(node) -> str:
    # Work on a copy; other metadata selectors must remain usable.
    fragment = soup_of(str(node))
    for hidden in fragment.select("script, style, noscript"):
        hidden.decompose()
    return fragment.get_text("\n", strip=True)


def body_blocks(node) -> list[dict]:
    """Keep image positions separately from searchable plain text."""
    fragment = soup_of(str(node))
    for hidden in fragment.select("script, style, noscript"):
        hidden.decompose()
    blocks = []
    for item in fragment.descendants:
        if type(item) is NavigableString:
            text = str(item).strip()
            if text:
                if blocks and blocks[-1]["type"] == "text":
                    blocks[-1]["text"] += "\n" + text
                else:
                    blocks.append({"type": "text", "text": text})
        elif item.name == "img":
            source = next((item.get(key, "").strip() for key in ("data-original", "data-src", "src")
                           if item.get(key, "").strip()), "")
            if source:
                block = {"type": "image", "url": urljoin(BASE_URL, source)}
                if "written_dccon" in item.get("class", []) or urlparse(source).path.endswith("/dccon.php"):
                    block.update(kind="dccon", is_big=dccon_is_big(item))
                blocks.append(block)
    return blocks


def parse_post(html: str, gallery: str, post_id: int, *, public_signals: bool = False) -> dict:
    soup = soup_of(html)
    title = soup.select_one(".gallview_head .title_subject, span.title_subject")
    content = soup.select_one(".write_div")
    if content is None:
        content = soup.find("div", attrs={"style": "overflow:hidden;"})
    if title is None or content is None:
        raise DCInsideError(
            f"글 {post_id}의 본문을 읽을 수 없습니다. 삭제·비공개·접근 제한 또는 페이지 구조 변경을 확인하세요."
        )
    writer = soup.select_one(".gallview_head .gall_writer")
    if writer is None:
        writer = next((node for node in soup.select(".gall_writer")
                       if node.find_parent("table") is None and node.find_parent("li") is None), None)
    nick = soup.select_one(".gallview_head .nickname")
    author = writer.get("data-nick", "") if writer is not None else ""
    if not author and nick is not None:
        author = nick.get("title") or nick.get_text(strip=True)
    date = soup.select_one(".gallview_head .gall_date, .gall_date")
    result = {
        "post_id": post_id,
        "title": title.get_text(" ", strip=True),
        "subject": subject_text(title.parent.select_one(".title_headtext")),
        "author": author or None,
        "user_id": public_user_id(writer),
        "time": (date.get("title") or date.get_text(strip=True)) if date is not None else None,
        "views": number(text_of(soup, ".gallview_head .gall_count")),
        "comment_count": number(text_of(soup, ".gallview_head .gall_comment")),
        "upvotes": number(text_of(soup, f"#recommend_view_up_{post_id}")),
        "downvotes": number(text_of(soup, f"#recommend_view_down_{post_id}")),
        "member_upvotes": number(text_of(soup, f"#recommend_view_up_fix_{post_id}")),
        "content": body_text(content),
        "content_blocks": body_blocks(content),
    }
    if public_signals:
        result["is_guest"] = writer is not None and not result["user_id"] and bool(writer.get("data-ip", "").strip())
        result["dcinside_ai_image"] = content.select_one("img.ai_img, .ai_img img") is not None
        videos = {}
        for video in content.select("video"):
            playback = video.select_one('source[src][type="video/mp4"], source[src][type="video/webm"]')
            source = video.get("src") or (playback["src"] if playback is not None else video.get("data-src"))
            if not source and (fallback := video.select_one("source[src]")) is not None:
                source = fallback["src"]
            if source:
                videos[urljoin(BASE_URL, source)] = None
        result["video_urls"] = list(videos)
    return result


def legacy_comments(html: str, gallery: str, post_id: int) -> list[dict] | None:
    soup = soup_of(html)
    nodes = soup.select("li.comment")
    if not nodes:
        return None
    result = []
    for node in nodes:
        if node.select_one(".comment_dory, .cmtboy") is not None:
            continue
        author_node = node.select_one("a.nick, .nickname, .gall_writer")
        text_node = node.select_one(".txt, .comment_txt")
        if author_node is None or text_node is None:
            raise DCInsideError("기존 형식의 댓글 구조를 읽을 수 없습니다.")
        author = author_node.get("title") or author_node.get_text(" ", strip=True)
        fragment = soup_of(str(text_node))
        for hidden in fragment.select("script, style, noscript"):
            hidden.decompose()
        for image in fragment.select("img"):
            image.replace_with(image.get("alt") or "[이미지 댓글]")
        comment_text = fragment.get_text("\n", strip=True)
        classes = node.get("class", [])
        is_reply = any("reply" in value or "reple" in value for value in classes) or node.get("data-depth", "0") != "0"
        result.append({"author": author or "-", "text": comment_text, "comment_id": None,
                       "parent_comment_id": None, "is_reply": is_reply, "dccons": []})
    return result


def parse_comment_payload(payload: dict, gallery: str, post_id: int, *, resolve_dccon=None,
                          include_user_id=False) -> list[dict]:
    return parse_comments(payload, gallery, post_id, resolve_dccon=resolve_dccon, include_user_id=include_user_id)
