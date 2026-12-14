from __future__ import annotations

import argparse
import json
import os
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
from .moderation import (
    BLOCK_DURATIONS, BLOCK_METHODS, BUMP_ROUTES, MAX_BATCH_ACCOUNTS, block_account, block_accounts, bump_post, lookup_blocks,
    authenticate_account, open_block_session, preview_blocked_accounts,
)
from .moderation_login import ModerationLoginCache
from .comment_format import comment_author
from .parsing import author_label
from .review_db import MAX_REVIEW_POSTS, ReviewSettings, ReviewSettingsStore, ReviewStore
from .review_service import collection_lock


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


class CommandParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A subparser must not overwrite the flag parsed by its parent.
        self.add_argument("--silent", action="store_true", default=argparse.SUPPRESS,
                          help="입력과 진행 줄 갱신 없이 실행하고 최종 확인을 생략")


def make_parser() -> argparse.ArgumentParser:
    parser = CommandParser(prog="dcinside", description="디시인사이드 글·댓글 조회, 검색 및 갤러리 관리")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command")
    mcp = subparsers.add_parser("mcp", help="에이전트용 MCP 서버 (stdio)")
    mcp_mode = mcp.add_mutually_exclusive_group()
    mcp_mode.add_argument("--read-only", action="store_true", help="공개·로컬 읽기 도구만 제공 (기본값)")
    mcp_mode.add_argument("--codex-managed", action="store_true", help="Codex의 호출별 승인 정책 아래 관리 도구 제공")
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
        if name == "comments":
            command.add_argument("--identities", action="store_true", help="공개 식별 코드와 답글 묶음의 원댓글 표시")
        if name in {"search", "ui"}:
            group = command.add_mutually_exclusive_group(required=name == "search")
            group.add_argument("--title", type=nonempty, metavar="검색어", help="대소문자를 구분하지 않는 제목 부분 일치")
            group.add_argument("--title-content", type=nonempty, metavar="검색어", help="제목 또는 본문 내용에 포함")
            group.add_argument("--nickname", type=nonempty, metavar="검색어", help="작성자 닉네임에 포함")
            group.add_argument("--user-id", type=nonempty, metavar="아이디", help="공개 계정 식별 코드에 포함")
            group.add_argument("--comment", "--comment-content", type=nonempty, metavar="검색어", help="댓글 내용에 포함된 글 찾기")
    bell = subparsers.add_parser("call-watch", help="롭갤 완장 호출벨 읽기 전용 Gemma 보고")
    bell_mode = bell.add_mutually_exclusive_group()
    bell_mode.add_argument("--status", action="store_true", help="감시 상태와 최근 보고 확인")
    bell_mode.add_argument("--stop", action="store_true", help="백그라운드 감시 중지")
    vote = subparsers.add_parser("vote", help="공개 게시글 한 건에 개념 추천 또는 비추천")
    vote.add_argument("gallery", metavar="갤러리")
    vote.add_argument("post_id", type=positive_int, metavar="글번호")
    direction = vote.add_mutually_exclusive_group(required=True)
    direction.add_argument("--up", dest="direction", action="store_const", const="U", help="개념 추천")
    direction.add_argument("--down", dest="direction", action="store_const", const="D", help="개념 비추천")
    vote.add_argument("--check", action="store_true", help="대상과 코드 입력 필요 여부만 확인")
    ai_admin = subparsers.add_parser("ai-admin", help="새 글 감시와 자동 조치 기록", allow_abbrev=False)
    ai_admin.add_argument("gallery", nargs="?", type=nonempty, metavar="갤러리",
                          help="감시할 갤러리 코드 (기본 lobotomycorporation)")
    ai_admin.add_argument("--gallery", type=nonempty, metavar="갤러리", dest="gallery_option",
                          help="감시할 갤러리 코드 지정")
    ai_admin.add_argument("--interval", "--comment-interval", type=watch_interval, metavar="초",
                          help="프로필의 댓글 검사 간격을 이번 실행에 한해 덮어쓰기")
    ai_admin.add_argument("--post-interval", type=watch_interval, metavar="초", help="프로필의 새 글 확인 간격 덮어쓰기")
    ai_admin.add_argument("--pi", action="store_true", help="SSH로 지정한 파이의 감시 화면에 연결 (Ctrl+A, D로 분리)")
    ai_admin.add_argument("--plain", action="store_true", help="터미널 UI 대신 줄 단위 출력")
    ai_scan = ai_admin.add_mutually_exclusive_group()
    ai_scan.add_argument("--new-only", action="store_true", help="새 글만 검사 (댓글·수정 재확인 제외)")
    ai_scan.add_argument("--post", type=positive_int, metavar="글번호", help="지정한 글 한 건 검사 후 종료")
    ai_scan.add_argument("--once", action="store_true", help="최신 5페이지를 한 번만 검사")
    ai_scan.add_argument("--history", type=positive_int, nargs="?", const=50, metavar="건수", help="로컬 자동 조치 기록 조회")
    ai_admin.add_argument("--backend", choices=("local", "lan"),
                          help="내장 NVIDIA CUDA (기본) 또는 기존 LAN 서버")
    ai_admin.add_argument("--model", help="--backend lan에서 사용할 모델 (기본 gemma4-12b)")
    ai_admin.add_argument("--rules-only", action="store_true", help="이미지 모델을 사용하는 규칙 제외")
    ai_admin.add_argument("--db", metavar="경로", help="Review DB 경로")
    ai_admin.add_argument("--json", action="store_true", help="알림과 검사 상태를 JSON Lines로 출력")
    ai_admin.add_argument("--no-toast", action="store_true", help="Windows 알림 끄기")
    ai_admin.add_argument("--apply", action="store_true", help="저장한 관리 계정으로 규칙 조치 적용")
    moderation = subparsers.add_parser("moderation", help="관리 권한으로 갤러리 차단 및 내역 조회")
    moderation_actions = moderation.add_subparsers(dest="moderation_action", required=True)
    login = moderation_actions.add_parser("login", help="갤러리 지정 없이 계정 로그인 확인")
    login.add_argument("--fresh-login", action="store_true", help="이번 실행에서 저장한 계정 대신 직접 로그인")
    lookup = moderation_actions.add_parser("lookup", help="지정한 계정의 차단 내역 조회")
    lookup.add_argument("gallery", metavar="갤러리")
    account = lookup.add_mutually_exclusive_group(required=True)
    account.add_argument("--user-id", type=identifier, metavar="식별코드")
    account.add_argument("--nickname", type=nonempty, metavar="닉네임")
    lookup.add_argument("--json", action="store_true", help="조회 결과를 JSON으로 출력")
    unblock = moderation_actions.add_parser("unblock", help="식별 코드 한 건 차단 해제", allow_abbrev=False)
    concept = moderation_actions.add_parser("concept", help="개념글 등록 또는 해제", allow_abbrev=False)
    for sub in (unblock, concept):
        sub.add_argument("gallery")
        sub.add_argument("--check", action="store_true", help="관리 권한과 현재 상태만 조회")
    unblock.add_argument("--user-id", type=identifier, required=True)
    concept.add_argument("post_id", type=positive_int)
    modes = concept.add_mutually_exclusive_group(required=True)
    modes.add_argument("--up", action="store_const", dest="mode", const="SET")
    modes.add_argument("--down", action="store_const", dest="mode", const="REL")
    block = moderation_actions.add_parser("block", help="식별 코드 한 건 직접 차단", allow_abbrev=False)
    block.add_argument("gallery", metavar="갤러리")
    block.add_argument("user_id", type=identifier, metavar="식별코드")
    block.add_argument("--preview", action="store_true", help="로그인이나 전송 없이 요청 내용 표시")
    block.add_argument("--duration", required=True, choices=BLOCK_DURATIONS)
    block.add_argument("--reason", required=True, metavar="사유", help="사이트 사유 이름 또는 20자 이내 직접 입력")
    batch_help = "일괄 차단 조건 입력 및 후보 검토"
    batch = moderation_actions.add_parser("block-batch", aliases=["bb"], help=batch_help, allow_abbrev=False)
    batch_short = subparsers.add_parser("bb", help=batch_help, allow_abbrev=False)
    for command in (batch, batch_short):
        command.description = "인자를 생략하면 터미널 설정 화면에서 입력합니다."
        command.add_argument("gallery", nargs="?", metavar="차단갤러리", help="차단을 적용할 마이너 갤러리 C")
        command.add_argument("-a", "--gallery-a", metavar="A", help="첫 번째 로컬 review 갤러리")
        command.add_argument("-b", "--gallery-b", metavar="B", help="두 번째 로컬 review 갤러리")
        command.add_argument("-n", "--recent-posts", type=review_count, metavar="N",
                             help="차단 갤러리 C의 로컬 DB에 저장된 최신 식별 글 개수")
        command.add_argument("-d", "--duration", choices=BLOCK_DURATIONS, help="차단 기간")
        command.add_argument("-r", "--reason", metavar="사유", help="사이트 사유 이름 또는 20자 이내 직접 입력")
        command.add_argument("--db", metavar="경로", help="로컬 review SQLite 파일 경로")
        command.add_argument("--exclude-blocked", action="store_true",
                             help="검토 전에 C에서 이미 차단 중인 후보를 조회해 표시하고 제외")
        command.add_argument("--method", choices=BLOCK_METHODS, default="direct",
                             help="차단 방식 (기본: direct, latest-post는 C 최신 글 사용)")
        command.add_argument("--user-id", action="append", type=identifier, metavar="식별코드",
                             help="--silent에서 제출할 후보 식별 코드 (여러 번 지정 가능)")
    for command in (block, batch, batch_short):
        command.add_argument("--bypasscheck-ckeks", action="store_true", help="기존 최종 확인 생략 옵션")
    bump = moderation_actions.add_parser("bump", help="게시글 한 건을 갤러리 상단으로 끌올")
    bump.add_argument("gallery", metavar="갤러리")
    bump.add_argument("post_id", type=positive_int, metavar="글번호")
    bump.add_argument("--gallery-type", choices=BUMP_ROUTES, default="minor", help="갤러리 유형 (기본: minor)")
    bump_mode = bump.add_mutually_exclusive_group()
    bump_mode.add_argument("--preview", action="store_true", help="로그인이나 전송 없이 대상 표시")
    bump_mode.add_argument("--check", action="store_true", help="대상과 로그인·메뉴 표시 흔적을 읽기 전용 확인; 서버 권한은 미검증")
    bump.add_argument("--fresh-login", action="store_true", help="이번 실행에서 저장한 계정 대신 직접 로그인")
    flair = moderation_actions.add_parser("flair", help="마이너 갤러리 게시글 말머리 변경", allow_abbrev=False)
    flair.add_argument("gallery", metavar="갤러리")
    flair.add_argument("post_id", type=positive_int, metavar="글번호")
    flair_target = flair.add_mutually_exclusive_group(required=True)
    flair_target.add_argument("--to", type=nonempty, metavar="말머리")
    flair_target.add_argument("--list", action="store_true", help="적용 가능한 말머리 조회")
    flair.add_argument("--check", action="store_true", help="권한과 대상 말머리만 점검")
    flair.add_argument("--fresh-login", action="store_true", help="이번 실행에서 저장한 계정 대신 직접 로그인")
    tab_commands = []
    for action, label in (("list", "글 목록"), ("post", "본문"), ("comments", "댓글")):
        tab = moderation_actions.add_parser(action, help="마이너 갤러리 매니저탭 " + label + " 조회", allow_abbrev=False)
        tab.add_argument("gallery", metavar="갤러리")
        if action == "list":
            tab.add_argument("--page", type=positive_int, default=1, help="조회 페이지 (기본 1)")
        else:
            tab.add_argument("post_id", type=positive_int, metavar="글번호")
        tab.add_argument("--json", action="store_true", help="JSON으로 출력")
        tab.add_argument("--fresh-login", action="store_true", help="다시 로그인")
        tab_commands.append(tab)
    for command in (login, lookup, block, batch, batch_short, bump, flair, *tab_commands):
        login_storage = command.add_mutually_exclusive_group()
        login_storage.add_argument(
            "--remember", dest="login_storage", action="store_const", const="temporary",
            help="이 Windows 계정에 30분간 암호화 저장",
        )
        login_storage.add_argument(
            "--remember-permanent", dest="login_storage", action="store_const", const="permanent",
            help="이 Windows 계정에 만료 없이 암호화 저장",
        )
    moderation_actions.add_parser("forget-login", help="로컬에 저장한 계정 정보 삭제")
    call = subparsers.add_parser("call", aliases=["호출"], help="최근 글을 대조해 완장 호출용 TXT 저장", allow_abbrev=False)
    call.add_argument("--gallery", metavar="갤러리", help="이번 호출에서만 차단 대상 갤러리를 변경")
    call.add_argument("--block", action="store_true", help="대조 후보를 선택해 일괄 차단")
    call.add_argument("--duration", choices=BLOCK_DURATIONS, help="일괄 차단 기간")
    call.add_argument("--reason", type=nonempty, help="일괄 차단 사유")
    block_check = subparsers.add_parser("block-check", help="공개 차단 내역에서 식별 코드의 차단 가능성 확인")
    block_check.add_argument("user_id", type=identifier, metavar="식별코드")
    block_check.add_argument("--gallery", default="lobotomycorporation", metavar="갤러리")
    block_check.add_argument("--nickname", type=nonempty, metavar="닉네임", help="차단 내역과 대조할 닉네임")
    review = subparsers.add_parser("review", help="공개 글의 고닉 식별 코드를 로컬에서 관리")
    review_actions = review.add_subparsers(dest="review_action", required=True)
    for action, description in [
        ("update", "설정 수를 상한으로 최근 글의 고닉 식별 코드를 로컬 DB에 갱신"),
        ("list", "갤러리에 저장된 글번호와 고닉 식별 코드 조회"),
        ("user", "갤러리 안에서 고닉 식별 코드로 글번호 조회"),
        ("find", "저장된 review 목록 전체에서 식별 코드 찾기"),
        ("diff", "두 로컬 review 목록의 식별 코드 비교"),
        ("settings", "review 수집 상한 설정 조회·변경"),
        ("checkpoints", "중단된 review 수집 체크포인트 목록 조회"),
        ("compare", "저장된 갤러리 식별 코드와 다른 갤러리 최근 글 대조"),
        ("watch", "다른 갤러리의 새 글을 감시해 저장된 식별 코드와 대조"),
    ]:
        command = review_actions.add_parser(action, help=description, description=description)
        if action == "settings":
            command.add_argument("--max-posts", type=review_count, metavar="N", help=f"수집 상한 (1~{MAX_REVIEW_POSTS}; 성공 보장 아님)")
            command.add_argument("--json", action="store_true", help="설정을 JSON으로 출력")
            continue
        if action == "checkpoints":
            command.add_argument("gallery", nargs="?", metavar="갤러리", help="특정 갤러리만 조회")
            command.add_argument("--db", metavar="경로", help="로컬 SQLite 파일 경로")
            command.add_argument("--json", action="store_true", help="JSON으로 출력")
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
        if action == "find":
            command.add_argument("user_id", type=identifier, metavar="식별코드", help="완전히 일치하는 고닉 식별 코드")
            command.add_argument("--gallery", metavar="갤러리", help="특정 갤러리만 검색 (생략하면 모든 저장 목록)")
            command.add_argument("--db", metavar="경로", help="로컬 SQLite 파일 경로")
            command.add_argument("--json", action="store_true", help="JSON으로 출력")
            continue
        if action == "diff":
            command.add_argument("gallery1", metavar="갤러리1", help="첫 번째 로컬 review 목록")
            command.add_argument("gallery2", metavar="갤러리2", help="두 번째 로컬 review 목록")
            command.add_argument("--limit", type=review_count, default=100, metavar="N", help="각 결과 목록에 표시할 최대 식별 코드 (기본: 100)")
            command.add_argument("--db", metavar="경로", help="로컬 SQLite 파일 경로")
            command.add_argument("--json", action="store_true", help="JSON으로 출력")
            continue
        command.add_argument("gallery", metavar="갤러리", help="programming 같은 갤러리 코드")
        command.add_argument("--db", metavar="경로", help="로컬 SQLite 파일 경로")
        command.add_argument("--json", action="store_true", help="JSON으로 출력")
        if action == "update":
            command.add_argument("--incremental", action="store_true", help="마지막 수집 기준 글번호 이후의 새 글만 추가")
            command.add_argument("--resume", action="store_true", help="중단된 수집 재개 (기본 동작, 호환용 옵션)")
            command.add_argument("--skip-errors", action="store_true", help="페이지 구조 파싱 오류를 건너뛰고 다음 페이지 진행")
            continue
        if action == "list":
            display = command.add_mutually_exclusive_group()
            display.add_argument("--ids-only", "--user-ids-only", action="store_true", help="식별 코드만 중복 없이 표시")
            display.add_argument("--post-ids-only", action="store_true", help="게시물 글번호만 표시")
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
        label = comment_author(comment)
        if "user_id" in comment:
            if comment["user_id"]:
                label += f"({comment['user_id']})"
            if comment["comment_id"]:
                label += f" · #{comment['comment_id']}"
            if root := comment.get("thread_root"):
                label += f" · 원댓글 #{root['comment_id']} {root['author']}"
                if root["user_id"]:
                    label += f"({root['user_id']})"
            elif comment["is_reply"]:
                label += " · 원댓글 확인 불가"
        print(f"[{index}] {safe_text(label)}")
        print("  " + safe_text(comment["text"]).replace("\n", "\n  "))
    print(f"\n{len(comments)}개 댓글")


