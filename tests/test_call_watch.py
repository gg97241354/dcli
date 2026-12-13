import sqlite3
import unittest
from unittest.mock import Mock
from dcinside_cli.call_watch import collect, linked_posts, report


class BellTests(unittest.TestCase):
    def test_checkpoint(self):
        with sqlite3.connect(":memory:") as db:
            db.executescript("CREATE TABLE monitor(cursor); INSERT INTO monitor VALUES(NULL);"
                             "CREATE TABLE queue(id INTEGER PRIMARY KEY,payload TEXT);")
            for ids in [[1, 3], [4, 3], [2, 4], [7, 6]]:
                collect(db, [{"comment_id": str(i), "text": "test"} for i in ids])
            self.assertEqual(db.execute("SELECT id FROM queue ORDER BY id").fetchall(), [(4,), (6,), (7,)])

    def test_links(self):
        base = "https://gall.dcinside.com/mgallery/board/view/?id=lobotomycorporation&no=123"
        self.assertEqual(list(linked_posts(base + " " + base.replace(".com", ".com.evil") +
                                          " https://m.dcinside.com/board/lobotomycorporation/345")), [123,345])

    def test_report(self):
        client, lan = Mock(), Mock()
        lan.post.return_value.status_code = 200
        lan.post.return_value.json.return_value = {"choices":[{"message":{"content":'{"summary":"확인 불가"}'}}]}
        self.assertEqual(report(client,lan,{"text":"https://example.org/"}),"확인 불가")
        self.assertFalse(client.mock_calls)
        self.assertNotIn("tools",lan.post.call_args.kwargs["json"])
