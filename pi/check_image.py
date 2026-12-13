"""Read-only smoke test using the Pi monitor's LAN model and preprocessing."""
from io import BytesIO
from pathlib import Path
import argparse
import os
from time import monotonic

from PIL import Image, ImageDraw
import requests

from dcinside_cli.ai_admin import LAN_MODEL, LLAMA_KEY_ENV, LocalModel
from dcinside_cli.ai_automation import MediaReview
from dcinside_cli.ai_rules import load
from monitor import LAN_READ_TIMEOUT, load_key


class Fixture:
    def image(self, url, referer):
        if url:
            return Path(url).read_bytes()
        sprite = Image.new("RGB", (32, 32), "#bfdff5")
        draw = ImageDraw.Draw(sprite)
        draw.rectangle((5, 13, 26, 25), fill="#884422", outline="#241709")
        draw.polygon([(5, 13), (5, 5), (11, 10), (16, 4), (21, 10), (26, 5), (26, 13)], fill="#eab732")
        for x in (10, 20):
            draw.rectangle((x, 16, x+1, 19), fill="black")
        buf = BytesIO()
        sprite.resize((512, 512), Image.Resampling.NEAREST).save(buf, "PNG")
        return buf.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, nargs="?")
    args = parser.parse_args()
    load_key()
    profile = load("lobotomycorporation")
    with requests.Session() as session:
        session.trust_env = False
        session.headers["Authorization"] = "Bearer " + os.environ[LLAMA_KEY_ENV]
        model = LocalModel(session, profile.model or LAN_MODEL, request_timeout=(3, LAN_READ_TIMEOUT))
        model.check_ready()
        start = monotonic()
        verdict = MediaReview(Fixture(), model).classify("fixture", args.file)
        print(f"{model.name} | {verdict} | {monotonic()-start:.2f}s")
        if not args.file and verdict != "clear":
            raise SystemExit("Unexpected result for synthetic sprite")


if __name__ == "__main__":
    main()
