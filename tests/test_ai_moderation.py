from contextlib import nullcontext
from io import StringIO
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from rich.console import Console

from dcinside_cli.ai_admin import model_jpeg
from dcinside_cli.ai_dashboard import Dashboard, make_thumbnail
from dcinside_cli.ai_moderation import Candidate, manager_history, review_candidate
from dcinside_cli.errors import DCInsideError


TARGET = "https://gall.dcinside.com/mgallery/board/view/?id=sample&no=123"


class ModerationTests(unittest.TestCase):
    def setUp(self):
        self.candidate = Candidate("sample", 123, "fixture", "표본", TARGET, "same_sex_suggestive_photo")
        self.auth = SimpleNamespace(session=Mock())
        self.show = Mock(return_value=True)

    def review(self, *, approve=True):
        return review_candidate(self.candidate, approve=approve, stopping=lambda: False, show=self.show)

    def test_user_decline_stops_before_submission(self):
        self.show.return_value = False
        with (patch("dcinside_cli.ai_moderation.open_block_session", return_value=nullcontext(self.auth)),
              patch("dcinside_cli.ai_moderation.manager_history", return_value=([], False)),
              patch("dcinside_cli.ai_moderation._verify_block_post", return_value=TARGET),
              patch("dcinside_cli.ai_moderation._submit_block") as submit):
            self.assertEqual(self.review(), ("차단 승인 취소", False))
        submit.assert_not_called()
        self.assertIn("ㄹㄹㄱㄹ", self.show.call_args.args[0])

    def test_missing_permission_never_opens_approval(self):
        with (patch("dcinside_cli.ai_moderation.open_block_session", side_effect=DCInsideError("권한 없음")),
              patch("dcinside_cli.ai_moderation._submit_block") as submit):
            with self.assertRaisesRegex(DCInsideError, "권한"):
                self.review()
        self.show.assert_not_called()
        submit.assert_not_called()

    def test_active_block_and_history_only_are_read_only(self):
        rows = [{"status": "차단 중", "duration": "31일", "processed_at": "12.01", "reason": "도배"}]
        with (patch("dcinside_cli.ai_moderation.open_block_session", return_value=nullcontext(self.auth)),
              patch("dcinside_cli.ai_moderation._block_history_pages", return_value=iter([rows])) as pages,
              patch("dcinside_cli.ai_moderation._submit_block") as submit):
            self.assertEqual(self.review(), ("이미 차단 중", True))
        self.assertEqual(pages.call_args.kwargs["user_id"], "fixture")
        submit.assert_not_called()
        self.assertIn("도배", self.show.call_args.args[0])
        with (patch("dcinside_cli.ai_moderation.open_block_session", return_value=nullcontext(self.auth)),
              patch("dcinside_cli.ai_moderation.manager_history", return_value=([], False)),
              patch("dcinside_cli.ai_moderation._submit_block") as submit):
            self.assertEqual(self.review(approve=False), ("공식 차단 내역 확인 완료", False))
        submit.assert_not_called()
        self.assertEqual(self.show.call_args.kwargs, {})

    def test_approved_submission_rechecks_existing_status_and_permission(self):
        with (patch("dcinside_cli.ai_moderation.open_block_session", return_value=nullcontext(self.auth)),
              patch("dcinside_cli.ai_moderation.manager_history", return_value=([], False)) as history,
              patch("dcinside_cli.ai_moderation._verify_block_post", return_value=TARGET) as verify,
              patch("dcinside_cli.ai_moderation._management_page"),
              patch("dcinside_cli.ai_moderation._check_block_permission") as permission,
              patch("dcinside_cli.ai_moderation._gallery_csrf", return_value="token"),
              patch("dcinside_cli.ai_moderation._submit_block") as submit):
            self.assertEqual(self.review(), ("6시간 차단 완료 · ㄹㄹㄱㄹ", True))
            self.assertEqual(history.call_count, 2)
            self.assertEqual(verify.call_count, 2)
            permission.assert_called_once()
            fields = submit.call_args.args[2]
            self.assertEqual((fields["nos[]"], fields["avoid_hour"], fields["avoid_reason_txt"]), (123, 6, "ㄹㄹㄱㄹ"))
            self.assertEqual((fields["del_chk"], fields["avoid_type_chk"]), (0, 0))
            history.side_effect = [([], False), ([], True)]
            submit.reset_mock()
            self.assertEqual(self.review(), ("이미 차단 중", True))
            submit.assert_not_called()

    def test_guest_cannot_use_exact_id_based_moderation(self):
        guest = Candidate("sample", 123, None, "표본", TARGET, "feces_photo")
        with (patch("dcinside_cli.ai_moderation.open_block_session") as login,
              self.assertRaisesRegex(DCInsideError, "식별 코드")):
            review_candidate(guest, approve=True, stopping=lambda: False, show=self.show)
        login.assert_not_called()

    def test_thumbnail_is_small_and_can_be_hidden(self):
        preview = make_thumbnail(model_jpeg(Image.new("RGB", (256, 144), "green")))
        self.assertEqual((len(preview), len(preview[0])), (12, 20))
        dashboard = Dashboard("sample", "fixture")
        dashboard.offer(Candidate("sample", 123, "fixture", "표본", TARGET, "feces_photo", thumbnail=preview))
        output = StringIO()
        console = Console(file=output, width=76)
        console.print(dashboard.render(moderation=True))
        self.assertEqual(output.getvalue().count("▀"), 120)
        dashboard.preview_enabled = False
        output.seek(0)
        output.truncate()
        console.print(dashboard.render(moderation=True))
        self.assertNotIn("▀", output.getvalue())
