"""Evaluate saved rules and share the same action path between TUI and CLI."""
from collections import OrderedDict
from hashlib import sha256
import time
from dataclasses import dataclass
from functools import cache
from queue import Empty
from urllib.parse import urlsplit

from PIL import Image

from .admin_moderation import _submit_posts, _validate_page
from .ai_action_log import ActionDetails
from .ai_automation import attached_images, banned_icons, icon_labels, read_target
from .ai_photo import PHOTO_FIELDS, finding_for
from .ai_rules import COUNT_FIELDS, FIELDS, TEXT_FIELDS, decide, normalize
from .errors import DCInsideError
from .moderation import (
    BLOCK_DURATIONS, COMMENT_DELETE, REDIRECTS, BlockSubmissionUnknown, _gallery_csrf,
    _is_currently_blocked, _post_block_fields, _request, _submit_block,
)
from .moderation_flair import change_flair, inspect_flair, enabled_control
from .parsing import soup_of


@dataclass
class Match:
    scan: object
    comment: dict | None
    rule: object
    conditions: tuple
    icons: tuple = ()

    def local_reason(self, reason):
        return " · ".join((reason, *self.icons))

    @property
    def label(self):
        post = self.scan.post
        comment = f" · 댓글 #{self.comment['comment_id']}" if self.comment else ""
        return f"#{self.scan.post_id}{comment} · {post['title']}"


def _describe(condition):
    operation = ("미포함" if condition.negate else "포함") if condition.field in TEXT_FIELDS else (
        "아니다" if condition.negate else "이다")
    return f"{FIELDS[condition.field]} {condition.value} {operation}".replace("  ", " ")


def _protected(soup, post_id):
    return soup.select_one(f'tr[data-no="{post_id}"][data-type="icon_notice"], '
                           f'tr[data-no="{post_id}"][data-type="icon_slow"]') is not None


def _has_attachment(post):
    return bool(post.get("video_urls") or any(block["type"] in {"image", "video"} and block.get("kind") != "dccon"
                                              for block in post.get("content_blocks", ())))


def guest_status(post):
    if post.get("user_id"):
        return None if post.get("is_guest") else False
    return True if post.get("is_guest") else None


def low_activity(media, post):
    if media is None or guest_status(post) is not False:
        return None
    counts = media.activity(post["user_id"])
    return None if counts is None else sum(counts) <= 200


class EditWatch:
    """Bounded, single-worker rechecks. Never queue a burst after sleep."""
    delays = (60, 300, 900)

    def __init__(self):
        self.posts = OrderedDict()

    def observe(self, post_id, post, now, *, new=False):
        old = self.posts.get(post_id)
        if old is None and not new:
            return False
        fields = tuple(post.get(k) for k in ("time", "user_id", "is_guest", "title", "subject",
                                              "content", "content_blocks", "video_urls"))
        digest = sha256(repr(fields).encode()).digest()
        start, index, previous = old or (now, 0, None)
        while index < len(self.delays) and now >= start + self.delays[index]:
            index += 1
        if index == len(self.delays):
            self.posts.pop(post_id, None)
        else:
            self.posts[post_id] = (start, index, digest)
            if len(self.posts) > 512:
                self.posts.popitem(last=False)
        return digest != previous

    def due(self, now):
        return min(((start + self.delays[index], pid)
                   for pid, (start, index, _) in self.posts.items()
                   if start + self.delays[index] <= now), default=(0, None))[1]


