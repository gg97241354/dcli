"""Verify and submit moderation requests already approved by the MCP host."""
from contextlib import closing
from dataclasses import asdict
from hashlib import sha256
import json
import os
import sqlite3
from urllib.parse import parse_qs, urljoin, urlsplit

import requests

from . import admin_moderation as moderation
from .client import USER_AGENT
from .errors import DCInsideError
from .moderation import (
    BLOCK_DURATIONS, BUMP_ROUTES, BlockSubmissionUnknown, _block_batches, _block_search_params,
    _cached_login, _check_block_permission, _gallery_csrf, _is_currently_blocked, _login,
    _management_page, _post_block_fields, _read_block_rows, _submit_block, validate_block_reason,
)
from .moderation_flair import change_flair, enabled_control, inspect_flair
from .parsing import parse_post, soup_of
from .review_db import default_db_path

USER_ID = {"type": "string", "pattern": r"^[A-Za-z0-9_-]{1,20}$"}
GALLERY_TYPE = {"type": "string", "enum": list(BUMP_ROUTES), "default": "minor"}
JUSTIFICATION = {"type": "string", "maxLength": 600}
REQUEST_ID = {"type": "string", "pattern": r"^[a-fA-F0-9]{8}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{12}$"}
REASON = {"type": "string", "maxLength": 20}
DURATION = {"type": "string", "enum": list(BLOCK_DURATIONS)}
FLAG = {"type": "boolean", "default": False}


TAB_READS = {"moderation_list_posts": "list", "moderation_read_post": "post", "moderation_read_comments": "comments"}


def admin_tools(tool, gallery, post, limit):
    def write(description, required, **properties):
        return tool(description + " Requires Codex approval for each call. Reuse request_id to check the same "
                    "request after a client timeout.", ["gallery", "request_id", "justification", *required],
                    write=True, gallery=gallery, request_id=REQUEST_ID, justification=JUSTIFICATION, **properties)

    def array(item):
        return {"type": "array", "items": item, "minItems": 1,
                "maxItems": moderation.MAX_BATCH_ACCOUNTS, "uniqueItems": True}

    return {
        "moderation_list_posts": tool("List one private minor-gallery manager tab page. Keep results private.",
                                      ["gallery"], gallery=gallery,
                                      page={"type":"integer", "minimum":1, "maximum":50000, "default":1}),
        "moderation_read_post": tool("Read one private manager tab post. Keep results private.",
                                     ["gallery","post_id"], gallery=gallery, post_id=post),
        "moderation_read_comments": tool("Read private manager tab comments. Keep results private. Use next_offset for more.",
                                         ["gallery","post_id"], gallery=gallery, post_id=post, limit=limit,
                                         offset={"type":"integer", "minimum":0, "maximum":1000000, "default":0}),
        "moderation_access": tool("Check saved-account access to a gallery's management area.",
                                  ["gallery"], gallery=gallery, gallery_type=GALLERY_TYPE),
        "moderation_lookup": tool("Read private block records for one exact account ID or nickname. "
                                  "Keep results private.", ["gallery"], gallery=gallery, gallery_type=GALLERY_TYPE,
                                  user_id=USER_ID, nickname={"type": "string", "maxLength": 60}, limit=limit,
                                  page={"type": "integer", "minimum": 1, "maximum": 1000, "default": 1}),
        "moderation_flairs": tool("Read permitted flair choices for a minor gallery post.", ["gallery", "post_id"],
                                  gallery=gallery, post_id=post),
        "moderation_status": tool("Read the local outcome of a previous MCP moderation request.",
                                  ["gallery", "request_id"], gallery=gallery, request_id=REQUEST_ID),
        "moderation_bump_posts": write("Bump one or more posts.", ["post_ids"],
                                       post_ids=array(post), gallery_type=GALLERY_TYPE),
        "moderation_delete_posts": write("Delete one or more posts.", ["post_ids"],
                                         post_ids=array(post), gallery_type=GALLERY_TYPE),
        "moderation_change_flair": write("Change a minor gallery post's flair by its exact label.",
                                         ["post_id", "flair"], post_id=post, flair={"type": "string", "maxLength": 120}),
        "moderation_block_accounts": write("Directly block one or more exact account IDs in a minor gallery. "
                                           "Provide in-gallery evidence posts by the affected authors.",
                                           ["user_ids", "evidence_post_ids", "duration", "reason"],
                                           user_ids=array(USER_ID), evidence_post_ids=array(post), duration=DURATION,
                                           reason=REASON),
        "moderation_block_post_author": write("Block the author of a minor gallery post. "
                                              "Supply their exact account ID, or set include_ip for a guest. "
                                              "May also delete that post.", ["post_id", "duration", "reason"],
                                              post_id=post, user_id=USER_ID, duration=DURATION, reason=REASON,
                                              include_ip=FLAG, delete=FLAG),
        "moderation_delete_comment": write("Delete one comment by its exact number in a minor gallery.",
                                           ["post_id", "comment_id"], post_id=post, comment_id=post),
        "moderation_block_comment_author": write("Block the exact account that authored a minor gallery comment. "
                                                 "May also delete that comment.",
                                                 ["post_id", "comment_id", "user_id", "duration", "reason"],
                                                 post_id=post, comment_id=post, user_id=USER_ID, duration=DURATION,
                                                 reason=REASON, delete=FLAG),
    }


