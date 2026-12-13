"""Private SSH terminal running inside a persistent GNU screen session."""
import os
import sys
from getpass import getpass
from pathlib import Path

from dcinside_cli.ai_admin_tui import AIAdminApp
from dcinside_cli.ai_admin import LLAMA_KEY_ENV
from dcinside_cli.cli import make_parser
from dcinside_cli.moderation_login import Credentials


LAN_READ_TIMEOUT = 180


def load_key():
    key = Path("lan.key")
    if key.is_file() and not key.stat().st_mode & 0o077:
        os.environ[LLAMA_KEY_ENV] = key.read_text().strip()
    return key


def main():
    os.umask(0o077)
    args = make_parser().parse_args(["ai-admin", "--backend", "lan", "--no-toast"])
    args.pi_session = True
    args.lan_read_timeout = LAN_READ_TIMEOUT
    args.silent = False
    key = load_key()
    if "--menu" in sys.argv:
        choice = input("Enter 미리보기 / 1 관리 계정으로 실제 적용 / 2 LAN 키 설정 > ").strip()
        if choice == "1":
            uid = input("관리 계정 식별 코드 > ").strip()
            password = getpass("비밀번호 (이번 세션에만 사용) > ")
            if uid and password:
                args.session_credentials = Credentials(uid, password)
                args.apply = True
        elif choice == "2":
            token = getpass("LAN 모델 API 키 > ").strip()
            if token:
                key.write_text(token)
                key.chmod(0o600)
                os.environ[LLAMA_KEY_ENV] = token
    AIAdminApp(args).run()
    os.execv(sys.executable, [sys.executable, __file__, "--menu"])


if __name__ == "__main__":
    main()