class RuleRunner:
    def __init__(self, gallery, profile, db, media, manager, emit, stopping, decisions=None):
        self.gallery = gallery
        self.profile = profile
        self.db = db
        self.media = media
        self.manager = manager
        self.emit = emit
        self.stopping = stopping
        self.decisions = decisions
        self.pending = {}
        self.seen_comments = set()
        self.edits = EditWatch()

    def evaluate_post(self, scan, *, comments=False, posts=True):
        post = scan.post
        if self.stopping.is_set():
            return set()

        skip_image = False

        @cache
        def activity_result():
            self.emit("progress", "공개 갤로그 글·댓글 합계 확인 중", post_id=scan.post_id)
            return low_activity(self.media, post)

        @cache
        def classify_once(url):
            try:
                return self.media.classify(post["source_url"], url)
            except (DCInsideError, OSError, ValueError, Image.DecompressionBombWarning, Image.DecompressionBombError):
                return None

        @cache
        def image_result(field):
            nonlocal skip_image
            images = attached_images(post)
            if not images:
                return False
            if self.media is None or scan.protected:
                return None
            eligible = activity_result()
            if eligible is None:
                return None
            if not eligible:
                skip_image = True
                return None
            uncertain = False
            for index, url in enumerate(images, 1):
                if self.stopping.is_set():
                    return None
                self.emit("progress", f"이미지 {index}/{len(images)} 검사 중", post_id=scan.post_id)
                result = finding_for(classify_once(url), field)
                if result is True:
                    return True
                uncertain |= result is None
            return None if uncertain else False

        @cache
        def history(gallery, uid):
            if self.db is None or not uid or gallery == self.gallery:
                return None
            if not self.db.execute("SELECT 1 FROM records WHERE gallery=? LIMIT 1", (gallery,)).fetchone():
                return None
            return bool(self.db.execute("SELECT 1 FROM records WHERE gallery=? AND user_id=? LIMIT 1",
                                        (gallery, uid)).fetchone())

        def evaluate(comment, condition):
            field, value = condition.field, condition.value
            if field in TEXT_FIELDS:
                body = comment["text"] if comment is not None else post["content"]
                sources = {"title": (post["title"],), "content": (body,), "text": (post["title"], body)}
                return any(normalize(value) in normalize(source) for source in sources[field])
            if field == "subject":
                return normalize(post["subject"]) == normalize(value) if post["subject"] else None
            if field == "attachment":
                return _has_attachment(post)
            if field in PHOTO_FIELDS:
                return image_result(field)
            if field == "history":
                return history(value, (comment if comment is not None else post)["user_id"])
            if field == "guest":
                return guest_status(post)
            if field == "activity_le_200":
                return activity_result()
            if field == "guest_image":
                if post.get("user_id") or not attached_images(post):
                    return False
                return True if post.get("is_guest") else None
            if field in COUNT_FIELDS:
                count = post["comment_count"]
                if count is None:
                    return None
                threshold = int(value)
                if field == "comments_min":
                    return count >= threshold
                if field == "comments_max":
                    return count <= threshold
                return count == threshold
            packages = banned_icons(comment)
            return value in packages if value else bool(packages)

        def evaluate_target(comment, scope):
            rule, conditions, unresolved = decide(self.profile.for_scope(scope), lambda item: evaluate(comment, item))
            if rule:
                self.match(Match(scan, comment, rule, conditions))
            elif unresolved:
                author = comment if comment is not None else post
                other = [name for name in unresolved if not (
                    not author.get("user_id") and all(item.field == "history" for rule in self.profile.for_scope(scope)
                                                     if rule.name == name for item in rule.conditions)
                )]
                if skip_image:
                    other = [name for name in other if not any(
                        rule.name == name and len(rule.conditions) == 1 and rule.conditions[0].field in PHOTO_FIELDS
                        for rule in self.profile.for_scope(scope))]
                if other:
                    self.emit("hold", "조건 확인 보류 · " + ", ".join(other), post_id=scan.post_id)

        if posts:
            evaluate_target(None, "post")
        if comments:
            self.emit("progress", f"댓글 {len(scan.comments or ())}개 규칙 확인 중", post_id=scan.post_id)
            found = set()
            for comment in scan.comments or ():
                if self.stopping.is_set():
                    break
                identifier = comment["comment_id"]
                if identifier:
                    found.add(identifier)
                    if identifier not in self.seen_comments:
                        evaluate_target(comment, "comment")
            return found
        return set()

    def process(self, client, post_id, protected, *, posts=True, comments=False, monitor=False):
        purpose = ("본문·댓글" if posts else "댓글 변경") if comments else (
            "수정 확인" if not posts else "새 글" if monitor else "본문")
        self.emit("progress", f"{purpose} 조회 중", post_id=post_id)
        try:
            scan = read_target(client, self.gallery, post_id, protected, check_comments=comments)
            if scan.error:
                self.emit("hold", scan.error, post_id=post_id)
            if scan.post is None:
                self.edits.posts.pop(post_id, None)
                return False, set()
            if monitor and not protected:
                changed = self.edits.observe(post_id, scan.post, time.monotonic(), new=posts)
                if not posts and changed:
                    posts = True
                    key = f"{post_id}:post"
                    if self.pending.pop(key, None):
                        self.emit("decision", "글 수정으로 이전 승인 요청 취소", post_id=post_id, approval_id=key)
                    self.emit("progress", "수정된 글 재검사 중", post_id=post_id)
                if not posts and not comments:
                    return True, set()
            self.emit("progress", "게시글 규칙 확인 중" if posts else "댓글 규칙 확인 중", post_id=post_id)
            seen = self.evaluate_post(scan, comments=comments, posts=posts)
            self.emit("scanned", "검사 완료", post_id=post_id, comments=len(seen), post_scan=posts)
            return not scan.error, seen
        finally:
            self.emit("progress", "", post_id=post_id)

    def match(self, match):
        scan, comment, rule = match.scan, match.comment, match.rule
        detail = ", ".join(_describe(condition) for condition in match.conditions)
        icon_conditions = [c.value for c in match.conditions if c.field == "dccon" and not c.negate]
        if comment and icon_conditions:
            packages = set(icon_conditions) if "" not in icon_conditions else set()
            match.icons = icon_labels(comment, packages, getattr(self.media, "client", None), scan.post["source_url"])
            if match.icons:
                extra = [_describe(c) for c in match.conditions if c.field != "dccon" or c.negate]
                detail = " · ".join([f"댓글 #{comment['comment_id']}", " ".join(match.icons), *extra])
        actions = ", ".join(action.describe() for action in rule.actions)
        if rule.mode == "notify":
            actions = "알림만"
        if scan.protected:
            actions += " · 공지·고정글 처리 보류"
        fields = {"post_id": scan.post_id, "url": scan.post["source_url"], "rule": rule.name,
                  "title": scan.post["title"], "comment_id": comment["comment_id"] if comment else None,
                  "conditions": detail, "actions": actions, "mode": rule.mode, "toast_enabled": rule.toast}
        if match.icons:
            fields["dccons"] = list(match.icons)
        self.emit("match", f"{rule.name} · {detail} · {actions}", **fields)
        if rule.mode == "approval" and not scan.protected:
            key = f"{scan.post_id}:{fields['comment_id'] or 'post'}"
            if self.decisions is not None and self.manager is not None:
                kind = "review_comment" if comment else "review_post"
                if self.manager.log.previous(scan.post_id, kind, int(comment["comment_id"]) if comment else 0):
                    return
                self.pending[key] = match
            self.emit("approval", "승인 필요", approval_id=key, actionable=self.manager is not None and
                      self.decisions is not None, **fields)
        if self.manager is not None and rule.mode == "immediate" and not scan.protected:
            self.emit("progress", "관리 조치 확인 중", post_id=scan.post_id)
            self.apply(match)

    def poll_decisions(self):
        if self.decisions is None:
            return
        while not self.stopping.is_set():
            try:
                key, approved = self.decisions.get_nowait()
            except Empty:
                return
            match = self.pending.pop(key, None)
            if match is not None:
                cid = int(match.comment["comment_id"]) if match.comment else 0
                kind = "review_comment" if cid else "review_post"
                post = match.scan.post
                target = match.comment or post
                details = ActionDetails(post["title"], post["source_url"], target["user_id"],
                                        target.get("author"), match.local_reason(match.rule.name), None, "none")
                log = self.manager.log
                if log.claim(match.scan.post_id, kind, {cid: details}):
                    decision = "사용자 승인" if approved else "사용자 거절"
                    log.record(match.scan.post_id, kind, (cid,), "confirmed", decision)
                    if approved:
                        self.apply(match)
                    self.emit("decision", decision, post_id=match.scan.post_id, approval_id=key)

    def apply(self, match):
        if self.stopping.is_set():
            return
        try:
            self._apply(match)
        except DCInsideError as exc:
            self.emit("hold", str(exc), post_id=match.scan.post_id, url=match.scan.post["source_url"])

    def _apply(self, match):
        manager = self.manager
        scanned = match.scan.post
        post_id = match.scan.post_id
        with manager.lock:
            page, soup, post = manager.live_page(post_id, require_manager_template=False)
            if _protected(soup, post_id) or not scanned["time"] or any(
                post[field] != scanned[field] for field in ("time", "title", "content", "subject", "user_id")
            ) or attached_images(post) != attached_images(scanned):
                raise DCInsideError("공지·고정글이거나 검사 시점과 작성자·본문·첨부가 달라 조치를 보류합니다.")
            if (any(item.field in COUNT_FIELDS for item in match.rule.conditions)
                and post["comment_count"] != scanned["comment_count"]):
                raise DCInsideError("검사 시점과 댓글 수가 달라 조치를 보류합니다.")
            if any(item.field == "guest" and guest_status(post) is not (not item.negate)
                   for item in match.conditions):
                raise DCInsideError("유동 여부를 재확인할 수 없어 조치를 보류합니다.")
            expected = {not item.negate for item in match.conditions if item.field == "activity_le_200"}
            if any(item.field in PHOTO_FIELDS for item in match.conditions):
                expected.add(True)
            if expected and expected != {low_activity(self.media, post)}:
                raise DCInsideError("글댓합 조건을 재확인할 수 없어 조치를 보류합니다.")
            comment = match.comment
            cid = int(comment["comment_id"]) if comment else None
            if comment:
                live = manager.client.comments_on_page(self.gallery, post_id, page, post["comment_count"],
                                                       resolve_dccons=False, strict=True)
                if not any(row["comment_id"] == comment["comment_id"]
                           and all(row.get(field) == comment.get(field) for field in ("user_id", "author", "text", "dccons"))
                           for row in live):
                    raise DCInsideError("댓글이 수정되었거나 사라져 조치를 보류합니다.")
            identity = comment if comment else post
            uid = identity["user_id"]
            manager.notify_rule = match.rule.toast
            guest_image = any(item.field == "guest_image" and not item.negate for item in match.conditions)
            block = next((item for item in match.rule.actions if item.kind == "block"), None)
            if guest_image:
                writer = soup.select_one(".gallview_head .gall_writer")
                if (comment or uid or not post.get("is_guest") or not attached_images(post)
                        or writer is None or not writer.get("data-ip", "").strip()
                        or writer.get("data-uid", "").strip()):
                    raise DCInsideError("유동 작성자와 본문 이미지를 재확인할 수 없어 보류합니다.")
                if block:
                    delete = any(item.kind == "delete" for item in match.rule.actions)
                    self.block_guest_image(match, page, soup, block, delete)
                    if delete:
                        return
            for action in sorted(match.rule.actions, key=lambda item: item.kind == "delete"):
                if guest_image and action.kind == "block":
                    continue
                if self.stopping.is_set():
                    return
                try:
                    self.apply_action(match, action, page, soup, uid, identity.get("author"), cid)
                except BlockSubmissionUnknown:
                    raise
                except DCInsideError as exc:
                    self.emit("hold", str(exc), post_id=post_id, url=page.url)

    def block_guest_image(self, match, page, soup, block, delete):
        manager = self.manager
        post_id = match.scan.post_id
        if soup.select_one("#minor_block_pop-tmpl") is None:
            raise DCInsideError("대상 글의 차단 메뉴를 확인하지 못했습니다.")
        fields = _post_block_fields(self.gallery, _gallery_csrf(manager.session), post_id,
                                    block.value, block.reason, include_ip=True, delete=delete)
        details = ActionDetails(match.scan.post["title"], page.url, None, match.scan.post.get("author"),
                                block.reason, None, "requested")

        def submit(_ids):
            _submit_block(manager.session, page.url, fields, from_post=True)
            return "IP " + block.describe() + (" 및 글 삭제" if delete else "")

        manager.write(post_id, "block_post", {0: details}, submit)

    def apply_action(self, match, action, page, soup, uid, author, cid):
        manager = self.manager
        session = manager.session
        post_id = match.scan.post_id
        kind = action.kind + ("_comment" if cid else "_post")
        if manager.log.previous(post_id, kind, cid or 0) or (
            action.kind == "delete" and manager.log.previous(post_id, "comment" if cid else "post", cid or 0)
        ):
            return
        details = ActionDetails(match.scan.post["title"], page.url, uid, author,
                                match.local_reason(action.reason or match.rule.name), None, "none")
        if action.kind == "block":
            if not uid:
                raise DCInsideError("공개 식별 코드가 없어 작성자 차단을 건너뜁니다.")
            if soup.select_one("#minor_block_pop-tmpl") is None:
                raise DCInsideError("대상 글의 차단 메뉴를 확인하지 못했습니다.")
            if _is_currently_blocked(session, self.gallery, uid):
                raise DCInsideError("이미 차단 중인 계정의 기존 차단을 유지합니다.")
            fields = _post_block_fields(self.gallery, _gallery_csrf(session), cid or post_id,
                                        action.value, action.reason, delete=False)
            if cid:
                fields["parent"] = post_id

            def send(_ids):
                _submit_block(session, page.url, fields, from_post=True)
                return action.describe()
        elif action.kind == "flair":
            before = inspect_flair(session, self.gallery, post_id)
            if before.title != match.scan.post["title"] or before.subject != match.scan.post["subject"]:
                raise DCInsideError("대상 글의 제목 또는 말머리가 변경되어 보류합니다.")
            option = before.option(action.value)
            if before.subject == option.label:
                return
            if option.clears_recommendation and match.rule.mode == "immediate":
                raise DCInsideError("개념글 해제 가능성이 있는 말머리는 승인 규칙으로 적용하세요.")

            def send(_ids):
                return change_flair(session, self.gallery, post_id, before, option, stopping=self.stopping)
        elif cid:
            if soup.select_one("#minor_manager_commment_del_btn-tmpl") is None:
                raise DCInsideError("댓글 삭제 메뉴를 확인하지 못했습니다.")

            def send(_ids):
                return delete_comment(manager, page, post_id, cid)
        else:
            url = "https://gall.dcinside.com/mgallery/board/lists/"
            query = {"id": self.gallery}
            listing = _request(session, "GET", url, params=query, context="게시글 삭제 권한 조회")
            _validate_page(listing, url, query)
            list_soup = soup_of(listing.text)
            if _protected(list_soup, post_id) or not any(
                enabled_control(node) and node["onclick"].strip().rstrip(";") in {"del_list()", "return del_list()"}
                for node in list_soup.select("[onclick]")
            ):
                raise DCInsideError("게시글 삭제 메뉴를 확인하지 못했습니다.")

            def send(_ids):
                _submit_posts(session, self.gallery, (post_id,), "minor", delete=True)
                return "게시글 삭제"
        manager.write(post_id, kind, {cid or 0: details}, send)


