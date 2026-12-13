"""Submit a single, user-confirmed DCInside web vote."""

from io import BytesIO
import re
import sys
import time
import unicodedata

from PIL import Image, ImageOps
from rich.color import Color
from rich.console import Console
from rich.style import Style
from rich.text import Text

from .client import Client, validate_gallery
from .errors import DCInsideError
from .parsing import BASE_URL, soup_of, text_of


def read_vote_form(html, gallery, post_id, direction):
    soup = soup_of(html)
    form = soup.select_one("#_view_form_")
    kind = "up" if direction == "U" else "down"
    button = soup.select_one(f'.btn_recom_{kind}[data-no="{post_id}"]')
    gallery_input = soup.select_one("input#id")
    if not (form and button and gallery_input and gallery_input.get("value") == gallery):
        raise DCInsideError("대상 게시글의 추천 화면을 확인할 수 없습니다.")
    if button.has_attr("disabled") or "on" in button.get("class", []):
        raise DCInsideError("이 글의 해당 투표는 이미 선택됐거나 사용할 수 없습니다.")
    fields = [(node["name"], node.get("value", "")) for node in form.select("input[type=hidden][name]")
              if not node.has_attr("disabled")]
    values = dict(fields)
    gallery_type = values.get("_GALLTYPE_")
    if gallery_type not in {"G", "M", "MI"} or not values.get("e_s_n_o"):
        raise DCInsideError("게시글의 갤러리 유형 또는 투표 요청 정보를 확인할 수 없습니다.")
    login_only = soup.select_one("#entrust_vote[value='1']")
    if login_only and values.get("is_login") != "Y":
        raise DCInsideError("이 갤러리는 로그인한 회원만 투표할 수 있습니다. 공식 페이지에서 투표하세요.")
    captcha = None
    setting = soup.select_one(f"#recommend_code_use_yn_{post_id}")
    if setting and setting.get("value") == "Y":
        scope = setting.get("data-use-type")
        if scope not in {"all", "recommend", "non_recommend"}:
            raise DCInsideError("이 글의 추천 코드 적용 범위를 확인할 수 없습니다.")
        if scope in {"all", "recommend" if direction == "U" else "non_recommend"}:
            image = soup.select_one(f"#kcaptcha_recommend_{post_id}")
            if image is None or image.get("data-type") != "recommend":
                raise DCInsideError("디시인사이드 추천 코드 이미지를 확인할 수 없습니다.")
            captcha = image["data-type"]
    return fields, gallery_type, captcha, text_of(soup, ".title_subject")