class AdminTools:
    def call(self, name, args):
        if name == "moderation_status":
            path = self.journal_path()
            if not path.is_file():
                return {"status": "not_found"}
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
                return self.status(db, args["gallery"], args["request_id"].lower())
        if name in TAB_READS or name in {"moderation_access", "moderation_lookup", "moderation_flairs"}:
            with closing(self.session()) as session:
                return self.read(session, name, args)
        return self.write(name, args)

    @staticmethod
    def journal_path():
        return default_db_path().with_name("mcp-moderation.sqlite3")

    @staticmethod
    def status(db, gallery, request_id):
        row = db.execute("SELECT result FROM requests WHERE gallery=? AND request_id=?",
                         (gallery, request_id)).fetchone()
        return json.loads(row[0]) if row else {"status": "not_found"}

    @staticmethod
    def session():
        _, saved = _cached_login(None, silent=True)
        session = requests.Session()
        session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ko-KR"})
        try:
            _login(session, saved.credentials)
        except BaseException:
            session.close()
            raise
        return session

    @staticmethod
    def read(session, name, args):
        gallery = args["gallery"]
        gallery_type = args.get("gallery_type", "minor")
        if name in TAB_READS:
            from .manager_tab import read
            result = read(session, TAB_READS[name], gallery, page=args.get("page", 1), post_id=args.get("post_id"))
            if name == "moderation_read_post":
                return result
            if name == "moderation_list_posts":
                return {"page": args.get("page", 1), "items": result}
            start = args.get("offset", 0)
            end = start + args.get("limit", 30)
            return {"items": result[start:end], "total": len(result), "next_offset": end if end < len(result) else None}
        if name == "moderation_access":
            moderation.verify_management_access(session, gallery, gallery_type)
            return {"gallery": gallery, "management_access": True}
        if name == "moderation_flairs":
            return asdict(inspect_flair(session, gallery, args["post_id"]))
        user_id, nickname = args.get("user_id"), args.get("nickname")
        if (user_id is None) == (nickname is None):
            raise ValueError("식별 코드 또는 닉네임 중 하나를 지정하세요.")
        route = BUMP_ROUTES[gallery_type][0]
        url = f"https://gall.dcinside.com/{route}/management/block"
        nickname = nickname.strip() if nickname is not None else None
        params = _block_search_params(gallery, user_id, nickname)
        number = args["page"]
        if number > 1:
            params["page"] = number
        page = _management_page(session, params, url=url)
        rows = _read_block_rows(page.text, user_id, nickname)
        next_pages = set()
        for link in soup_of(page.text).select(".bottom_paging_box a[href], .bottom_paging_wrap a[href]"):
            target = urlsplit(urljoin(page.url, link["href"]))
            if target[:3] != urlsplit(url)[:3]:
                continue
            value = parse_qs(target.query).get("page", [""])[0]
            if value.isascii() and value.isdecimal() and len(value) <= 4 and number < int(value) <= 1000:
                next_pages.add(int(value))
        return {"items": rows[:args["limit"]], "page": number, "next_page": min(next_pages, default=None),
                "page_truncated": len(rows) > args["limit"]}

    def write(self, name, args):
        gallery, request_id = args["gallery"], args["request_id"].lower()
        args = {**args, "request_id": request_id}
        request = {"operation": name, **args}
        serialized = json.dumps(request, ensure_ascii=False, sort_keys=True)
        path = self.journal_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=5)) as db:
            with db:
                db.execute("""CREATE TABLE IF NOT EXISTS requests (
                    gallery TEXT NOT NULL, request_id TEXT PRIMARY KEY, request TEXT NOT NULL,
                    result TEXT NOT NULL, updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
                inserted = db.execute("INSERT OR IGNORE INTO requests(gallery,request_id,request,result) VALUES(?,?,?,?)",
                                      (gallery, request_id, serialized, json.dumps({
                                          "status": "pending_or_unknown", "request_id": request_id,
                                          "message": "처리 중이거나 결과가 기록되지 않았습니다. 중복 제출하지 마세요.",
                                      }))).rowcount
            if not inserted:
                row = db.execute("SELECT request FROM requests WHERE request_id=?", (request_id,)).fetchone()
                if row[0] != serialized:
                    raise DCInsideError("같은 request_id를 다른 관리 요청에 사용할 수 없습니다.")
                return self.status(db, gallery, request_id)
            result = {"request_id": request_id, **self.process(name, args)}
            with db:
                db.execute("UPDATE requests SET result=?,updated=CURRENT_TIMESTAMP WHERE request_id=?",
                           (json.dumps(result, ensure_ascii=False), request_id))
            return result

    def process(self, name, args):
        try:
            session = self.session()
        except DCInsideError as exc:
            return {"status": "not_submitted", "message": str(exc)}
        with closing(session):
            try:
                submit = self.prepare(session, name, args)
            except DCInsideError as exc:
                return {"status": "not_submitted", "message": str(exc)}
            if submit is None:
                return {"status": "no_change", "message": "대상이 이미 요청한 상태입니다."}
            try:
                return submit()
            except BlockSubmissionUnknown as exc:
                return {"status": "unknown", "message": str(exc)}
            except DCInsideError as exc:
                return {"status": "failed", "message": str(exc)}

    def prepare(self, session, name, args):
        from .ai_automation import Manager

        gallery = args["gallery"]
        gallery_type = args.get("gallery_type", "minor")
        moderation.verify_management_access(session, gallery, gallery_type)
        post_id = args.get("post_id")
        manager = Manager(session, gallery, None)

        def result(value):
            state = "unknown" if value.unknown else "partial_or_failed" if (
                value.error or value.unsent or value.invalid) else "confirmed" if value.confirmed else "no_change"
            return {"status": state, **asdict(value)}

        def get_post(pid):
            target, page = moderation.read_target_page(session, gallery, pid, gallery_type)
            post = parse_post(page.text, gallery, pid, public_signals=True)
            if not post["time"] or (post["title"], post["user_id"]) != (target.title, target.user_id):
                raise DCInsideError("게시글과 작성자를 확인하지 못했습니다.")
            fingerprint = sha256(json.dumps(
                [post[field] for field in ("time", "title", "subject", "user_id", "content", "content_blocks", "video_urls")], ensure_ascii=False,
                sort_keys=True).encode("utf-8")).hexdigest()
            return target, fingerprint

        def verify(snapshot):
            if get_post(snapshot[0].post_id) != snapshot:
                raise DCInsideError("대상 확인 이후 게시글을 동일하게 확인할 수 없어 제출을 보류합니다.")

        def batch_write(run, **options):
            return result(run(session, gallery, progress=lambda _: None, cancel=None, **options))

        if name in {"moderation_bump_posts", "moderation_delete_posts"}:
            ids = args["post_ids"]
            posts = [get_post(pid) for pid in ids]
            delete = name == "moderation_delete_posts"
            if not delete and any(target.protected for target, _ in posts):
                raise DCInsideError("공지 또는 고정글은 끌올할 수 없습니다.")
            if delete and len(ids) > 1 and any(target.single_delete for target, _ in posts):
                raise DCInsideError("공지 또는 개념글은 한 건씩 삭제할 수 있습니다.")

            def submit():
                moderation.verify_management_access(session, gallery, gallery_type)
                for post in posts:
                    verify(post)
                moderation._submit_posts(session, gallery, ids, gallery_type, delete=delete)
                return result(moderation.ModerationResult(tuple(map(str, ids))))

            return submit

        if name == "moderation_change_flair":
            before = inspect_flair(session, gallery, post_id)
            option = before.option(args["flair"])
            if option.label == before.subject:
                return None
            post = get_post(post_id)

            def submit():
                verify(post)
                return {"status": "confirmed", "message": change_flair(session, gallery, post_id, before, option)}

            return submit

        if name == "moderation_block_accounts":
            _block_batches(tuple(args["user_ids"]))
            reason = validate_block_reason(args["reason"])
            page = _management_page(session, {"id": gallery})
            _check_block_permission(session, page, gallery)
            posts = [get_post(pid) for pid in args["evidence_post_ids"]]
            if set(args["user_ids"]) != {target.user_id for target, _ in posts}:
                raise DCInsideError("대상 식별 코드와 근거 글들의 작성자가 정확히 일치해야 합니다.")

            def submit():
                for post in posts:
                    verify(post)
                return batch_write(moderation.block_targets, targets=[(uid, None) for uid in args["user_ids"]],
                                   duration=args["duration"], reason=reason, exclude_blocked=True)

            return submit

        if name == "moderation_block_post_author":
            reason = validate_block_reason(args["reason"])
            uid = args.get("user_id")
            snapshot = get_post(post_id)
            target, _ = snapshot
            if uid != target.user_id or (uid is None and (not args["include_ip"] or not target.anonymous)):
                raise DCInsideError("대상 작성자의 식별 코드 또는 유동 IP 차단 조건을 확인하지 못했습니다.")
            def submit():
                verify(snapshot)
                return batch_write(moderation.block_targets, targets=[(uid, post_id)], duration=args["duration"],
                                   reason=reason, method="latest-post", exclude_blocked=True,
                                   include_ip=args["include_ip"], delete=args["delete"])

            return submit

        return self.prepare_comment(manager, name, args)

    @staticmethod
    def prepare_comment(manager, name, args):
        from .ai_rule_runner import delete_comment

        post_id, comment_id = args["post_id"], args["comment_id"]
        deleting = name == "moderation_delete_comment"
        controls = ["#minor_manager_commment_del_btn-tmpl"] if deleting else ["#minor_block_pop-tmpl"]
        if not deleting and args["delete"]:
            controls.append("#minor_manager_commment_del_btn-tmpl")
        uid = args.get("user_id")
        reason = None if deleting else validate_block_reason(args["reason"])

        def current():
            page, soup, post = manager.live_page(post_id, require_manager_template=False)
            for control in controls:
                node = soup.select_one(control)
                if node is None or not enabled_control(node):
                    raise DCInsideError("댓글 관리 메뉴를 확인하지 못했습니다.")
            rows = manager.client.comments_on_page(manager.gallery, post_id, page, post["comment_count"],
                                                   resolve_dccons=False, strict=True)
            matches = [row for row in rows if row["comment_id"] == str(comment_id)]
            if len(matches) != 1 or (not deleting and matches[0]["user_id"] != uid):
                raise DCInsideError("댓글 번호와 작성자를 확인하지 못했습니다.")
            return page, post, matches[0]

        _, post, comment = current()

        def submit():
            page, live, row = current()
            fields = ("time", "title", "content", "user_id", "subject", "content_blocks")
            if not post["time"] or any(live[field] != post[field] for field in fields) or row != comment:
                raise DCInsideError("대상 확인 이후 게시글 또는 댓글이 달라져 제출을 보류합니다.")
            if deleting:
                message = delete_comment(manager, page, post_id, comment_id)
            elif _is_currently_blocked(manager.session, manager.gallery, uid):
                return {"status": "no_change", "message": "이미 차단 중인 계정입니다."}
            else:
                fields = _post_block_fields(manager.gallery, _gallery_csrf(manager.session), comment_id,
                                            args["duration"], reason, delete=args["delete"])
                fields["parent"] = post_id
                _submit_block(manager.session, page.url, fields, from_post=True)
                message = "댓글 작성자 차단 성공 응답"
            return {"status": "confirmed", "message": message}

        return submit