def show_review_records(records: list[dict], *, mode: str = "all") -> None:
    if not records:
        print("저장된 글이 없습니다.")
        return
    if mode == "ids":
        values = list(dict.fromkeys(
            safe_text(item if isinstance(item, str) else item["user_id"]) for item in records
        ))
        print("\n".join(values))
        print(f"\n{len(values)}개 식별 코드")
        return
    if mode == "post_ids":
        values = [int(item if isinstance(item, int) else item["post_id"]) for item in records]
        print("\n".join(str(value) for value in values))
        print(f"\n{len(values)}개 게시물 글번호")
        return
    table = Table(box=box.SIMPLE_HEAD, expand=False, padding=(0, 1))
    table.add_column("글번호", justify="right")
    table.add_column("식별 코드", no_wrap=True)
    for item in records:
        table.add_row(str(item["post_id"]), safe_text(item["user_id"]))
    Console(color_system=None).print(table)
    print(f"\n{len(records)}개 글")


def show_review_find(records: list[dict], user_id: str) -> None:
    if not records:
        print("저장된 review 목록에서 식별 코드를 찾지 못했습니다.")
        return
    table = Table(box=box.SIMPLE_HEAD, expand=False, padding=(0, 1))
    table.add_column("갤러리", no_wrap=True)
    table.add_column("글번호", justify="right")
    table.add_column("식별 코드", no_wrap=True)
    for item in records:
        table.add_row(safe_text(item["gallery"]), str(item["post_id"]), safe_text(item["user_id"]))
    Console(color_system=None).print(table)
    print(f"\n식별 코드 {safe_text(user_id)} · {len(records)}개 글")


