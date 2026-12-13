from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from queue import SimpleQueue
import sqlite3
from threading import Event
import unittest
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup

from dcinside_cli.ai_action_log import ActionDetails, action_message
from dcinside_cli.ai_automation import (
    BLOCKED_ICON_HASHES, ActionLog, CommentScanInterrupted, Manager, MediaReview, Scan, banned_icons, review_cycle,
    scan_periodically, watch_new_posts,
)
from dcinside_cli.errors import DCInsideError
from dcinside_cli.moderation import BlockSubmissionUnknown
from dcinside_cli.parsing import Entry, parse_comment_payload


def example_comment(host="dcimg5.dcinside.com", uid="commenter"):
    return parse_comment_payload({"comments": [{
        "name": "작성자", "no": "19", "c_no": "2", "user_id": uid,
        "memo": f'<video class="written_dccon"><source src="https://{host}/dccon.php?no=testcode"></video>',
    }]}, "test", 42, include_user_id=True)[0]


class AutomationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(BLOCKED_ICON_HASHES, {sha256(b"testcode").hexdigest(): "175802"}))

    def test_package_code_accepts_official_video_and_rejects_copied_code(self):
        self.assertEqual(Counter(BLOCKED_ICON_HASHES.values()), {"175802": 72, "173164": 71, "173163": 41})
        self.assertEqual(banned_icons(example_comment()), {"175802"})
        self.assertEqual(banned_icons(example_comment("example.org")), set())
        self.assertTrue(example_comment()["is_reply"])

    def manager(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        manager = Manager(Mock(headers={}), "test", ActionLog(db, "test"))
        page = Mock(url="https://gall.dcinside.com/mgallery/board/view/?id=test&no=42")
        soup = BeautifulSoup('<script id="minor_manager_commment_del_btn-tmpl"></script>'
                             '<script id="minor_block_pop-tmpl"></script>', "html.parser")
        manager.live_page = Mock(return_value=(page, soup, {"comment_count": 1}))
        manager.client = Mock()
        manager.client.comments_on_page.return_value = [example_comment()]
        return manager

    def test_comment_block_uses_comment_id_and_post_as_parent(self):
        manager = self.manager()
        manager.notify = Mock(side_effect=lambda row: self.assertEqual(manager.log.latest(1)[0]["state"], row["state"]))
        with (patch("dcinside_cli.ai_automation._gallery_csrf", return_value="test-csrf"),
              patch("dcinside_cli.ai_automation._is_currently_blocked", return_value=False),
              patch("dcinside_cli.ai_automation._submit_block") as send):
            done, blocked, _ = manager.moderate_comments(42, {19: ({"175802"}, "commenter")})
            self.assertEqual((done, blocked), ((19,), (19,)))
            fields = send.call_args.args[2]
            self.assertEqual({k: fields[k] for k in ("nos[]", "parent", "avoid_hour", "del_chk", "avoid_type_chk")},
                             {"nos[]": 19, "parent": 42, "avoid_hour": 168, "del_chk": 1, "avoid_type_chk": 0})
            self.assertEqual(fields["avoid_reason_txt"], "금지 디시콘 사용")
            self.assertEqual(manager.moderate_comments(42, {19: ({"175802"}, "commenter")})[:2], ((), ()))
            send.assert_called_once()
        manager.notify.assert_called_once()
        notice = manager.notify.call_args.args[0]
        for value in ("글 #42", "댓글 #19", "commenter", "7일 차단", "금지 디시콘 사용"):
            self.assertIn(value, action_message(notice))
        self.assertEqual(manager.log.latest(1)[0]["block_status"], "confirmed")

    def test_live_comment_writer_change_prevents_action(self):
        manager = self.manager()
        with patch("dcinside_cli.ai_automation._submit_block") as send:
            self.assertEqual(manager.moderate_comments(42, {19: ({"175802"}, "someone_else")})[:2], ((), ()))
        send.assert_not_called()

    def test_anonymous_or_already_blocked_comment_gets_delete_only(self):
        for uid in (None, "commenter"):
            with self.subTest(uid=uid):
                manager = self.manager()
                manager.client.comments_on_page.side_effect = [[example_comment(uid=uid)], []]
                response = Mock(status_code=200)
                response.json.return_value = {"msg": "success"}
                with (patch("dcinside_cli.ai_automation._gallery_csrf", return_value="test-csrf"),
                      patch("dcinside_cli.ai_automation._is_currently_blocked", return_value=True),
                      patch("dcinside_cli.ai_automation._submit_block") as block,
                      patch("dcinside_cli.ai_automation._request", return_value=response) as send):
                    self.assertEqual(manager.moderate_comments(42, {19: ({"175802"}, uid)})[:2], ((19,), ()))
                    self.assertEqual(send.call_args.kwargs["data"]["cmt_nos[]"], [19])
                    self.assertEqual(send.call_args.kwargs["data"]["pno"], 42)
                    block.assert_not_called()

    def test_partial_transmission_is_not_retried(self):
        manager = self.manager()
        send = Mock(side_effect=BlockSubmissionUnknown("timeout"))
        manager.notify = Mock()
        target = {0: ActionDetails("제목", "https://gall.dcinside.com", "writer", None, "승니갤 이용", 31, "requested")}
        with self.assertRaises(BlockSubmissionUnknown):
            manager.write(42, "post", target, send)
        self.assertEqual(manager.log.db.execute("SELECT state FROM actions").fetchone()[0], "unknown")
        self.assertEqual(manager.write(42, "post", target, send)[0], ())
        send.assert_called_once()
        manager.notify.assert_not_called()

    def test_legacy_records_remain_visible_and_prevent_repeated_actions(self):
        with sqlite3.connect(":memory:") as db:
            db.execute("""CREATE TABLE actions (gallery TEXT, post_id INTEGER, kind TEXT, target_id INTEGER,
                       state TEXT, recorded TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(gallery,post_id,kind,target_id))""")
            db.execute("INSERT INTO actions(gallery,post_id,kind,target_id,state) VALUES('test',42,'post',0,'confirmed')")
            self.assertEqual(ActionLog(db, "test", initialize=False).latest(1)[0]["post_id"], 42)
            log = ActionLog(db, "test")
            self.assertTrue(log.previous(42, "post", 0))
            self.assertIsNone(log.latest(1)[0]["block_days"])

    def test_public_scan_previews_all_rules_and_keeps_other_posts_after_a_read_error(self):
        url = "https://gall.dcinside.com/mgallery/board/view/?id=test&no=42"
        post = {"source_url": url, "user_id": "writer", "dcinside_ai_image": True,
                "content_blocks": [{"type": "image", "url": "image"}]}
        media = Mock()
        media.classify.return_value = "feces_photo"
        emit = Mock()
        readers = SimpleQueue()
        readers.put(Mock())
        with (ThreadPoolExecutor(max_workers=1) as executor,
              patch("dcinside_cli.ai_automation.read_target", side_effect=[Scan(41, error="read failed"),
                    Scan(42, post, [example_comment()])])):
            seen, held = review_cycle(executor, readers, "test", {41: False, 42: False}, lambda _uid: True,
                                      media, None, emit, set())
        self.assertTrue(held)
        self.assertEqual(seen, {(42, "blocked_dccon", 19), (42, "feces_photo", None)})
        self.assertEqual(emit.call_args.kwargs["checked_comments"], 1)
        self.assertEqual(emit.call_args.kwargs["post_actions"], 0)

    def test_media_uses_one_call_for_an_attachment_and_retries_errors(self):
        client, model = Mock(), Mock()
        client.image.return_value = b"mock"
        model.classify.side_effect = [DCInsideError("model offline"), "uncertain"]
        with patch("dcinside_cli.ai_automation.model_image", return_value="encoded"):
            media = MediaReview(client, model)
            with self.assertRaises(DCInsideError):
                media.classify("post", "image")
            self.assertEqual(media.classify("post", "image"), "uncertain")
            self.assertEqual(media.classify("post", "image"), "uncertain")
        self.assertEqual(model.classify.call_count, 2)

    def test_realtime_post_reads_skip_comments_and_never_start_model_for_a_video_only_post(self):
        client = Mock()
        client._page.return_value.url = "https://gall.dcinside.com/mgallery/board/view/?id=test&no=42"
        post = {"comment_count": 5, "dcinside_ai_image": False, "user_id": "writer", "content_blocks": [],
                "video_urls": ["video"]}
        start = Mock()
        readers = SimpleQueue()
        readers.put(client)
        with patch("dcinside_cli.ai_automation.parse_post", return_value=post):
            seen, held = review_cycle(None, readers, "test", {42: False}, lambda _uid: True,
                                      MediaReview(client, start_model=start), None, Mock(), set(),
                                      scan_comments=False)
        client.comments_on_page.assert_not_called()
        start.assert_not_called()
        self.assertFalse(held)
        self.assertEqual(seen, {(42, "projectnike", None)})

    def test_comment_lane_ignores_post_rules_and_model(self):
        post = {"source_url": "https://gall.dcinside.com", "user_id": "writer", "dcinside_ai_image": True,
                "content_blocks": [{"type": "image", "url": "image"}]}
        media, history = Mock(), Mock()
        readers = SimpleQueue()
        readers.put(Mock())
        with patch("dcinside_cli.ai_automation.read_target", return_value=Scan(42, post, [example_comment()])) as read:
            seen, held = review_cycle(None, readers, "test", {42: False}, history, media, None, Mock(), set(),
                                      scan_posts=False)
        self.assertEqual(seen, {(42, "blocked_dccon", 19)})
        self.assertFalse(held)
        self.assertTrue(read.call_args.kwargs["check_comments"])
        history.assert_not_called()
        media.classify.assert_not_called()

    def test_dcinside_ai_creation_marker_triggers_no_action(self):
        post = {"source_url": "https://gall.dcinside.com", "user_id": "writer", "dcinside_ai_image": True,
                "content_blocks": []}
        readers = SimpleQueue()
        readers.put(Mock())
        manager = Mock()
        with patch("dcinside_cli.ai_automation.read_target", return_value=Scan(42, post, [])):
            seen, held = review_cycle(None, readers, "test", {42: False}, lambda _uid: False, None,
                                      manager, Mock(), set(), scan_comments=False)
        self.assertEqual(seen, set())
        self.assertFalse(held)
        manager.remove_post.assert_not_called()

    def test_periodic_reads_five_pages_even_when_there_are_no_new_posts(self):
        client = Mock()
        stopping = Event()

        def scan(requested, seen):
            self.assertEqual(requested, {42: False})
            stopping.set()
            return seen, False

        with patch("dcinside_cli.ai_automation.parse_entries", return_value=[Entry(1, 42, "title", None)]):
            scan_periodically(client, "test", 60, scan, Mock(), stopping)
        self.assertEqual([call.kwargs["page"] for call in client._page.call_args_list], [1, 2, 3, 4, 5])

    def test_comment_overrun_starts_next_scan_without_waiting(self):
        stopping = Mock()
        stopping.is_set.side_effect = [False, False, True]
        scan, emit = Mock(return_value=(set(), False)), Mock()
        with (patch("dcinside_cli.ai_automation.targets", return_value={42: False}),
              patch("dcinside_cli.ai_automation.time.monotonic", side_effect=[0, 75, 75, 90])):
            scan_periodically(Mock(), "test", 60, scan, emit, stopping)
        self.assertEqual(scan.call_count, 2)
        self.assertEqual([call.args for call in stopping.wait.call_args_list], [(0,), (45,)])
        emit.assert_not_called()

    def test_periodic_failures_bound_requests_and_back_off(self):
        readers = SimpleQueue()
        readers.put(Mock())
        emit = Mock()
        with (ThreadPoolExecutor(max_workers=4) as pool,
              patch("dcinside_cli.ai_automation.read_target", return_value=Scan(42, error="empty")) as read):
            with self.assertRaises(CommentScanInterrupted):
                review_cycle(pool, readers, "test", dict.fromkeys(range(1, 251), False), None, None, None,
                             emit, set(), scan_posts=False)
        self.assertEqual(read.call_count, 8)
        self.assertEqual(emit.call_count, 1)
        stopping = Mock()
        stopping.is_set.side_effect = [False, False, False, True]
        scan = Mock(side_effect=CommentScanInterrupted("empty", set()))
        with patch("dcinside_cli.ai_automation.targets", return_value={}):
            scan_periodically(Mock(), "test", 60, scan, emit, stopping)
        self.assertEqual([call.args for call in stopping.wait.call_args_list], [(60,), (60,), (120,)])

    def test_realtime_polls_recent_overlap_without_scanning_comment_pages(self):
        client = Mock()
        client.watch_first_page.return_value = [Entry(1, 5, "bumped", None), Entry(1, 30, "baseline", None)]
        client.review_entries_after.return_value = [Entry(1, 31, "new", None)]
        stopping = Mock()
        stopping.is_set.side_effect = [False, False, True]
        enqueue = Mock()
        watch_new_posts(client, "test", 1, enqueue, Mock(), Mock(), stopping)
        client.review_entries_after.assert_called_once_with("test", 30, overlap_after_post_id=30)
        client._page.assert_not_called()
        enqueue.assert_called_once_with(Entry(1, 31, "new", None))


if __name__ == "__main__":
    unittest.main()
