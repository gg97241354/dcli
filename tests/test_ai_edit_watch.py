import unittest
from threading import Event
from unittest.mock import Mock, patch

from dcinside_cli.ai_rule_runner import RuleRunner, EditWatch
from dcinside_cli.ai_admin import photo_verdict
from dcinside_cli.ai_automation import Scan
from dcinside_cli.ai_rules import Condition, Rule, Profile


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.media = Mock()
        self.media.classify.return_value = "feces_photo"
        self.runner = RuleRunner("example", Profile((Rule("실사", (Condition("feces_photo"),)),)),
                                 None, self.media, None, Mock(), Event())
        self.post = dict(user_id="test", title="묶인 왕 스프라이트", content="game", source_url="url",
                         content_blocks=[dict(type="image", url="a")])

    def test_activity(self):
        for counts, calls in [(None, 0), ((200, 1), 0), ((101, 99), 1), ((0, 0), 1)]:
            self.media.reset_mock()
            self.media.activity.return_value = counts
            self.runner.evaluate_post(Scan(10, self.post))
            self.assertEqual(self.media.classify.call_count, calls)
        self.media.reset_mock()
        self.runner.evaluate_post(Scan(10, dict(self.post, user_id=None, is_guest=True)))
        self.media.activity.assert_not_called()
        self.media.classify.assert_not_called()

    def test_strict(self):
        data = dict(photo=True, white_bowl=True, brown_mass=True, inside=True, waste_like=True)
        self.assertEqual(photo_verdict({"toilet":data}), "feces_photo")
        for key in ("photo", "brown_mass", "waste_like"):
            for value, expected in [(False, "clear"), (1, "uncertain"), (None, "uncertain")]:
                self.assertEqual(photo_verdict({"toilet":dict(data, **{key:value})}), expected)
        self.assertEqual(photo_verdict({"category":"feces_photo"}), "uncertain")

    def test_no_toilet_requires_shape_and_texture(self):
        scene = dict(photo=True, white_bowl=False, inside=False, brown_mass=True, waste_like=True)
        def verdict(**changes):
            return photo_verdict({"toilet": dict(scene, **changes)})
        self.assertEqual(verdict(), "uncertain")
        scene.update(fecal_shape=True, fecal_texture=True)
        self.assertEqual(verdict(), "feces_photo")
        self.assertEqual(verdict(white_bowl=True, inside=False), "feces_photo")
        self.assertEqual(verdict(inside=True), "uncertain")
        for k in ("fecal_shape", "fecal_texture", "photo", "brown_mass", "waste_like"):
            self.assertEqual(verdict(**{k:False}), "clear")
            self.assertEqual(verdict(**{k:None}), "uncertain")
            self.assertEqual(verdict(**{k:1}), "uncertain")
        self.assertEqual(verdict(white_bowl=True, brown_mass=False, waste_like=False), "clear")
        self.assertEqual(verdict(white_bowl=True, inside=True, fecal_texture=None), "feces_photo")

    def test_exposure_requires_all_evidence(self):
        from dcinside_cli.ai_photo import photo_findings
        scene = dict(photo=True, people_present=True, male_only=True, visible_genitals=True)
        self.assertTrue(photo_findings({"exposure": scene})["male_exposure"])
        for key in scene:
            for value, expected in [(False, False), ("true", None), (None, None)]:
                result = photo_findings({"exposure":dict(scene, **{key:value})})
                self.assertIs(result["male_exposure"], expected)
                self.assertIsNone(result["feces_photo"])

    def test_photo_rules_share_call_and_respect_priority(self):
        from dcinside_cli.ai_rules import DEFAULT
        self.runner.profile = DEFAULT
        self.runner.match = Mock()
        self.media.activity.return_value = (99, 101)
        for toilet, chosen in [(False, "male_exposure"), (True, "feces_photo")]:
            self.media.reset_mock()
            self.media.classify.return_value = {"feces_photo":toilet, "male_exposure":True}
            self.runner.evaluate_post(Scan(10, self.post))
            self.assertEqual(self.runner.match.call_args.args[0].conditions[0].field, chosen)
            self.media.classify.assert_called_once()
            self.media.activity.assert_called_once()

    def test_photo_failures_not_retried_or_negated(self):
        from dcinside_cli.errors import DCInsideError
        self.runner.profile = Profile(tuple(Rule(f, (Condition(f, negate=True),))
                                            for f in ("feces_photo", "male_exposure")))
        self.runner.match = Mock()
        self.media.activity.return_value = (1, 1)
        self.media.classify.side_effect = DCInsideError("offline")
        self.runner.evaluate_post(Scan(10, self.post))
        self.media.classify.assert_called_once()
        self.runner.match.assert_not_called()

    def test_edits(self):
        w = EditWatch()
        self.assertTrue(w.observe(9, self.post, 0, new=True))
        self.assertIsNone(w.due(59))
        self.assertEqual(w.due(60), 9)
        self.assertFalse(w.observe(9, dict(self.post, comment_count=10), 60))
        self.assertIsNone(w.due(299))
        self.assertEqual(w.due(300), 9)
        self.assertTrue(w.observe(9, dict(self.post, content_blocks=[]), 300))
        self.assertTrue(w.observe(9, dict(self.post, content="new"), 950))
        self.assertIsNone(w.due(960))

    @patch("dcinside_cli.ai_rule_runner.read_target")
    def test_unchanged_not_classified_twice(self, read):
        self.media.activity.return_value = (50, 50)
        read.return_value = Scan(10, self.post)
        self.runner.process(None, 10, False, monitor=True)
        self.runner.process(None, 10, False, monitor=True, posts=False)
        self.assertEqual(self.media.classify.call_count, 1)
        self.post["content_blocks"][0]["url"] = "b"
        self.runner.process(None, 10, False, monitor=True, posts=False)
        self.assertEqual(self.media.classify.call_count, 2)

    def test_activity_rule_and_negation(self):
        for counts, expected in [((100, 100), True), ((200, 1), False), (None, None)]:
            for negate in (False, True):
                self.runner.profile = Profile((Rule("합계", (Condition("activity_le_200", negate=negate),)),))
                self.media.activity.return_value = counts
                self.runner.match = Mock()
                self.runner.evaluate_post(Scan(10, self.post))
                self.assertEqual(self.runner.match.called, expected is not None and expected != negate)
        self.media.classify.assert_not_called()

    def test_guest_and_unidentified(self):
        for uid, guest, expected in [(None, True, True), ("id", False, False), (None, False, None)]:
            for negate in (False, True):
                self.runner.profile = Profile((Rule("유동", (Condition("guest", negate=negate),)),))
                self.runner.match = Mock()
                self.runner.evaluate_post(Scan(10, dict(self.post, user_id=uid, is_guest=guest)))
                self.assertEqual(self.runner.match.called, expected is not None and expected != negate)
        self.media.activity.assert_not_called()

    def test_any_guest_or_low_activity(self):
        self.runner.profile = Profile((Rule("둘 중 하나", (Condition("activity_le_200"), Condition("guest")),
                                            match="any"),))
        self.runner.match = Mock()
        self.runner.evaluate_post(Scan(10, dict(self.post, user_id=None, is_guest=True)))
        self.runner.match.assert_called_once()
        self.media.activity.assert_not_called()

    def test_activity_shared_with_photo(self):
        self.runner.profile = Profile((Rule("복합", (Condition("activity_le_200"), Condition("feces_photo"))),))
        self.media.activity.return_value = (100, 100)
        self.runner.evaluate_post(Scan(10, self.post))
        self.media.activity.assert_called_once_with("test")
        self.media.classify.assert_called_once()