def show_review_diff(result: dict) -> None:
    labels = [
        ("common", "양쪽에 있는 식별 코드", "common_ids"),
        ("only_gallery1", f"{result['gallery1']}에만 있는 식별 코드", "only_gallery1_ids"),
        ("only_gallery2", f"{result['gallery2']}에만 있는 식별 코드", "only_gallery2_ids"),
    ]
    print(f"{safe_text(result['gallery1'])} ↔ {safe_text(result['gallery2'])} 로컬 목록 비교")
    for count_key, label, values_key in labels:
        count = result["counts"][count_key]
        values = result[values_key]
        print(f"\n{label}: {count:,}개")
        for value in values:
            print("  " + safe_text(value))
        if count > len(values):
            print(f"  … {len(values):,}개 표시 / 전체 {count:,}개")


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
    def __init__(self, *, silent=False):
        self.silent = silent
        self.tty = not silent and sys.stderr.isatty()
        self.written = False
        self.last_width = 0

    def __call__(self, message):
        if self.silent:
            return
        self.written = True
        line = "진행: " + safe_text(message)
        if self.tty:
            padding = " " * max(0, self.last_width - width(line))
            sys.stderr.write("\r" + line + padding)
            sys.stderr.flush()
            self.last_width = width(line)
        else:
            print(line, file=sys.stderr, flush=True)

    def finish(self):
        if self.tty and self.written:
            print(file=sys.stderr)


