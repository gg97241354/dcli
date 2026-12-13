import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from dcinside_cli import agent_mcp
from dcinside_cli.agent_moderation import AdminTools, admin_tools
from dcinside_cli.errors import DCInsideError
from dcinside_cli.moderation import BlockSubmissionUnknown


class AgentModerationTests(unittest.TestCase):
    def setUp(self):
        self.admin = AdminTools()
        self.name = "moderation_delete_posts"
        self.schema = admin_tools(agent_mcp.tool, agent_mcp.GALLERY, agent_mcp.POST, agent_mcp.LIMIT)
        self.args = {"gallery": "testgallery", "post_ids": [123], "justification": "게시판 규칙 위반 확인",
                     "request_id": "20975d73-ffe9-469c-8556-b1c818327001"}

    def test_writes_require_id_and_justification_with_no_bypass(self):
        for name, tool in self.schema.items():
            if tool["annotations"]["readOnlyHint"]:
                continue
            with self.subTest(name=name):
                schema = tool["inputSchema"]
                self.assertTrue({"request_id", "justification"} <= set(schema["required"]))
                self.assertFalse(schema["additionalProperties"])
        for extra in ({"post_ids": [123, 123]}, {"post_ids": [True]}, {"skip_risk": True}):
            with self.assertRaises(ValueError):
                agent_mcp.arguments(self.name, self.args | extra, self.schema)

    def test_read_uses_authenticated_session_without_submission(self):
        session = Mock()
        with patch.object(self.admin, "session", return_value=session), patch.object(
            self.admin, "read", return_value={"management_access": True},
        ), patch.object(self.admin, "write") as write:
            self.assertTrue(self.admin.call("moderation_access", {"gallery": "testgallery"})["management_access"])
            write.assert_not_called()
            session.close.assert_called_once()

    def test_login_and_permission_errors_stop_before_submission(self):
        for method in ("session", "prepare"):
            with self.subTest(method=method), patch.object(
                self.admin, "session", return_value=Mock(),
            ), patch.object(self.admin, method, side_effect=DCInsideError("권한 없음")), patch(
                "dcinside_cli.agent_moderation.moderation._submit_posts",
            ) as submit:
                self.assertEqual(self.admin.process(self.name, self.args)["status"], "not_submitted")
                submit.assert_not_called()

    def test_approved_request_with_unknown_response_is_never_replayed(self):
        submit = Mock(side_effect=BlockSubmissionUnknown("서버 반영 미확인"))
        with tempfile.TemporaryDirectory() as directory, patch.object(
            self.admin, "journal_path", return_value=Path(directory) / "mcp.sqlite3",
        ), patch.object(self.admin, "session", return_value=Mock()), patch.object(
            self.admin, "prepare", return_value=submit,
        ):
            first = self.admin.call(self.name, self.args)
            self.assertEqual(first["status"], "unknown")
            self.assertEqual(self.admin.call(self.name, self.args), first)
            self.assertEqual(self.admin.call("moderation_status", self.args), first)
            with self.assertRaises(DCInsideError):
                self.admin.call(self.name, self.args | {"post_ids": [321]})
            submit.assert_called_once()

    def test_changed_post_is_held_before_submission(self):
        args = self.args | {"gallery_type": "minor"}
        target = Mock(post_id=123, title="title", user_id="account", protected=False, single_delete=False)
        post = {"post_id": 123, "title": "title", "user_id": "account", "subject": "일반", "time": "time",
                "content": "x" * 2000 + "old", "content_blocks": [], "video_urls": []}
        with patch.object(self.admin, "session", return_value=Mock()), patch(
            "dcinside_cli.agent_moderation.moderation.verify_management_access",
        ), patch("dcinside_cli.agent_moderation.moderation.read_target_page",
                 return_value=(target, Mock())), patch(
            "dcinside_cli.agent_moderation.parse_post", side_effect=[post, post | {"content": "x" * 2000 + "new"}],
        ), patch(
            "dcinside_cli.agent_moderation.moderation._submit_posts",
        ) as submit:
            self.assertEqual(self.admin.process(self.name, args)["status"], "failed")
            submit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
