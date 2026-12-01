from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import unicodedata
from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

from . import __version__
from .client import Client, validate_gallery
from .errors import DCInsideError
from .comment_format import comment_author
from .parsing import author_label
from .review_db import MAX_REVIEW_POSTS, ReviewSettings, ReviewSettingsStore, ReviewStore


def positive_int(value: str) -> int:
    try:
        result = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("1 이상의 정수여야 합니다.") from exc
    if result < 1:
        raise argparse.ArgumentTypeError("1 이상의 정수여야 합니다.")
    return result


def review_count(value: str) -> int:
    result = positive_int(value)
    if result > MAX_REVIEW_POSTS:
        raise argparse.ArgumentTypeError(f"{MAX_REVIEW_POSTS} 이하의 정수여야 합니다.")
    return result


def watch_interval(value: str) -> int:
    return positive_int(value)


def nonempty(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("검색어는 비어 있을 수 없습니다.")
    return value


def identifier(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("식별 코드는 비어 있을 수 없습니다.")
    return value.strip()


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dcinside", description="디시인사이드 공개 글·댓글 읽기와 제목·본문·작성자·댓글 내용 검색")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command")
    for name, description in [
        ("list", "갤러리 글 목록 조회"), ("post", "게시글 본문 조회"),
        ("comments", "댓글 조회"), ("search", "제목·제목+내용·닉네임·식별 코드·댓글 내용 검색"),
        ("ui", "클릭·입력 가능한 대화형 터미널 UI"),
    ]:
        command = subparsers.add_parser(name, help=description, description=description)
        if name == "ui":
            command.add_argument("gallery", nargs="?", default="programming", metavar="갤러리", help="시작 갤러리 (기본: programming)")
        else:
            command.add_argument("gallery", metavar="갤러리", help="programming 같은 갤러리 코드")
            command.add_argument("--json", action="store_true", help="자동화용 JSON으로 출력")
        if name in {"list", "search", "ui"}:
            command.add_argument("--start-page", "--start", type=positive_int, default=1, metavar="N", help="시작 페이지 (기본: 1)")
            command.add_argument("--end-page", "--end", type=positive_int, default=1, metavar="N", help="끝 페이지, 포함 (기본: 1)")
            command.add_argument("--sort", choices=("site", "newest"), default="site", help="site: 웹사이트 순서, newest: 글번호 내림차순 (기본: site)")
        else:
            command.add_argument("post_id", type=positive_int, metavar="글번호")
        if name in {"search", "ui"}:
            group = command.add_mutually_exclusive_group(required=name == "search")
            group.add_argument("--title", type=nonempty, metavar="검색어", help="대소문자를 구분하지 않는 제목 부분 일치")
            group.add_argument("--title-content", type=nonempty, metavar="검색어", help="제목 또는 본문 내용에 포함")
            group.add_argument("--nickname", type=nonempty, metavar="검색어", help="작성자 닉네임에 포함")
            group.add_argument("--user-id", type=nonempty, metavar="아이디", help="공개 계정 식별 코드에 포함")
            group.add_argument("--comment", "--comment-content", type=nonempty, metavar="검색어", help="댓글 내용에 포함된 글 찾기")
    review = subparsers.add_parser("review", help="공개 글의 고닉 식별 코드를 로컬에서 관리")
    review_actions = review.add_subparsers(dest="review_action", required=True)
    for action, description in [
        ("update", "설정 수를 상한으로 최근 글의 고닉 식별 코드를 로컬 DB에 갱신"),
        ("list", "갤러리에 저장된 글번호와 고닉 식별 코드 조회"),
        ("user", "갤러리 안에서 고닉 식별 코드로 글번호 조회"),
        ("settings", "review 수집 상한 설정 조회·변경"),
        ("compare", "저장된 갤러리 식별 코드와 다른 갤러리 최근 글 대조"),
        ("watch", "다른 갤러리의 새 글을 감시해 저장된 식별 코드와 대조"),
    ]:
        command = review_actions.add_parser(action, help=description, description=description)
        if action == "settings":
            command.add_argument("--max-posts", type=review_count, metavar="N", help=f"수집 상한 (1~{MAX_REVIEW_POSTS}; 성공 보장 아님)")
            command.add_argument("--json", action="store_true", help="설정을 JSON으로 출력")
            continue
        if action == "compare":
            command.add_argument("source_gallery", metavar="갤러리1", help="로컬 목록을 가진 갤러리 코드")
            command.add_argument("target_gallery", metavar="갤러리2", help="최근 글을 조회할 갤러리 코드")
            command.add_argument("--count", type=review_count, metavar="N", help="갤러리2에서 확인할 최근 글 수 (기본: 설정값)")
            command.add_argument("--db", metavar="경로", help="로컬 SQLite 파일 경로")
            command.add_argument("--json", action="store_true", help="JSON으로 출력")
            continue
        if action == "watch":
            command.add_argument("source_gallery", metavar="갤러리1", help="로컬 식별 코드 목록을 가진 갤러리")
            command.add_argument("target_gallery", metavar="갤러리2", help="새 글을 감시할 갤러리")
            command.add_argument("--interval", type=watch_interval, default=1, metavar="초", help="새 글 확인 간격 (기본: 1초, 최소: 1초)")
            command.add_argument("--db", metavar="경로", help="감시 기준점과 식별 코드가 저장된 로컬 SQLite 파일")
            command.add_argument("--json", action="store_true", help="감시 시작·일치 이벤트를 JSON Lines로 출력")
            continue
        command.add_argument("gallery", metavar="갤러리", help="programming 같은 갤러리 코드")
        command.add_argument("--db", metavar="경로", help="로컬 SQLite 파일 경로")
        command.add_argument("--json", action="store_true", help="JSON으로 출력")
        if action == "update":
            continue
        if action == "user":
            command.add_argument("user_id", type=identifier, metavar="식별코드", help="완전히 일치하는 고닉 식별 코드")
    return parser


def safe_text(value) -> str:
    """Prevent terminal control sequences in untrusted forum content."""
    return "".join(char for char in str(value) if char.isprintable() or char in "\n\t")


def width(value: str) -> int:
    return sum(0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1 for char in value)


def fit(value, limit: int) -> str:
    value = " ".join(safe_text(value).split())
    if width(value) <= limit:
        return value + " " * (limit - width(value))
    output = ""
    for char in value:
        if width(output + char) > limit - 1:
            break
        output += char
    return output + "…" + " " * max(0, limit - width(output) - 1)


def show_entries(entries: list[dict]) -> None:
    if not entries:
        print("조회 결과가 없습니다.")
        return
    table = Table(box=box.SIMPLE_HEAD, expand=True, padding=(0, 1))
    table.add_column("페이지", justify="right")
    table.add_column("글번호", justify="right")
    table.add_column("말머리", max_width=12, overflow="fold")
    table.add_column("작성자(식별코드)", max_width=28, overflow="fold")
    table.add_column("제목", ratio=3, overflow="ellipsis", no_wrap=True)
    for item in entries:
        values = (
            item["page"], item["post_id"], item.get("subject") or "-",
            author_label(item.get("author"), item["user_id"]),
        )
        table.add_row(*(Text(safe_text(value), overflow="fold", no_wrap=False) for value in values),
                      Text(" ".join(safe_text(item["title"]).split()), no_wrap=True, overflow="ellipsis"))
    Console(width=shutil.get_terminal_size((120, 24)).columns, color_system=None).print(table)
    print(f"\n{len(entries)}개 글")


def show_post(post: dict) -> None:
    fields = [
        ("제목", "title"), ("말머리", "subject"), ("글번호", "post_id"), ("작성자", "author"),
        ("고닉 아이디", "user_id"), ("작성일", "time"), ("조회", "views"),
        ("댓글", "comment_count"), ("추천", "upvotes"), ("비추천", "downvotes"),
        ("회원 추천", "member_upvotes"),
    ]
    for label, key in fields:
        value = post.get(key)
        print(f"{label}: {safe_text(value) if value is not None else '-'}")
    print("\n" + safe_text(post["content"] or "(텍스트 본문 없음)"))


def show_comments(comments: list[dict]) -> None:
    if not comments:
        print("댓글이 없습니다.")
        return
    for index, comment in enumerate(comments, 1):
        print(f"[{index}] {safe_text(comment_author(comment))}")
        print("  " + safe_text(comment["text"]).replace("\n", "\n  "))
    print(f"\n{len(comments)}개 댓글")


def show_review_records(records: list[dict]) -> None:
    if not records:
        print("저장된 글이 없습니다.")
        return
    table = Table(box=box.SIMPLE_HEAD, expand=False, padding=(0, 1))
    table.add_column("글번호", justify="right")
    table.add_column("식별 코드", no_wrap=True)
    for item in records:
        table.add_row(str(item["post_id"]), safe_text(item["user_id"]))
    Console(color_system=None).print(table)
    print(f"\n{len(records)}개 글")


def show_review_matches(matches: list[dict], source_gallery: str, target_gallery: str) -> None:
    if not matches:
        print("일치하는 식별 코드와 글이 없습니다.")
        return
    table = Table(box=box.SIMPLE_HEAD, expand=False, padding=(0, 1))
    table.add_column("식별 코드", no_wrap=True, max_width=24, overflow="ellipsis")
    table.add_column(f"{source_gallery} 글번호", max_width=32, overflow="fold")
    table.add_column(f"{target_gallery} 글번호", max_width=12, overflow="fold")
    table.add_column("대상 글 제목", max_width=80, overflow="fold")
    for item in matches:
        target_posts = item.get("target_posts")
        if target_posts is None:
            target_posts = [{"post_id": item["target_post_id"], "title": item["target_title"]}]
        unique_target_posts = {}
        for post in target_posts:
            unique_target_posts.setdefault(int(post["post_id"]), post)
        target_posts = list(unique_target_posts.values())
        source_post_ids = list(dict.fromkeys(int(post_id) for post_id in item["source_post_ids"]))
        target_ids = "\n".join(str(post["post_id"]) for post in target_posts)
        titles = "\n".join(" ".join(safe_text(post["title"]).split()) for post in target_posts)
        table.add_row(
            safe_text(item["user_id"]),
            ", ".join(str(post_id) for post_id in source_post_ids),
            target_ids,
            Text(titles, overflow="fold"),
        )
    width = min(shutil.get_terminal_size((120, 24)).columns, 120)
    Console(width=width, color_system=None).print(table)
    target_count = 0
    for item in matches:
        target_posts = item.get("target_posts")
        if target_posts is None:
            target_posts = [{"post_id": item["target_post_id"]}]
        target_count += len({int(post["post_id"]) for post in target_posts})
    print(f"\n{len(matches)}개 식별 코드 · {target_count}개 대상 글 일치")


def review_source_index(records: list[dict]) -> dict[str, list[int]]:
    post_ids_by_user: dict[str, set[int]] = {}
    for record in records:
        user_id = str(record.get("user_id") or "").strip()
        if not user_id:
            continue
        post_ids_by_user.setdefault(user_id, set()).add(int(record["post_id"]))
    return {
        user_id: sorted(post_ids, reverse=True)
        for user_id, post_ids in post_ids_by_user.items()
    }


def watch_review_matches(args, parser: argparse.ArgumentParser) -> int:
    validate_gallery(args.source_gallery)
    validate_gallery(args.target_gallery)
    if args.source_gallery == args.target_gallery:
        parser.error("감시할 두 갤러리는 서로 달라야 합니다.")

    with ReviewStore(args.db) as store, Client() as client:
        cursor = store.watch_cursor(args.source_gallery, args.target_gallery)
        resumed = cursor is not None
        if cursor is None:
            baseline = client.review_entries(args.target_gallery, limit=1)
            cursor = max((entry.post_id for entry in baseline), default=0)
            store.set_watch_cursor(args.source_gallery, args.target_gallery, cursor)

        source_posts = review_source_index(store.list_gallery(args.source_gallery))
        if args.json:
            print(json.dumps({
                "event": "watch_started",
                "source_gallery": args.source_gallery,
                "target_gallery": args.target_gallery,
                "baseline_post_id": cursor,
                "known_user_ids": len(source_posts),
                "interval_seconds": args.interval,
                "resumed": resumed,
            }, ensure_ascii=False), flush=True)
        else:
            mode = "저장된 기준점부터 재개" if resumed else "현재 최신 글을 기준점으로 설정"
            print(f"{args.source_gallery} → {args.target_gallery} 감시 중 · {mode} · {args.interval}초 간격 · Ctrl+C 종료")

        next_poll_at = time.monotonic() if resumed else time.monotonic() + args.interval
        while True:
            delay = next_poll_at - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            poll_started = time.monotonic()
            try:
                new_entries = client.review_entries_after(args.target_gallery, cursor)
            except DCInsideError as exc:
                if args.json:
                    print(json.dumps({"event": "poll_error", "message": str(exc)}, ensure_ascii=False), flush=True)
                else:
                    print(f"감시 조회 오류: {safe_text(exc)} · {args.interval}초 후 재시도", file=sys.stderr, flush=True)
                next_poll_at = poll_started + args.interval
                continue

            source_posts = review_source_index(store.list_gallery(args.source_gallery))
            for entry in sorted(new_entries, key=lambda item: item.post_id):
                user_id = (entry.user_id or "").strip()
                if not user_id or user_id not in source_posts:
                    continue
                match = {
                    "source_gallery": args.source_gallery,
                    "source_post_ids": source_posts[user_id],
                    "target_gallery": args.target_gallery,
                    "target_post_id": entry.post_id,
                    "target_title": entry.title,
                    "user_id": user_id,
                }
                if args.json:
                    print(json.dumps({"event": "match", **match}, ensure_ascii=False), flush=True)
                else:
                    print("\n새 글에서 식별 코드가 일치했습니다.")
                    show_review_matches([match], args.source_gallery, args.target_gallery)

            if new_entries:
                cursor = max(cursor, max(entry.post_id for entry in new_entries))
                store.set_watch_cursor(args.source_gallery, args.target_gallery, cursor)
            next_poll_at = poll_started + args.interval


class SearchProgress:
    def __init__(self):
        self.tty = sys.stderr.isatty()
        self.written = False

    def __call__(self, message):
        self.written = True
        print(("\r\x1b[2K" if self.tty else "") + "진행: " + safe_text(message), file=sys.stderr,
              end="" if self.tty else "\n", flush=True)

    def finish(self):
        if self.tty and self.written:
            print(file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = make_parser()
    args = parser.parse_args(argv)
    if args.command in {"list", "search", "ui"} and args.start_page > args.end_page:
        parser.error("시작 페이지가 끝 페이지보다 크면 안 됩니다.")
    if args.command in {None, "ui"}:
        from .tui import run_ui
        if args.command is None:
            return run_ui()
        return run_ui(args.gallery, args.start_page, args.end_page, args.sort, title=args.title, user_id=args.user_id,
                      title_content=args.title_content, nickname=args.nickname, comment=args.comment)
    try:
        if args.command == "review":
            if args.review_action == "settings":
                settings_store = ReviewSettingsStore()
                if args.max_posts is not None:
                    settings = ReviewSettings(max_posts=args.max_posts)
                    settings_store.save(settings)
                else:
                    settings = settings_store.load()
                if args.json:
                    print(json.dumps(settings.to_dict(), ensure_ascii=False, indent=2))
                else:
                    print(f"최대 수집 글 수: {settings.max_posts:,}개")
                    print(f"설정 파일: {settings_store.path}")
                    print("실제 수집량은 사이트의 페이지·접근 제한에 따라 이보다 적을 수 있습니다.")
                return 0
            if args.review_action == "compare":
                validate_gallery(args.source_gallery)
                validate_gallery(args.target_gallery)
                settings = ReviewSettingsStore().load()
                count = args.count if args.count is not None else settings.max_posts
                with ReviewStore(args.db) as store:
                    source_records = store.list_gallery(args.source_gallery)
                if not source_records:
                    matches = []
                else:
                    source_posts = review_source_index(source_records)
                    progress = SearchProgress()
                    try:
                        with Client() as client:
                            client.progress = progress
                            target_entries = client.review_entries(args.target_gallery, limit=count)
                    finally:
                        progress.finish()
                    matches_by_user: dict[str, dict] = {}
                    seen_target_posts = set()
                    for entry in target_entries:
                        user_id = (entry.user_id or "").strip()
                        if not user_id or user_id not in source_posts or entry.post_id in seen_target_posts:
                            continue
                        seen_target_posts.add(entry.post_id)
                        match = matches_by_user.get(user_id)
                        if match is None:
                            match = {
                                "source_gallery": args.source_gallery,
                                "source_post_ids": source_posts[user_id],
                                "target_gallery": args.target_gallery,
                                "target_posts": [],
                                "user_id": user_id,
                            }
                            matches_by_user[user_id] = match
                        match["target_posts"].append({"post_id": entry.post_id, "title": entry.title})
                    matches = list(matches_by_user.values())
                if args.json:
                    print(json.dumps(matches, ensure_ascii=False, indent=2))
                else:
                    show_review_matches(matches, args.source_gallery, args.target_gallery)
                return 0
            if args.review_action == "watch":
                return watch_review_matches(args, parser)
            validate_gallery(args.gallery)
            if args.review_action == "update":
                settings = ReviewSettingsStore().load()
                progress = SearchProgress()
                try:
                    with Client() as client:
                        client.progress = progress
                        entries = client.review_entries(args.gallery, limit=settings.max_posts)
                finally:
                    progress.finish()
                with ReviewStore(args.db) as store:
                    scanned, stored = store.replace_gallery(args.gallery, entries)
                if args.json:
                    print(json.dumps({"gallery": args.gallery, "scanned": scanned, "stored": stored,
                                      "max_posts": settings.max_posts}, ensure_ascii=False, indent=2))
                else:
                    print(f"{args.gallery}: 최근 글 {scanned}개 확인, 고닉 식별 코드 {stored}개를 로컬 DB에 저장했습니다. (상한 {settings.max_posts:,}개)")
                return 0
            with ReviewStore(args.db) as store:
                records = (store.list_gallery(args.gallery) if args.review_action == "list"
                           else store.for_user(args.gallery, args.user_id))
            if args.json:
                print(json.dumps(records, ensure_ascii=False, indent=2))
            elif args.review_action == "list":
                show_review_records(records)
            else:
                if not records:
                    print("일치하는 글이 없습니다.")
                else:
                    print(f"식별 코드 {safe_text(args.user_id)} · {len(records)}개 글")
                    show_review_records(records)
            return 0
        with Client() as client:
            if args.command == "list":
                result = [entry.to_dict() for entry in client.entries(args.gallery, args.start_page, args.end_page)]
            elif args.command == "search":
                progress = SearchProgress()
                client.progress = progress
                try:
                    result = [entry.to_dict() for entry in client.search(
                        args.gallery, title=args.title, user_id=args.user_id, title_content=args.title_content,
                        nickname=args.nickname, comment=args.comment, start_page=args.start_page, end_page=args.end_page,
                    )]
                finally:
                    progress.finish()
            elif args.command == "post":
                result = client.post(args.gallery, args.post_id)
            else:
                result = client.comments(args.gallery, args.post_id)
        if args.command in {"list", "search"} and args.sort == "newest":
            result.sort(key=lambda entry: entry["post_id"], reverse=True)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif args.command in {"list", "search"}:
            show_entries(result)
        elif args.command == "post":
            show_post(result)
        else:
            show_comments(result)
        return 0
    except DCInsideError as exc:
        print(f"오류: {safe_text(exc)}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n조회가 중단되었습니다.", file=sys.stderr)
        return 130
    except BrokenPipeError:
        return 0