def run_call_report(*, silent, gallery=None, block=False, duration=None, reason=None):
    from .call_report import collect_report, config_path, load_settings, save_report
    from .save_dialog import ask_text_destination

    if silent:
        raise DCInsideError("완장 호출은 개수 입력과 사용자 확인이 필요합니다. --silent를 빼고 실행하세요.")
    settings_path = config_path()
    settings = load_settings(settings_path)
    target_gallery = gallery or settings.target_gallery
    if gallery:
        validate_gallery(gallery)
        if gallery == settings.source_gallery:
            raise DCInsideError("차단 대상 갤러리와 대조 갤러리는 서로 달라야 합니다.")
    print(f"{target_gallery} 최근 글 ↔ {settings.source_gallery} 저장 글 전체")
    if gallery:
        print("차단 대상 갤러리 변경은 이번 호출에만 적용됩니다.")
    print(f"설정 파일 · {settings_path}")
    try:
        raw_count = input(f"최근 글 개수 [기본 {settings.default_count:,}] ").strip()
        count = review_count(raw_count) if raw_count else settings.default_count
    except EOFError:
        raise DCInsideError("최근 글 개수 입력이 중단되었습니다.") from None
    except argparse.ArgumentTypeError as exc:
        raise DCInsideError(f"최근 글 개수는 1~{MAX_REVIEW_POSTS:,} 사이의 정수여야 합니다.") from exc
    progress = SearchProgress()
    candidates = {} if block else None
    try:
        text, matches, scanned, flagged = collect_report(
            settings, count, progress=progress, target_gallery_override=gallery,
            **({"batch_candidates": candidates} if block else {}),
        )
    finally:
        progress.finish()
    print(f"최근 글 {scanned:,}개 대조 · 일치 {matches:,}명")
    if block:
        if not candidates:
            return 0
        for uid, post_id in candidates.items():
            print(f"{uid} · 글 #{post_id}")
        try:
            selection = input(f"차단할 식별 코드 (공백으로 구분, 최대 {MAX_BATCH_ACCOUNTS}개, 전체 또는 Enter로 취소) ").split()
        except EOFError:
            selection = []
        if not selection:
            print("차단을 취소했습니다.")
            return 1
        user_ids = tuple(candidates) if selection == ["전체"] else tuple(dict.fromkeys(selection))
        if len(user_ids) > MAX_BATCH_ACCOUNTS or any(uid not in candidates for uid in user_ids):
            raise DCInsideError(f"대조 후보 중 최대 {MAX_BATCH_ACCOUNTS}개까지 선택하세요.")
        return block_accounts(target_gallery, user_ids, duration, reason, exclude_blocked=True,
                              post_ids={uid: candidates[uid] for uid in user_ids})
    if matches:
        print(f"차단 가능성 {flagged:,}명" if flagged is not None else "공개 차단 내역 미확인")
        destination = ask_text_destination("wanjang-call.txt")
        if destination is None:
            print("저장을 취소했습니다.")
        else:
            save_report(destination, text)
            print(f"저장 완료 · {destination}")
    return 0