def _manual_dialog(image):
    """Display the original bitmap at a user-selected scale. No file or clipboard."""
    try:
        import tkinter as tk
        from tkinter import ttk
        from PIL import ImageTk
    except ImportError:
        return None
    root = None
    try:
        root = tk.Tk()
        root.withdraw()
        root.title("DCLI · 추천 코드 직접 입력")
        root.resizable(False, False)
        panel = ttk.Frame(root, padding=18)
        panel.pack()
        picture = ttk.Label(panel)
        picture.pack(pady=(0, 12))
        controls = ttk.Frame(panel)
        controls.pack()
        limit = min(6, (root.winfo_screenwidth() - 80) / image.width,
                    (root.winfo_screenheight() - 240) / image.height)
        if limit <= 0:
            return None

        def zoom(scale):
            width = max(1, round(image.width * min(limit, scale)))
            height = max(1, round(image.height * min(limit, scale)))
            bitmap = image.resize((width, height), Image.Resampling.LANCZOS)
            picture.bitmap = ImageTk.PhotoImage(bitmap, master=root)
            picture.configure(image=picture.bitmap)
            root.update_idletasks()
            x = max(0, (root.winfo_screenwidth() - root.winfo_reqwidth()) // 2)
            y = max(0, (root.winfo_screenheight() - root.winfo_reqheight()) // 2)
            root.geometry(f"+{x}+{y}")

        for scale in (1, 2, 4, 6):
            ttk.Button(controls, text=f"{scale}배", width=7,
                       command=lambda n=scale: zoom(n)).pack(side="left", padx=2)
        ttk.Label(panel, text="이미지에 표시된 추천 코드를 입력하세요.").pack(pady=(16, 4))
        entry = ttk.Entry(panel, justify="center", font=("Consolas", 16))
        entry.pack(fill="x")
        answer = ""

        def submit(event=None):
            nonlocal answer
            answer = entry.get().strip()
            root.quit()

        buttons = ttk.Frame(panel)
        buttons.pack(pady=(12, 0))
        ttk.Button(buttons, text="취소", command=root.quit).pack(side="left", padx=4)
        ttk.Button(buttons, text="투표 전송", command=submit).pack(side="left", padx=4)
        entry.bind("<Return>", submit)
        root.bind("<Escape>", lambda event: root.quit())
        root.protocol("WM_DELETE_WINDOW", root.quit)
        zoom(4)
        root.deiconify()
        root.lift()
        entry.focus_set()
        root.mainloop()
        return answer
    except (tk.TclError, OSError):
        return None
    finally:
        if root is not None:
            root.destroy()


def show_captcha(console, data):
    try:
        with Image.open(BytesIO(data)) as source:
            if source.width * source.height > 1_000_000:
                raise ValueError("image too large")
            rgba = source.convert("RGBA")
            background = Image.new("RGBA", rgba.size, "white")
            background.alpha_composite(rgba)
            image = background.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise DCInsideError("추천 코드 이미지를 읽을 수 없습니다.") from exc
    if sys.platform == "win32":
        answer = _manual_dialog(image)
        if answer is not None:
            return answer
    width = min(console.width - 2, image.width)
    if width < 25:
        raise DCInsideError("추천 코드를 표시하려면 터미널 너비를 늘리세요.")
    height = max(2, round(image.height * width / image.width / 2) * 2)
    if console.color_system:
        image = image.resize((width, height), Image.Resampling.LANCZOS)
        for y in range(0, height, 2):
            line = Text()
            for x in range(width):
                top = Color.from_rgb(*image.getpixel((x, y)))
                bottom = Color.from_rgb(*image.getpixel((x, y + 1)))
                line.append("▀", Style(color=top, bgcolor=bottom))
            console.print(line, no_wrap=True)
    else:
        image = ImageOps.autocontrast(image.convert("L")).resize((width, height // 2), Image.Resampling.LANCZOS)
        shades = "@%#*+=-:. "
        for y in range(image.height):
            console.print(Text("".join(shades[image.getpixel((x, y)) * 9 // 255] for x in range(width))))


def read_result(response):
    if response.headers.get("cf-mitigated") == "challenge" or "cf-turnstile" in response.text.lower():
        raise DCInsideError("디시인사이드에서 추가 인증을 요구합니다. 공식 페이지에서 안내를 확인하세요.")
    fields = response.text.strip().split("||")
    if response.status_code == 200 and len(fields) >= 2:
        if fields[0] == "true" and re.fullmatch(r"[0-9]+(?:,[0-9]{3})*", fields[1]):
            return int(fields[1].replace(",", ""))
        if fields[0] == "false":
            message = fields[2] if fields[1] == "nomember" and len(fields) > 2 else fields[1]
            message = "".join(c for c in message if not unicodedata.category(c).startswith("C")).strip()
            raise DCInsideError(f"디시인사이드가 투표를 거부했습니다. {message[:160]}")
    raise DCInsideError(f"투표 결과를 확인할 수 없습니다 (HTTP {response.status_code}). 게시물에서 결과를 확인하세요.")


def run(args):
    validate_gallery(args.gallery)
    if not args.check and (args.silent or not sys.stdin.isatty()):
        raise DCInsideError("투표를 하려면 대화형 터미널에서 실행하세요. 미리보기는 --check로 확인할 수 있습니다.")
    label = "개념 추천" if args.direction == "U" else "개념 비추천"
    console = Console()
    with Client() as client:
        page = client._page(args.gallery, "view", no=args.post_id)
        fields, gallery_type, captcha, title = read_vote_form(page.text, args.gallery, args.post_id, args.direction)
        console.print(Text(f"{label} · {args.gallery} #{args.post_id} {title}".rstrip()))
        console.print(Text(page.url), soft_wrap=True)
        console.print("추천 코드 입력 필요" if captcha else "페이지에 추천 코드 입력 요구 없음")
        if args.check:
            return 0
        token = next((cookie.value for cookie in client.session.cookies
                      if cookie.name == "ci_c" and cookie.domain.lstrip(".") in {"dcinside.com", "gall.dcinside.com"}), None)
        if not token:
            raise DCInsideError("투표용 세션 정보를 확인할 수 없습니다. 페이지 접근 상태를 확인하세요.")
        headers = {"Origin": BASE_URL, "Referer": page.url, "X-Requested-With": "XMLHttpRequest"}
        try:
            if input("이 글에 투표할까요? [y/N] ").strip().casefold() != "y":
                console.print("투표를 취소했습니다.")
                return 0
            code = ""
            if captcha:
                image = client._request("GET", BASE_URL + "/kcaptcha/image_v3/", headers={"Referer": page.url},
                                        params={"gall_id": args.gallery, "kcaptcha_type": captcha,
                                                "_GALLTYPE_": gallery_type, "time": time.time_ns() // 1_000_000},
                                        allow_redirects=False)
                if image.status_code != 200 or len(image.content) > 1024 * 1024:
                    raise DCInsideError("추천 코드 이미지를 가져오지 못했습니다.")
                code = show_captcha(console, image.content)
                if code is None:
                    code = input("이미지에 표시된 추천 코드 입력 (빈 입력은 취소) ").strip()
                if not code:
                    console.print("투표를 취소했습니다.")
                    return 0
                if not code.isprintable():
                    raise DCInsideError("추천 코드를 한 줄로 입력하세요.")
        except EOFError:
            raise DCInsideError("투표 입력이 중단되었습니다.") from None
        cookie_name = f"{args.gallery}{args.post_id}_Firstcheck"
        if args.direction == "D":
            cookie_name += "_down"
        client.session.cookies.set(cookie_name, "Y", domain="gall.dcinside.com", path="/")
        fields.extend([("ci_t", token), ("id", args.gallery), ("no", str(args.post_id)),
                       ("mode", args.direction), ("code_recommend", code), ("_GALLTYPE_", gallery_type),
                       ("link_id", args.gallery)])
        response = client._request("POST", BASE_URL + "/board/recommend/vote", data=fields, headers=headers,
                                   allow_redirects=False)
        updated = read_result(response)
    console.print(f"{label} 완료 · {updated:,}개")
    return 0
