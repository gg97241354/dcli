from unittest import TestCase
from unittest.mock import Mock, patch
from dcinside_cli.ai_automation import CommentWatch, watch_new_posts, run
from dcinside_cli.ai_rules import Condition, Profile, Rule, decide
from dcinside_cli.cli import make_parser
from dcinside_cli.parsing import Entry


def row(pid, count=1, notice=False):
    return Entry(1, pid, "글", None, is_notice=notice, comment_count=count)


class ScheduleTest(TestCase):
    def test_changed_only_and_yield(self):
        reader, runner = Mock(), Mock()
        runner.process.return_value = True, {"100"}
        first = [row(i) for i in range(100, 50, -1)]
        watch = CommentWatch(first)
        self.assertEqual(list(watch.cycle(reader, runner, "test", 1, first)), [])
        reader._page.assert_not_called()
        runner.process.assert_not_called()
        changed = [row(105, notice=True), row(104, 0), row(103), row(100, 2)] + first
        cycle = watch.cycle(reader, runner, "test", 1, changed)
        next(cycle)
        self.assertEqual(runner.process.call_count, 1)
        self.assertEqual(runner.process.call_args.args[1], 103)
        list(cycle)
        self.assertEqual(runner.process.call_count, 2)
        self.assertEqual(runner.process.call_args.args[1], 100)
        list(watch.cycle(reader, runner, "test", 1, changed))
        self.assertEqual(runner.process.call_count, 2)

    def test_second_page_reuses_counts_and_skips_duplicates(self):
        reader, runner = Mock(), Mock()
        runner.process.return_value = True, {"100"}
        watch = CommentWatch([row(50)])
        with patch("dcinside_cli.ai_automation.parse_entries", side_effect=[[row(50),row(49)], [row(50),row(49,2)]]):
            for _ in range(2):
                list(watch.cycle(reader, runner, "test", 2, [row(50)]))
        runner.process.assert_called_once()
        self.assertEqual(runner.process.call_args.args[1], 49)
        self.assertEqual(reader._page.call_count, 2)

    def test_priority_and_no_old_post_after_bump(self):
        client, stop = Mock(), Mock()
        client.watch_first_page.return_value = [row(10), row(900, notice=True), row(110)]
        client.review_entries_after.side_effect = [[row(10),row(109),row(112)], [row(111), row(112)]]
        stop.is_set.side_effect = [False,False,False,True]
        events = []
        watch_new_posts(client,"test",1,lambda entry: events.append(entry.post_id),
                        lambda: events.append("tick"),Mock(),stop)
        self.assertEqual(events, ["tick",112,"tick",111,"tick"])

    def test_new_only(self):
        profile = Profile((Rule("게시글",(Condition("guest"),)),
                           Rule("댓글",(Condition("dccon"),),scope="comment")),comments=True)
        args = make_parser().parse_args(["ai-admin","--new-only","--plain","--silent"])
        with patch("dcinside_cli.ai_automation.watch_new_posts") as watch, patch("dcinside_cli.ai_rule_runner.RuleRunner") as cls:
            def poll(client,gallery,interval,enqueue,tick,emit,stop,*,on_listing):
                on_listing(True)
                enqueue(row(10))
                tick()
            watch.side_effect = poll
            run(args,profile=profile)
            self.assertFalse(cls.call_args.args[1].comments)
            self.assertFalse(cls.return_value.process.call_args.kwargs["monitor"])
            cls.return_value.edits.due.assert_not_called()

    def test_local_rejection_before_model(self):
        rule = Rule("복합",(Condition("feces_photo"),Condition("activity_le_200"),Condition("guest")))
        evaluate = Mock(return_value=False)
        self.assertIsNone(decide([rule],evaluate)[0])
        evaluate.assert_called_once_with(Condition("guest"))

class IconTest(TestCase):
    def test_icon_detail_and_cached_fallback(self):
        from hashlib import sha256
        from dcinside_cli.ai_automation import icon_labels, BLOCKED_ICON_HASHES
        codes = ["sample1","sample2","other"]
        icons = [{"url":"https://dcimg5.dcinside.com/dccon.php?no="+code,"code":code} for code in codes]
        icons[0]["name"] = "첫 번째"
        client = Mock()
        client.resolve_dccon.return_value = {"package_id":"173164", "name":"둘째"}
        with patch.dict(BLOCKED_ICON_HASHES,{sha256(code.encode()).hexdigest():"173164" for code in codes[:2]}):
            labels = icon_labels({"dccons":icons},set(),client,"ref")
            self.assertEqual(labels, ("(프문 경각심콘/첫 번째)", "(프문 경각심콘/둘째)"))
            client.resolve_dccon.assert_called_once_with("sample2","ref")
            icons[1]["id"]="42"
            self.assertEqual(icon_labels({"dccons":icons},set(),None,"ref")[1], "(프문 경각심콘/ID 42)")