def run_review_collection(store, gallery: str, max_posts: int, progress: SearchProgress, *, resume=False, skip_errors=False) -> dict:
    state = store.begin_review_update(gallery, max_posts, resume=resume)
    if state["resumed"]:
        print(
            f"이전 체크포인트에서 이어서 진행합니다: {state['scanned']:,}개 저장, "
            f"{state['next_page']:,}페이지부터",
            file=sys.stderr,
            flush=True,
        )
    scan_stats = {}
    try:
        try:
            with Client() as client:
                client.progress = progress
                client.review_entries(
                    gallery,
                    limit=state["max_posts"],
                    start_page=state["next_page"],
                    initial_count=state["scanned"],
                    on_page=lambda page, entries, skipped_page, title_fallbacks: store.save_review_page(
                        gallery,
                        page,
                        entries,
                        skipped_page=skipped_page,
                        title_fallbacks=title_fallbacks,
                    ),
                    skip_page_errors=skip_errors,
                )
                scan_stats = client.scan_stats.copy()
        except DCInsideError as exc:
            checkpoint = store.review_update_progress(gallery)
            saved_count = checkpoint["scanned"] if checkpoint else 0
            resume_hint = f"dcinside review update {gallery}"
            skip_hint = f"dcinside review update {gallery} --skip-errors"
            raise DCInsideError(
                f"{exc}\n성공한 {saved_count:,}개 글은 로컬 체크포인트에 저장했습니다. "
                f"재개: {resume_hint} (페이지 파싱 오류를 건너뛰려면 {skip_hint})"
            ) from exc
    finally:
        progress.finish()
    result = store.finish_review_update(gallery)
    result["resumed"] = bool(state["resumed"])
    result["stop_reason"] = scan_stats.get("stop_reason")
    return result


def run_batch_block(args) -> int:
    from .batch_review import BatchOptions, BatchSetupApp

    galleries = (args.gallery_a, args.gallery_b, args.gallery)
    complete = all(value is not None for value in (*galleries, args.recent_posts, args.duration, args.reason))
    if args.silent and not complete:
        raise DCInsideError("--silent 일괄 차단은 C, -a, -b, -n, -d, -r을 모두 지정해야 합니다.")
    if args.silent and not args.user_id:
        raise DCInsideError("--silent 일괄 차단은 --user-id로 제출할 후보를 직접 지정해야 합니다.")
    if not args.silent and args.user_id:
        raise DCInsideError("일괄 차단의 --user-id 옵션은 --silent와 함께 사용하세요.")
    if args.silent and (len(args.user_id) > MAX_BATCH_ACCOUNTS or len(set(args.user_id)) != len(args.user_id)):
        raise DCInsideError(f"식별 코드는 중복 없이 최대 {MAX_BATCH_ACCOUNTS}개까지 지정하세요.")
    interactive = not args.silent and sys.stdin.isatty() and sys.stdout.isatty()
    if complete:
        options = BatchOptions(
            galleries, args.recent_posts, args.duration, args.reason, args.db,
            exclude_blocked=args.exclude_blocked, method=args.method,
        )
        options, available, candidates = options.load()
        if args.silent:
            return _run_silent_batch(args, options, candidates)
        if not candidates:
            print(f"차단 후보가 없습니다. · C 로컬 식별 글 {available:,}/{options.recent_posts:,}개")
            return 0
    else:
        if not interactive:
            raise DCInsideError("빠진 차단 조건을 입력하려면 대화형 터미널에서 dcinside bb를 실행하세요.")
        result = BatchSetupApp(
            galleries, recent_posts=args.recent_posts, duration=args.duration, reason=args.reason, db=args.db,
            exclude_blocked=args.exclude_blocked, method=args.method,
        ).run()
        if result is None:
            print("차단을 취소했습니다.")
            return 1
        options, available, candidates = result
    if not interactive:
        raise DCInsideError("일괄 차단 후보는 대화형 터미널에서 검토하세요.")

    if not options.exclude_blocked:
        return _review_batch(args, options, available, candidates)
    with open_block_session(options.galleries[2], args.login_storage) as auth:
        return _review_batch(args, options, available, candidates, auth=auth)


def _run_silent_batch(args, options, candidates) -> int:
    user_ids = tuple(args.user_id)
    selected = set(user_ids)
    matches = [candidate for candidate in candidates if candidate.user_id in selected]
    missing = selected - {candidate.user_id for candidate in matches}
    if missing:
        raise DCInsideError("일괄 차단 후보에 없는 식별 코드: " + ", ".join(sorted(missing)))
    return _submit_batch(args, options, matches, user_ids, options.method)


