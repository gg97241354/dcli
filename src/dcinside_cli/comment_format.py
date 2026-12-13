"""Public comment metadata, ad exclusion, and textual DCcon labels."""

from urllib.parse import parse_qs, urlparse
import re

from bs4 import BeautifulSoup

from .errors import DCInsideError


def identifier(value):
    value = str(value or "")
    return value if value.isdigit() and int(value) > 0 else None


def is_comment_ad(item):
    if str(item.get("nicktype", "")).upper() == "COMMENT_BOY":
        return True
    return identifier(item.get("no")) is None and any(
        marker in str(item.get("memo", "")) + str(item.get("gallog_icon", ""))
        for marker in ("comment_dory", "cmtboy")
    )


def comment_author(comment):
    return ("ㄴ " if comment.get("is_reply") else "") + comment["author"]


def dccon_label(info):
    return f"({info.get('package_name') or '디시콘'}/{info.get('name') or info.get('id') or info.get('code') or '식별불가'})"


def dccon_is_big(node):
    return 'bigdccon' in node.get('class', []) or node.find_parent(class_='bigdccon_wrap') is not None


def parse_comments(payload, gallery, post_id, *, resolve_dccon=None, include_user_id=False):
    if "comments" not in payload:
        raise DCInsideError("댓글 응답 구조를 읽을 수 없습니다.")
    raw = payload["comments"]
    if raw is not None and not isinstance(raw, list):
        raise DCInsideError("댓글 응답의 comments 형식이 올바르지 않습니다.")
    normalized, metadata = [], []
    for item in raw or []:
        if not isinstance(item, dict):
            raise DCInsideError("댓글 항목 형식이 올바르지 않습니다.")
        if is_comment_ad(item):
            continue
        if not isinstance(item.get("name"), str) or not isinstance(item.get("memo"), str):
            raise DCInsideError("댓글의 작성자 또는 본문 형식이 올바르지 않습니다.")
        fragment = BeautifulSoup(item["memo"], "lxml")
        icons = []
        for node in fragment.select("img.written_dccon, video.written_dccon"):
            source = node.get("src") or node.get("data-src") or ""
            if not source and node.find("source"):
                source = node.find("source").get("src", "")
            try:
                code = parse_qs(urlparse(source).query).get("no", [None])[0]
            except ValueError:
                code = None
            if code and not re.fullmatch(r"[A-Za-z0-9_-]{1,2048}", code):
                code = None
            resolved = resolve_dccon(code) if code and resolve_dccon else None
            alt = node.get("conalt") or node.get("con_alt") or node.get("alt") or node.get("title")
            if alt in ("디시콘", "이미지", "dccon"):
                alt = None
            info = {
                "package_name": (resolved or {}).get("package_name") or node.get("data-package-name"),
                "name": (resolved or {}).get("name") or alt,
                "id": (resolved or {}).get("id") or identifier(node.get("detail") or node.get("detail_idx")),
                "package_id": (resolved or {}).get("package_id") or identifier(node.get("package_idx")),
                "code": code,
                "url": source,
                "is_big": dccon_is_big(node),
            }
            icons.append(info)
            node.replace_with(dccon_label(info))
        normalized.append({**item, "memo": str(fragment)})
        metadata.append(icons)
    result = []
    for item, icons in zip(normalized, metadata):
        fragment = BeautifulSoup(item["memo"], "lxml")
        for hidden in fragment.select("script, style, noscript"):
            hidden.decompose()
        for image in fragment.select("img"):
            image.replace_with(image.get("alt") or "[이미지 댓글]")
        author = item["name"]
        text = fragment.get_text("\n", strip=True)
        parent = identifier(item.get("c_no"))
        try:
            depth = int(item.get("depth") or 0)
        except (TypeError, ValueError):
            depth = 0
        comment = {"author": author, "text": text, "comment_id": identifier(item.get("no")),
                   "parent_comment_id": parent, "is_reply": depth > 0 or parent is not None, "dccons": icons,
                   "is_double_dccon": len(icons) == 2}
        if include_user_id:
            uid = item.get("user_id")
            comment["user_id"] = uid if isinstance(uid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,20}", uid) else None
        result.append(comment)
    return result
