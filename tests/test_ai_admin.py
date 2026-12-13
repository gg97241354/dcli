from contextlib import redirect_stdout
from io import BytesIO, StringIO
from queue import Empty, Queue
from pathlib import Path
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image
import requests

from dcinside_cli.ai_admin import LLAMA_API, LocalModel, PostReviewer, ReviewJob, ReviewQueue, eligible_for_text, public_activity, run
from dcinside_cli.ai_dashboard import Dashboard
from dcinside_cli.ai_runtime import EmbeddedLlama
from dcinside_cli.ai_admin import IMAGE_RULE
from dcinside_cli.ai_gif import frame_sheet, gif_samples
from dcinside_cli.ai_video import VIDEO_TILE_SIZE, video_samples
from dcinside_cli.errors import DCInsideError
from dcinside_cli.parsing import Entry, parse_entries, parse_post


def sample_gif(durations, size=(32, 24)):
    frames = [Image.new("RGB", size, color) for color in ("red", "green", "blue", "yellow", "black")[:len(durations)]]
    with BytesIO() as output:
        frames[0].save(output, format="GIF", save_all=True, append_images=frames[1:], duration=durations, loop=0)
        return output.getvalue()


class AiAdminTest(unittest.TestCase):
    def test_watch_queues_a_late_post_once_and_keeps_the_cursor_at_the_highest_number(self):
        db = Mock()
        client = Mock()
        client.review_entries.return_value = [Entry(1, 100, "baseline", None)]
        first = Entry(1, 102, "first visible", None)
        late = Entry(1, 101, "late", None)
        client.review_entries_after.side_effect = [[first], [first, late], [first, late]]
        args = SimpleNamespace(gallery="lobotomycorporation", db=None, no_toast=True, json=True,
                               rules_only=True, model="unused", post=None, silent=False, interval=1)
        with (patch("dcinside_cli.ai_admin.sqlite3.connect", return_value=db),
              patch("dcinside_cli.ai_admin.Client") as client_type,
              patch("dcinside_cli.ai_admin.Thread"), patch.object(ReviewQueue, "put") as enqueue,
              patch("dcinside_cli.ai_admin.time.sleep", side_effect=[None, None, KeyboardInterrupt]),
              redirect_stdout(StringIO()) as out):
            client_type.return_value.__enter__.return_value = client
            self.assertEqual(run(args), 130)
        self.assertEqual([call.args[0].entry.post_id for call in enqueue.call_args_list], [102, 101])
        self.assertEqual([call.args[1] for call in client.review_entries_after.call_args_list], [100, 102, 102])
        self.assertIn("새 글 1개 접수 · #101", out.getvalue())

    def test_gallery_switch_keeps_old_gallery_on_failure_and_starts_fresh_on_success(self):
        client = Mock()
        item = Entry(1, 101, "old", None)
        client.review_entries.side_effect = ([Entry(1, 100, "baseline", None)],
                                             DCInsideError("갤러리를 확인할 수 없습니다."),
                                             [Entry(1, 99, "new baseline", None)])
        client.review_entries_after.side_effect = ([item], [], [Entry(1, 101, "new", None)], KeyboardInterrupt)
        keys = iter("gmissing\rglimbuscompanx\by\r")
        keyboard = Mock()
        keyboard.kbhit.return_value = True
        keyboard.getwch.side_effect = keys
        events = Queue()
        jobs = ReviewQueue(events)
        args = SimpleNamespace(gallery=None, db=None, no_toast=True, json=False,
                               rules_only=True, model=None, post=None, silent=False, interval=1)
        with (patch("dcinside_cli.ai_admin.sqlite3.connect"),
              patch("dcinside_cli.ai_admin.Client") as client_type,
              patch("dcinside_cli.ai_admin.Console") as console,
              patch("dcinside_cli.ai_admin.Live") as live,
              patch("dcinside_cli.ai_admin.console_keyboard", return_value=keyboard),
              patch("dcinside_cli.ai_admin.Thread"),
              patch("dcinside_cli.ai_admin.ReviewQueue", return_value=jobs)):
            client_type.return_value.__enter__.return_value = client
            console.return_value.is_terminal = True
            keyboard.kbhit.side_effect = [True] * len("gmissing\rglimbuscompanx\by\r") + [False]
            with patch("dcinside_cli.ai_admin.time.sleep", side_effect=KeyboardInterrupt):
                self.assertEqual(run(args), 130)
        self.assertEqual([call.args for call in client.review_entries.call_args_list],
                         [("lobotomycorporation",), ("missing",), ("limbuscompany",)])
        self.assertEqual([call.args for call in client.review_entries_after.call_args_list],
                         [("lobotomycorporation", 100), ("lobotomycorporation", 101), ("limbuscompany", 99)])
        job = jobs.get_nowait()
        self.assertEqual((job.scope.gallery, job.entry.title), ("limbuscompany", "new"))
        self.assertTrue(jobs.empty())
        self.assertEqual(job.scope.received, 1)
        self.assertTrue(any("전환 실패" in str(line) for call in live.return_value.update.call_args_list
                            for line in call.args[0].renderable.renderables))

    def test_gallery_prompt_can_be_cancelled(self):
        dashboard = Dashboard("lobotomycorporation", "fixture")
        for key in "Glimbuscompany\x1b":
            self.assertIsNone(dashboard.gallery_key(key))
        self.assertIsNone(dashboard.gallery_input)
        self.assertEqual(dashboard.gallery, "lobotomycorporation")

    def test_no_attachments_or_public_counts_still_produces_post_completion_status(self):
        client = Mock()
        client.post.return_value = {
            "title": "표본", "source_url": "https://gall.dcinside.com/", "user_id": "sample",
            "is_guest": False, "dcinside_ai_image": False, "content_blocks": [],
        }
        client.session.get.return_value.status_code = 403
        db = Mock()
        db.execute.return_value.fetchone.return_value = None
        args = SimpleNamespace(gallery="lobotomycorporation", db=None, no_toast=True, json=True, backend="lan",
                               rules_only=False, model="unused", post=103, silent=False, interval=1)
        with (patch("dcinside_cli.ai_admin.sqlite3.connect", return_value=db),
              patch("dcinside_cli.ai_admin.LocalModel") as model, patch("dcinside_cli.ai_admin.Client") as client_type,
              redirect_stdout(StringIO()) as out):
            client_type.return_value.__enter__.return_value = client
            self.assertEqual(run(args), 0)
        model.return_value.classify.assert_not_called()
        self.assertIn('"code": "post_processed"', out.getvalue())
        self.assertIn('"processed": 1, "incomplete": 1', out.getvalue())
        self.assertIn("본문 보류(공개 갤로그 건수 미확인) · 검사 대상 첨부 없음", out.getvalue())

    def test_gif_sampling_uses_elapsed_time_and_downscales(self):
        frames, truncated = gif_samples(sample_gif([1000] * 5, (640, 360)))
        self.assertFalse(truncated)
        self.assertEqual([frame.size for frame in frames], [(256, 144)] * 5)
        self.assertEqual([frame.getpixel((0, 0))[:3] for frame in frames],
                         [(255, 0, 0), (0, 128, 0), (0, 0, 255), (255, 255, 0), (0, 0, 0)])
        frames, truncated = gif_samples(sample_gif([500, 500, 200, 800, 350]))
        self.assertFalse(truncated)
        self.assertEqual([frame.getpixel((0, 0))[:3] for frame in frames], [(255, 0, 0), (0, 0, 255), (0, 0, 0)])

    def test_gif_budget_reports_partial_timeline_only_when_frames_remain(self):
        with patch("dcinside_cli.ai_gif.MAX_GIF_FRAMES", 2):
            self.assertFalse(gif_samples(sample_gif([1000] * 2))[1])
            frames, truncated = gif_samples(sample_gif([1000] * 3))
        self.assertTrue(truncated)
        self.assertEqual(len(frames), 2)

    def test_gif_sheet_keeps_attachment_groups_on_separate_rows(self):
        red = Image.new("RGBA", (16, 16), "red")
        green = Image.new("RGBA", (16, 16), "green")
        sheet = frame_sheet([[red, red, red, red, red], [green]])
        self.assertEqual(sheet.size, (768, 768))
        self.assertEqual(sheet.getpixel((128, 128)), (255, 0, 0))
        self.assertEqual(sheet.getpixel((128, 640)), (0, 128, 0))

    def test_backlog_alert_rearms_only_below_threshold(self):
        alerts = Queue()
        jobs = ReviewQueue(alerts)
        scope = Dashboard("lobotomycorporation", "fixture")
        for index in range(9):
            jobs.put_nowait(ReviewJob(scope, Entry(1, index, "", None)))
        with self.assertRaises(Empty):
            alerts.get_nowait()
        jobs.put_nowait(ReviewJob(scope, Entry(1, 9, "", None)))
        jobs.put_nowait(ReviewJob(scope, Entry(1, 10, "", None)))
        self.assertEqual(alerts.get_nowait(), (scope, 10))
        jobs.get_nowait()
        with self.assertRaises(Empty):
            alerts.get_nowait()
        jobs.get_nowait()
        jobs.put_nowait(ReviewJob(scope, Entry(1, 11, "", None)))
        self.assertEqual(alerts.get_nowait(), (scope, 10))

    def test_media_icons_prioritize_media_and_preserve_fifo_by_post_number(self):
        rows = "".join(
            f'<tr><td class="gall_tit"><a href="/board/view/?id=sample&amp;no={number}">'
            f'<em class="icon_img {icon}"></em>title</a></td></tr>'
            for number, icon in [(3, "icon_movie"), (2, "icon_recomimg"), (1, "icon_txt")]
        )
        entries = parse_entries(f'<table class="gall_list">{rows}</table>', "sample", 1)
        self.assertNotIn("has_media", entries[0].to_dict())
        jobs = ReviewQueue(Queue())
        scope = Dashboard("sample", "fixture")
        for entry in reversed(entries):
            jobs.put(ReviewJob(scope, entry))
        self.assertEqual([jobs.get_nowait().entry.post_id for _ in entries], [2, 3, 1])

    def test_embedded_backend_rejects_cpu_model_weights(self):
        engine = EmbeddedLlama()
        sample = "offloaded 36/36 layers to GPU\nCPU_Mapped model buffer size = 120.00\n"
        engine.read_startup(StringIO(sample + "mtmd_backends: using CUDA0 backend\n"))
        self.assertFalse(engine.gpu_ready.is_set())
        engine.cpu_weights = False
        engine.read_startup(StringIO("offloaded 36/36 layers to GPU\nmtmd_backends: using CUDA0 backend\n"))
        self.assertTrue(engine.gpu_ready.is_set())
        command = engine.command(8192)
        self.assertIn("CUDA0", command)
        self.assertEqual(command[command.index("--host") + 1], "127.0.0.1")

    def test_llama_chat_disables_thinking_and_sends_images_as_data_urls(self):
        session = Mock()
        session.post.return_value.status_code = 200
        session.post.return_value.json.return_value = {"choices": [{"message": {"content": '{"category":"clear"}'}}]}
        model = LocalModel(session, "gemma4:12b")
        self.assertEqual(model.classify("Review", ("explicit_photo",), image="mock-image"), "clear")
        self.assertEqual(session.post.call_args.args, (LLAMA_API + "/chat/completions",))
        request = session.post.call_args.kwargs
        self.assertFalse(request["allow_redirects"])
        self.assertEqual(request["json"]["chat_template_kwargs"], {"enable_thinking": False})
        self.assertEqual(request["json"]["model"], "gemma4:12b")
        self.assertEqual(request["json"]["messages"][1]["content"][1]["image_url"]["url"],
                         "data:image/jpeg;base64,mock-image")
        session.get.return_value.status_code = 401
        with self.assertRaisesRegex(DCInsideError, "DCINSIDE_LLAMA_API_KEY"):
            model.check_ready()

    def test_activity_gate_and_public_counts(self):
        self.assertEqual(public_activity("<h2>게시글 (201)</h2><h3>댓글(1,001)</h3>"), (201, 1001))
        self.assertEqual(public_activity('<a class="tit">게시물 <span>(201)</span></a><h3>댓글(1,001)</h3>'),
                         (201, 1001))
        self.assertIsNone(public_activity("<h2>게시물(10)</h2>"))
        self.assertIsNone(public_activity("<h2>게시글(10)</h2><p>비공개</p>"))
        guest = {"is_guest": True}
        member = {"is_guest": False}
        for post, counts, expected in (
            (guest, None, True), (member, None, False), (member, (50, 150), True),
            (member, (100, 101), False), (member, (101, 100), True), (member, (150, 150), False),
        ):
            with self.subTest(counts=counts):
                self.assertEqual(eligible_for_text(post, counts), expected)

    def test_model_list_distinguishes_timeout_and_invalid_response(self):
        session = Mock()
        model = LocalModel(session, "gemma4-12b")
        session.get.side_effect = requests.ConnectTimeout()
        with self.assertRaisesRegex(DCInsideError, "응답 시간 초과"):
            model.check_ready()
        session.get.side_effect = None
        session.get.return_value.status_code = 200
        session.get.return_value.json.return_value = {"data": "invalid"}
        with self.assertRaisesRegex(DCInsideError, "응답 형식"):
            model.check_ready()

    def test_checks_are_independent_and_only_alert_on_matches(self):
        html = """<div class="gallview_head"><span class="title_subject">표본</span>
                  <div class="gall_writer" data-uid="demo"></div></div>
                  <div class="write_div">본문<img class="ai_img" src="/sample.png">
                  <img class="written_dccon" src="/dccon.png"></div>"""
        self.assertNotIn("dcinside_ai_image", parse_post(html, "lobotomycorporation", 1))
        post = parse_post(html, "lobotomycorporation", 1, public_signals=True)
        post["source_url"] = "https://gall.dcinside.com/mgallery/board/view/?id=lobotomycorporation&no=1"
        with BytesIO() as image:
            Image.new("RGB", (10, 10), "white").save(image, format="PNG")
            client = Mock()
            client.image.return_value = image.getvalue()
        client.post.return_value = post
        client.session.get.return_value.status_code = 403
        model = Mock(retry_at=0)
        model.classify.return_value = (("배설물", "feces_photo"), ("성인물", "drawn_adult"))
        emit = Mock()
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE records(gallery, user_id)")
        db.execute("INSERT INTO records VALUES ('projectnike', 'demo')")
        review = PostReviewer(client, db, model, emit)
        steps = review.review_steps("lobotomycorporation", 1, progress=True)
        next(steps)
        client.image.assert_not_called()
        self.assertEqual([call.args[1] for call in emit.call_args_list],
                         ["projectnike", "dcinside_ai_image"])
        list(steps)
        self.assertEqual([call.args[1] for call in emit.call_args_list],
                         ["projectnike", "dcinside_ai_image", "image_preparing",
                          "llm_started", "llm_finished", "feces_photo",
                          "drawn_adult", "text_preparing", "activity"])
        self.assertEqual(client.image.call_count, 1)
        self.assertEqual(model.classify.call_count, 1)
        self.assertTrue(model.classify.call_args.kwargs["image"])

    def test_post_batches_only_two_gifs_per_model_call_and_preserves_static_images(self):
        client = Mock()
        client.post.return_value = {
            "title": "표본", "source_url": "https://gall.dcinside.com/", "user_id": None,
            "is_guest": False, "dcinside_ai_image": False,
            "content_blocks": [{"type": "image", "url": str(index)} for index in range(1, 5)],
        }
        gif = sample_gif([1000] * 5)
        with BytesIO() as png:
            Image.new("RGB", (10, 10), "white").save(png, format="PNG")
            client.image.side_effect = [gif, png.getvalue(), gif, gif]
        model = Mock(retry_at=0)
        clear = (("배설물", "clear"), ("성인물", "clear"))
        model.classify.side_effect = [clear, (("배설물", "feces_photo"), clear[1]), clear]
        emit = Mock()
        steps = PostReviewer(client, Mock(), model, emit).review_steps("lobotomycorporation", 1)
        next(steps)
        client.image.assert_not_called()
        list(steps)
        self.assertEqual(client.image.call_count, 4)
        self.assertEqual(model.classify.call_count, 3)
        self.assertNotIn("contact sheet", model.classify.call_args_list[0].args[0])
        self.assertIn("contact sheet", model.classify.call_args_list[1].args[0])
        self.assertIn("contact sheet", model.classify.call_args_list[2].args[0])
        self.assertEqual(emit.call_args.args[:3], ("alert", "feces_photo", "첨부 1·3번 GIF · 대표 프레임 10장"))

    def test_moderation_offers_exact_evidence_and_reuses_checked_image(self):
        client, model, emit, offer = Mock(), Mock(retry_at=0), Mock(), Mock()
        target = "https://gall.dcinside.com/mgallery/board/view/?id=sample&no=1"
        client.post.return_value = {
            "title": "표본", "source_url": target, "user_id": "fixture", "is_guest": False,
            "dcinside_ai_image": False, "content_blocks": [{"type": "image", "url": "/fixture.png"}],
        }
        with BytesIO() as image:
            Image.new("RGB", (32, 32), "blue").save(image, format="PNG")
            client.image.return_value = image.getvalue()
        client.session.get.return_value.status_code = 403
        model.classify.return_value = (("배설물", "clear"), ("성인물", "same_sex_suggestive_photo"))
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE records(gallery, user_id, post_id)")
            db.execute("INSERT INTO records VALUES ('projectnike', 'fixture', 42)")
            list(PostReviewer(client, db, model, emit).review_steps("sample", 1, offer=offer))
        history, attachment = (call.args[0] for call in offer.call_args_list)
        self.assertEqual((history.category, history.user_id), ("projectnike", "fixture"))
        self.assertTrue(history.evidence_url.endswith("no=42"))
        self.assertEqual(attachment.policy, ("6h", "ㄹㄹㄱㄹ"))
        self.assertEqual(len(attachment.thumbnail), 12)
        client.image.assert_called_once()

    def test_post_extracts_official_video_tags_and_checks_each_video_separately(self):
        url = "https://dcimg1.dcinside.com/viewimage.php?example=1"
        other = "https://dcimg1.dcinside.com/viewimage.php?example=2"
        html = f'''<div class="gallview_head"><span class="title_subject">표본</span></div>
                   <div class="write_div"><video data-src="{url}&amp;original=gif"><source src="{url}" type="video/mp4"></video>
                   <video><source src="{other}"></video><video src="{url}"></video></div>'''
        post = parse_post(html, "lobotomycorporation", 1, public_signals=True)
        self.assertEqual(post["video_urls"], [url, other])
        post["source_url"] = "https://gall.dcinside.com/mgallery/board/view/?id=lobotomycorporation&no=1"
        client, model, emit = Mock(), Mock(retry_at=0), Mock()
        client.post.return_value = post
        model.classify.return_value = (("배설물", "clear"), ("성인물", "clear"))
        steps = PostReviewer(client, Mock(), model, emit).review_steps("lobotomycorporation", 1)
        with patch("dcinside_cli.ai_admin.video_samples", return_value=([Image.new("RGB", (8, 8), "red")], False)) as decode:
            next(steps)
            decode.assert_not_called()
            next(steps)
            self.assertEqual(decode.call_count, 1)
            model.classify.assert_not_called()
            list(steps)
        self.assertEqual(model.classify.call_count, 2)
        self.assertEqual([call.args[1] for call in decode.call_args_list], [url, other])

    def test_one_image_request_returns_separate_results_and_checks_exposure(self):
        import json

        for exposure, expected in (("yes", "explicit_photo"), ("uncertain", "uncertain"),
                                    ("no", "same_sex_suggestive_photo")):
            with self.subTest(exposure=exposure):
                session = Mock()
                session.post.return_value.status_code = 200
                content = json.dumps({"feces": "feces_photo", "sexual": "same_sex_suggestive_photo",
                                      "explicit_photo_evidence": exposure})
                session.post.return_value.json.return_value = {"choices": [{"message": {"content": content}}]}
                model = LocalModel(session, "gemma4-12b")
                self.assertEqual(model.classify(IMAGE_RULE, image="fixture", image_review=True),
                                 (("배설물", "feces_photo"), ("성인물", expected)))
                session.post.assert_called_once()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_video_sampling_decodes_local_mp4_and_bounds_frame_size(self):
        with TemporaryDirectory() as directory:
            video = Path(directory) / "sample.mp4"
            subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
                            "color=c=red:s=640x360:r=10:d=2.2", "-c:v", "mpeg4", str(video)],
                           check=True, timeout=15, capture_output=True)
            with patch("dcinside_cli.ai_video.download_media", return_value=video.read_bytes()):
                frames, partial = video_samples(Mock(), "https://dcimg1.dcinside.com/test.mp4", "https://gall.dcinside.com/")
        self.assertFalse(partial)
        self.assertEqual(len(frames), 3)
        self.assertEqual([frame.size for frame in frames], [(VIDEO_TILE_SIZE, 216)] * 3)