def _review_batch(args, options, available, candidates, *, auth=None) -> int:
    from .batch_review import BatchReviewApp

    blocked = ()
    if auth is not None:
        excluded = preview_blocked_accounts(auth, tuple(candidate.user_id for candidate in candidates))
        blocked = tuple(candidate.user_id for candidate in candidates if candidate.user_id in excluded)
        candidates = [candidate for candidate in candidates if candidate.user_id not in excluded]
    selection = BatchReviewApp(
        options.galleries, candidates, available=available, requested=options.recent_posts,
        duration_label=BLOCK_DURATIONS[options.duration][1], reason=options.reason, exclude_blocked=options.exclude_blocked,
        blocked_ids=blocked, method=options.method,
    ).run()
    if not candidates:
        print(f"후보 {len(blocked):,}개 계정이 모두 차단 중입니다.")
        return 0
    if selection is None:
        print("차단을 취소했습니다.")
        return 1
    included = len(selection.user_ids)
    blocked_summary = f"기존 차단으로 제외 {len(blocked):,} · " if options.exclude_blocked else ""
    print(
        f"검토 결과 · C 로컬 식별 글 {available:,}/{options.recent_posts:,}개 · "
        f"후보 {len(candidates):,} · 포함 {included:,} · 제외 {len(candidates) - included:,} · "
        f"{blocked_summary}미리보기 미확인 {selection.unreviewed:,} · 미리보기 불가 {selection.unavailable:,}",
        file=sys.stderr,
    )
    return _submit_batch(args, options, candidates, selection.user_ids, selection.method, auth=auth)


