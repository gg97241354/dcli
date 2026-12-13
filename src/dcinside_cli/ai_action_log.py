"""Local journal for automatic gallery moderation requests and outcomes."""

from dataclasses import asdict, dataclass
import sqlite3


@dataclass(frozen=True)
class ActionDetails:
    title: str
    url: str
    user_id: str | None
    nickname: str | None
    reason: str
    block_days: int | None
    block_status: str


class ActionLog:
    """Commit each intent before sending it, including across process restarts."""

    def __init__(self, db, gallery, *, initialize=True):
        self.db = db
        self.gallery = gallery
        self.db.row_factory = sqlite3.Row
        if not initialize:
            return
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS actions (
                gallery TEXT, post_id INTEGER, kind TEXT, target_id INTEGER,
                state TEXT NOT NULL, recorded TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (gallery, post_id, kind, target_id)) WITHOUT ROWID""")
            db.execute("""CREATE TABLE IF NOT EXISTS action_details (
                gallery TEXT, post_id INTEGER, kind TEXT, target_id INTEGER,
                title TEXT, url TEXT, user_id TEXT, nickname TEXT, reason TEXT,
                block_days INTEGER, block_status TEXT, finished TEXT, result TEXT,
                PRIMARY KEY (gallery, post_id, kind, target_id)) WITHOUT ROWID""")

    def claim(self, post_id, kind, targets):
        with self.db:
            claimed = []
            for target, info in targets.items():
                key = (self.gallery, post_id, kind, target)
                if not self.db.execute("""INSERT OR IGNORE INTO actions(gallery,post_id,kind,target_id,state)
                                        VALUES(?,?,?,?, 'pending')""", key).rowcount:
                    continue
                self.db.execute("""INSERT INTO action_details(gallery,post_id,kind,target_id,title,url,user_id,
                                nickname,reason,block_days,block_status) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                                (*key, *asdict(info).values()))
                claimed.append(target)
            return claimed

    def record(self, post_id, kind, targets, state, result):
        with self.db:
            for target in targets:
                key = (self.gallery, post_id, kind, target)
                self.db.execute("""UPDATE actions SET state=? WHERE gallery=? AND post_id=? AND kind=? AND target_id=?""",
                                (state, *key))
                self.db.execute("""UPDATE action_details SET finished=CURRENT_TIMESTAMP, result=?,
                                block_status=CASE WHEN ?='confirmed' AND block_status='requested'
                                                  THEN 'confirmed' ELSE block_status END
                                WHERE gallery=? AND post_id=? AND kind=? AND target_id=?""", (result, state, *key))

    def previous(self, post_id, kind, target):
        return self.db.execute("SELECT 1 FROM actions WHERE gallery=? AND post_id=? AND kind=? AND target_id=?",
                               (self.gallery, post_id, kind, target)).fetchone() is not None

    def latest(self, limit):
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='action_details' AND type='table'").fetchone():
            query = """SELECT a.*,d.title,d.url,d.user_id,d.nickname,d.reason,d.block_days,
                                       d.block_status,d.finished,d.result FROM actions a
                                LEFT JOIN action_details d USING(gallery,post_id,kind,target_id)
                                WHERE a.gallery=? ORDER BY coalesce(d.finished,a.recorded) DESC,
                                a.post_id DESC,a.target_id DESC LIMIT ?"""
        else:
            query = """SELECT * FROM actions WHERE gallery=? ORDER BY recorded DESC,post_id DESC,target_id DESC LIMIT ?"""
        rows = self.db.execute(query, (self.gallery, limit))
        return [dict(row) for row in rows]


def action_message(row, *, include_title=True):
    target = f"글 #{row['post_id']}"
    if row["kind"] == "comment" or row["kind"].endswith("_comment"):
        target += f" · 댓글 #{row['target_id']}"
    if include_title and row.get("title"):
        target += f" · {row['title']}"
    account = row.get("nickname") or row.get("user_id") or "공개 식별 코드 없음"
    if row.get("nickname") and row.get("user_id") and row["nickname"] != row["user_id"]:
        account += f"({row['user_id']})"
    reason = row.get("reason") or "상세 기록 없음"
    if row["state"] != "confirmed":
        state = {"pending": "전송 결과 기록 대기", "unknown": "반영 미확인", "rejected": "서버 거절"}[row["state"]]
        return f"{target} · {account} · {reason} · {state}"
    if row["kind"] not in {"post", "comment"}:
        return f"{target} · {row.get('result') or '반영'} · {account} · {reason}"
    block = "삭제"
    if row.get("block_days"):
        block += f" 및 {row['block_days']}일 차단"
    elif row.get("block_status") in {"active", "duplicate"}:
        block += " · 기존 차단 유지"
    return f"{target} · {block} · {account} · {reason}"
