import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch
from dcinside_cli import moderation_changes as c
from dcinside_cli.cli import make_parser


class Changes(unittest.TestCase):
    def setUp(self):
        self.auth = Mock()
        ctx = patch.object(c.m, "open_block_session", return_value=nullcontext(self.auth))
        ctx.start()
        self.addCleanup(ctx.stop)

    def args(self, *args):
        return make_parser().parse_args(["moderation", *args, "--silent"])

    @patch.object(c, "submit")
    @patch.object(c, "history")
    def test_release(self, history, send):
        row = dict(record_id="1", release="37", status="차단중", duration="1일", reason="test")
        history.side_effect = [[row], [row], [dict(row,status="해제됨")]]
        c.run(self.args("unblock","sample","--user-id","example"))
        self.assertEqual(send.call_args.args[-1]["nos[]"],"37")
        send.assert_called_once()

    @patch.object(c, "submit")
    @patch.object(c, "history")
    def test_ambiguous(self, history, send):
        history.return_value = [{"status":"차단중"}]*2
        with self.assertRaises(c.DCInsideError):
            c.run(self.args("unblock","sample","--user-id","example"))
        send.assert_not_called()

    @patch.object(c, "submit")
    @patch.object(c, "inspect_post")
    def test_modes(self, inspect, send):
        for option,mode,other in [("--up","SET","REL"),("--down","REL","SET")]:
            row = (mode,"general","title","url")
            inspect.side_effect = [row,row,row,(other,)]
            c.run(self.args("concept","sample","123",option,"--check"))
            send.assert_not_called()
            c.run(self.args("concept","sample","123",option))
            send.assert_called_once()
            self.assertEqual(send.call_args.args[-1]["mode"],mode)
            send.reset_mock()