def _submit_batch(args, options, candidates, user_ids, method, *, auth=None) -> int:
    post_ids = None
    if method == "latest-post":
        selected_ids = set(user_ids)
        post_ids = {candidate.user_id: candidate.post_c for candidate in candidates if candidate.user_id in selected_ids}
    return block_accounts(
        options.galleries[2], user_ids, options.duration, options.reason,
        confirm_from_flag=args.bypasscheck_ckeks, storage=args.login_storage,
        exclude_blocked=options.exclude_blocked, auth=auth, post_ids=post_ids, silent=args.silent,
    )


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = make_parser()
    args = parser.parse_args(argv)
    args.silent = getattr(args, "silent", False)
    if args.command in {"list", "search", "ui"} and args.start_page > args.end_page:
        parser.error("시작 페이지가 끝 페이지보다 크면 안 됩니다.")
    if args.command == "ai-admin" and args.gallery and args.gallery_option:
        parser.error("갤러리 코드는 위치 인자와 --gallery 중 한 방식으로 지정하세요.")
    if args.command == "ai-admin" and args.history is not None and args.apply:
        parser.error("--history와 --apply는 함께 사용할 수 없습니다.")
    if args.command == "review" and args.review_action == "update":
        if args.incremental and args.skip_errors:
            parser.error("--incremental은 --skip-errors와 함께 사용할 수 없습니다.")
    if args.command in {None, "ui"}:
        if args.silent:
            print("오류: UI는 입력이 필요합니다. --silent에서는 list, search, post 등 조회 명령을 지정하세요.",
                  file=sys.stderr)
            return 2
        from .tui import run_ui
        if args.command is None:
            return run_ui()
        return run_ui(args.gallery, args.start_page, args.end_page, args.sort, title=args.title, user_id=args.user_id,
                      title_content=args.title_content, nickname=args.nickname, comment=args.comment)
    try:
        if args.command == "mcp":
            from .agent_mcp import serve
            return serve(codex_managed=args.codex_managed)
        if args.command == "call-watch":
            from .call_watch import run
            return run(args)
        if args.command == "vote":
            from .vote import run

            return run(args)
        if args.command == "ai-admin":
            if args.pi:
                import subprocess
                if any((args.apply, args.gallery, args.gallery_option, args.post, args.once, args.history,
                        args.silent, args.json, args.plain, args.rules_only, args.backend, args.model, args.db,
                        args.post_interval, args.interval, args.no_toast, args.new_only)):
                    parser.error("--pi는 단독으로 사용하세요. 설정은 파이 화면에서 변경하세요.")
                return subprocess.call(["ssh", "-t", os.environ.get("DCINSIDE_PI_HOST", "dcli-pi"), "screen -D -r dcli-admin"])
            if (not any((args.plain, args.silent, args.json, args.once, args.post, args.history))
                and sys.stdin.isatty() and sys.stdout.isatty()):
                from .ai_admin_tui import AIAdminApp

                AIAdminApp(args).run()
                return 0
            from .ai_automation import run

            return run(args)
        if args.command == "block-check":
            from .call_report import USER_ID
            from .public_blocks import possible_blocks

            validate_gallery(args.gallery)
            if not USER_ID.fullmatch(args.user_id) or len(args.user_id) < 2:
                raise DCInsideError("식별 코드는 영문·숫자·밑줄·하이픈 2~20자로 입력하세요.")
            nickname = args.nickname
            if nickname is None:
                if args.silent:
                    raise DCInsideError("--silent에서는 --nickname으로 닉네임을 지정하세요.")
                try:
                    nickname = input("닉네임 입력 ").strip()
                except EOFError:
                    raise DCInsideError("닉네임 입력이 중단되었습니다.") from None
            nickname = nickname.strip()
            if not nickname or not nickname.isprintable():
                raise DCInsideError("닉네임을 한 줄로 입력하세요.")
            progress = SearchProgress(silent=args.silent)
            try:
                route = "/mgallery" if args.gallery == "lobotomycorporation" else ""
                matches = possible_blocks(args.gallery, route, (args.user_id,), progress, nickname=nickname)
            finally:
                progress.finish()
            status = "차단 가능성" if matches else "공개 내역에서 일치 기록 없음"
            print(f"{args.gallery} · {args.user_id} · {status}")
            return 0
        if args.command in {"call", "호출"}:
            if args.block and (not args.duration or not args.reason):
                parser.error("call --block에는 --duration과 --reason이 필요합니다.")
            if not args.block and (args.duration or args.reason):
                parser.error("call에서 --duration과 --reason은 --block과 함께 사용하세요.")
            return run_call_report(silent=args.silent, gallery=args.gallery, block=args.block,
                                   duration=args.duration, reason=args.reason)
        if args.command == "bb":
            return run_batch_block(args)
        if args.command == "moderation":
            if args.moderation_action in {"list", "post", "comments"}:
                from .manager_tab import cli_read
                data = cli_read(args)
                if args.json:
                    print(json.dumps(data, ensure_ascii=False, indent=2))
                else:
                    {"list": show_entries, "post": show_post, "comments": show_comments}[args.moderation_action](data)
                return 0
            if args.moderation_action == "flair":
                from .moderation_flair import run

                return run(args)
            if args.moderation_action == "login":
                authenticate_account(storage=args.login_storage, fresh=args.fresh_login, silent=args.silent)
                messages = {"temporary": " · 로컬 암호화 저장 (30분)", "permanent": " · 로컬 암호화 저장 (만료 없음)"}
                print("계정 로그인 확인 완료" + messages.get(args.login_storage, ""))
                return 0
            if args.moderation_action == "forget-login":
                ModerationLoginCache().forget()
                print("로컬에 저장한 관리 계정 정보를 지웠습니다.")
                return 0
            if args.moderation_action in {"unblock", "concept"}:
                from .moderation_changes import run
                return run(args)
            if args.moderation_action == "block":
                return block_account(
                    args.gallery, args.user_id, args.duration, args.reason,
                    preview=args.preview, confirm_from_flag=args.bypasscheck_ckeks, storage=args.login_storage,
                    silent=args.silent,
                )
            if args.moderation_action in {"block-batch", "bb"}:
                return run_batch_block(args)
            if args.moderation_action == "bump":
                return bump_post(
                    args.gallery, args.post_id, gallery_type=args.gallery_type,
                    preview=args.preview, check=args.check, fresh_login=args.fresh_login, storage=args.login_storage,
                    silent=args.silent,
                )
            records = lookup_blocks(
                args.gallery, user_id=args.user_id, nickname=args.nickname, storage=args.login_storage,
                silent=args.silent,
            )
            if args.json:
                print(json.dumps(records, ensure_ascii=False, indent=2))
            elif not records:
                print("조회한 페이지에 일치하는 차단 내역이 없습니다.")
            else:
                table = Table(box=box.SIMPLE, show_edge=False)
                for label in ("번호", "닉네임 / 식별 코드", "게시글 / 댓글", "사유", "기간", "처리일", "상태"):
                    table.add_column(label)
                for row in records:
                    table.add_row(*(Text(safe_text(row[field])) for field in (
                        "record_id", "account", "subject", "reason", "duration", "processed_at", "status",
                    )))
                Console(color_system=None if args.silent else "auto").print(table)
            return 0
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
            if args.review_action == "checkpoints":
                if args.gallery:
                    validate_gallery(args.gallery)
                with ReviewStore(args.db) as store:
                    checkpoints = store.list_review_checkpoints(args.gallery)
                if args.json:
                    print(json.dumps(checkpoints, ensure_ascii=False, indent=2))
                elif not checkpoints:
                    print("진행 중인 review 체크포인트가 없습니다.")
                else:
                    table = Table(box=box.SIMPLE, show_edge=False)
                    for label in ("갤러리", "진행", "다음 페이지", "저장 행", "식별 코드", "건너뛴 페이지"):
                        table.add_column(label)
                    for item in checkpoints:
                        table.add_row(
                            safe_text(item["gallery"]),
                            f"{item['scanned']:,}/{item['max_posts']:,}",
                            f"{item['next_page']:,}",
                            f"{item['staged_posts']:,}",
                            f"{item['staged_ids']:,}",
                            f"{item['skipped_pages']:,}",
                        )
                    Console(color_system=None if args.silent else "auto").print(table)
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
                    progress = SearchProgress(silent=args.silent)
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
            if args.review_action == "find":
                if args.gallery:
                    validate_gallery(args.gallery)
                with ReviewStore(args.db) as store:
                    records = store.find_user(args.user_id, args.gallery)
                if args.json:
                    print(json.dumps(records, ensure_ascii=False, indent=2))
                else:
                    show_review_find(records, args.user_id)
                return 0
            if args.review_action == "diff":
                validate_gallery(args.gallery1)
                validate_gallery(args.gallery2)
                if args.gallery1 == args.gallery2:
                    parser.error("비교할 두 갤러리는 서로 달라야 합니다.")
                with ReviewStore(args.db) as store:
                    result = store.compare_gallery_ids(args.gallery1, args.gallery2, args.limit)
                if args.json:
                    counts = result["counts"]
                    result["truncated"] = {
                        "common": counts["common"] > len(result["common_ids"]),
                        "only_gallery1": counts["only_gallery1"] > len(result["only_gallery1_ids"]),
                        "only_gallery2": counts["only_gallery2"] > len(result["only_gallery2_ids"]),
                    }
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                else:
                    show_review_diff(result)
                return 0
            validate_gallery(args.gallery)
            if args.review_action == "update":
                settings = ReviewSettingsStore().load()
                progress = SearchProgress(silent=args.silent)
                with collection_lock(args.db, args.gallery), ReviewStore(args.db) as store:
                    pending = store.review_update_progress(args.gallery)
                    if args.incremental:
                        if pending is not None:
                            raise DCInsideError(
                                f"{args.gallery} 갤러리에 이어서 진행할 수집이 남아 있습니다. "
                                f"먼저 dcinside review update {args.gallery}로 완료하세요."
                            )
                        cursor = store.collection_cursor(args.gallery)
                        cursor_from_existing_records = False
                        if cursor is None:
                            cursor = store.latest_stored_post_id(args.gallery)
                            cursor_from_existing_records = cursor is not None
                        if cursor is None:
                            mode = "baseline"
                            result = run_review_collection(
                                store,
                                args.gallery,
                                settings.max_posts,
                                progress,
                            )
                            scanned = result["scanned"]
                            current_stored = result["stored"]
                            cursor = result["last_post_id"]
                            added = current_stored
                            trimmed = 0
                        else:
                            mode = "incremental"
                            try:
                                with Client() as client:
                                    client.progress = progress
                                    entries = client.review_entries_after(
                                        args.gallery,
                                        cursor,
                                        max_entries=MAX_REVIEW_POSTS,
                                        max_pages=50_000,
                                    )
                            finally:
                                progress.finish()
                            scanned, added, trimmed, current_stored = store.append_gallery(
                                args.gallery, entries, settings.max_posts
                            )
                            if cursor_from_existing_records:
                                store.set_collection_cursor(args.gallery, cursor)
                            cursor = store.collection_cursor(args.gallery) or cursor
                    else:
                        result = run_review_collection(
                            store,
                            args.gallery,
                            settings.max_posts,
                            progress,
                            resume=args.resume,
                            skip_errors=args.skip_errors,
                        )
                        scanned = result["scanned"]
                        current_stored = result["stored"]
                        settings = ReviewSettings(max_posts=result["max_posts"])
                        cursor = store.collection_cursor(args.gallery) or 0
                        mode = "replace"
                if args.incremental:
                    if args.json:
                        print(json.dumps({
                            "gallery": args.gallery,
                            "mode": mode,
                            "scanned": scanned,
                            "added": added,
                            "trimmed": trimmed,
                            "stored": current_stored,
                            "max_posts": settings.max_posts,
                            "last_post_id": cursor,
                        }, ensure_ascii=False, indent=2))
                    elif mode == "baseline":
                        print(f"{args.gallery}: 초기 기준 수집 {scanned:,}개 글 확인, 식별 코드 {current_stored:,}개 저장. 이후 --incremental은 기준 글 이후 새 글만 추가합니다.")
                    else:
                        print(f"{args.gallery}: 새 글 {scanned:,}개 확인, 식별 코드 {added:,}개 추가, 오래된 항목 {trimmed:,}개 정리, 현재 {current_stored:,}개 저장. 기준 글번호 {cursor:,}.")
                elif args.json:
                    if args.incremental:
                        print(json.dumps({"gallery": args.gallery, "scanned": scanned, "stored": current_stored,
                                          "max_posts": settings.max_posts}, ensure_ascii=False, indent=2))
                    else:
                        print(json.dumps({
                            "gallery": args.gallery,
                            "mode": mode,
                            "resumed": result["resumed"],
                            "scanned": scanned,
                            "stored": current_stored,
                            "max_posts": settings.max_posts,
                            "last_post_id": cursor,
                            "skipped_pages": result["skipped_pages"],
                            "title_fallbacks": result["title_fallbacks"],
                            "stop_reason": result["stop_reason"],
                        }, ensure_ascii=False, indent=2))
                else:
                    if args.incremental:
                        print(f"{args.gallery}: 최근 글 {scanned:,}개 확인, 고닉 식별 코드 {current_stored:,}개를 로컬 DB에 저장했습니다. (상한 {settings.max_posts:,}개)")
                    else:
                        resumed_note = " 중단된 수집을 이어서" if result["resumed"] else ""
                        print(f"{args.gallery}: 최근 글 {scanned:,}개를{resumed_note} 확인하고 고닉 식별 코드 {current_stored:,}개를 로컬 DB에 저장했습니다. (상한 {settings.max_posts:,}개)")
                        if result["title_fallbacks"]:
                            print(f"제목에 보이지 않는 공백·문자만 있던 글 {result['title_fallbacks']:,}개는 글번호와 식별 코드를 보존해 처리했습니다.")
                        if result["skipped_pages"]:
                            print(f"페이지 구조 오류 {result['skipped_pages']:,}건을 건너뛰었습니다.")
                        if result["stop_reason"] == "no_new_posts":
                            print("연속 페이지에서 새 글번호를 찾지 못해 탐색을 멈췄습니다. 저장된 글은 로컬 DB에 반영했습니다.")
                        elif result["stop_reason"] == "end_of_gallery":
                            print("갤러리 글 목록 끝을 확인해 자동 중단하고 완료된 수집분을 로컬 DB에 저장했습니다.")
                return 0
            with ReviewStore(args.db) as store:
                if args.review_action == "list":
                    records = store.list_gallery(args.gallery)
                    if args.ids_only:
                        records = list(dict.fromkeys(item["user_id"] for item in records))
                    elif args.post_ids_only:
                        records = [item["post_id"] for item in records]
                else:
                    records = store.for_user(args.gallery, args.user_id)
            if args.json:
                print(json.dumps(records, ensure_ascii=False, indent=2))
            elif args.review_action == "list":
                mode = "ids" if args.ids_only else "post_ids" if args.post_ids_only else "all"
                show_review_records(records, mode=mode)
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
                progress = SearchProgress(silent=args.silent)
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
                result = (client.comments(args.gallery, args.post_id, identities=True) if args.identities
                          else client.comments(args.gallery, args.post_id))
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