def delete_comment(manager, page, post_id, cid):
    session = manager.session
    csrf = _gallery_csrf(session)
    try:
        response = _request(session, "POST", COMMENT_DELETE, delete_comment=True,
                            headers={"Referer": page.url, "Origin": "https://gall.dcinside.com",
                                     "X-Requested-With": "XMLHttpRequest"},
                            data={"ci_t": csrf, "id": manager.gallery, "_GALLTYPE_": "M",
                                  "pno": post_id, "cmt_nos[]": (cid,)}, context="댓글 삭제")
        result = response.json().get("result") if response.status_code not in REDIRECTS else None
    except (DCInsideError, ValueError, AttributeError):
        result = None
    if result in (False, "fail", "failed", "error", "false"):
        raise DCInsideError("서버가 댓글 삭제를 거절했습니다.")
    try:
        after, _, post = manager.live_page(post_id, require_manager_template=False)
        comments = manager.client.comments_on_page(manager.gallery, post_id, after, post["comment_count"],
                                                   resolve_dccons=False, strict=True)
    except DCInsideError:
        comments = None
    if comments is None or any(row["comment_id"] == str(cid) for row in comments):
        raise BlockSubmissionUnknown("댓글 삭제 반영 여부를 확인할 수 없습니다.")
    return "댓글 삭제 확인"
