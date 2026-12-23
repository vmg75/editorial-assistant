from contextlib import closing, contextmanager
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3

from ..collectors.base import Candidate, NewsCard, article_key
from ..models.base import Illustration
from .agents import Review
from .orchestrator import Draft


class StaleAction(ValueError):
    pass


SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY, request_id INTEGER UNIQUE, query TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, url_key TEXT UNIQUE NOT NULL, url TEXT NOT NULL, title TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'new', stamp INTEGER NOT NULL DEFAULT 0,
    offered_in INTEGER REFERENCES batches(id), eligible_from INTEGER, facts TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS batch_events (
    batch_id INTEGER REFERENCES batches(id), event_id INTEGER REFERENCES events(id),
    position INTEGER NOT NULL, PRIMARY KEY(batch_id, event_id)
);
CREATE TABLE IF NOT EXISTS news_cards (
    event_id INTEGER PRIMARY KEY REFERENCES events(id), payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS news_runs (
    batch_id INTEGER PRIMARY KEY REFERENCES batches(id), payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scheduled_runs (
    id INTEGER PRIMARY KEY, slot TEXT UNIQUE NOT NULL, recipient_id INTEGER NOT NULL,
    mode TEXT NOT NULL, query TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'running',
    batch_id INTEGER REFERENCES batches(id), error TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS search_cards (
    event_id INTEGER PRIMARY KEY REFERENCES events(id), annotation TEXT NOT NULL,
    foreign_selected INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS news_sources (
    url_key TEXT PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES events(id)
);
CREATE TABLE IF NOT EXISTS drafts (
    event_id INTEGER REFERENCES events(id), version INTEGER, release TEXT NOT NULL, brief TEXT NOT NULL,
    image BLOB, review TEXT NOT NULL, parent INTEGER, feedback TEXT NOT NULL, fingerprint TEXT NOT NULL,
    PRIMARY KEY(event_id, version)
);
CREATE TABLE IF NOT EXISTS deliveries (
    event_id INTEGER, version INTEGER, channel TEXT, fingerprint TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending', approved_by INTEGER NOT NULL,
    approved_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(event_id, version, channel),
    FOREIGN KEY(event_id, version) REFERENCES drafts(event_id, version)
);
CREATE TABLE IF NOT EXISTS delivery_attempts (
    id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL, version INTEGER NOT NULL, channel TEXT NOT NULL,
    destination TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'sending', receipt TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '', started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT,
    FOREIGN KEY(event_id, version, channel) REFERENCES deliveries(event_id, version, channel)
);
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, editor INTEGER NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS replies (
    editor INTEGER PRIMARY KEY, message_id INTEGER NOT NULL, payload TEXT NOT NULL
);
"""


class EditorialStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @contextmanager
    def transaction(self):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def query(self, sql, params=()):
        with closing(self._connect()) as db:
            return db.execute(sql, params).fetchall()

    def event(self, event_id):
        rows = self.query("SELECT * FROM events WHERE id=?", (event_id,))
        if not rows:
            raise StaleAction("Новость не найдена.")
        return rows[0]

    @staticmethod
    def require(event, stamp, states):
        if event is None or event["stamp"] != stamp or event["state"] not in states:
            raise StaleAction("Кнопка устарела. Открой /latest или /drafts.")

    def latest(self, batch_id=None):
        if batch_id is None:
            batch_id = self.query("SELECT max(id) AS id FROM batches")[0]["id"]
        return self.query(
            """SELECT events.* FROM batch_events JOIN events ON event_id=events.id
               WHERE batch_id=? AND state='new' AND offered_in=batch_id ORDER BY position""", (batch_id,)
        )

    def news_card(self, event_id):
        rows = self.query("SELECT payload FROM news_cards WHERE event_id=?", (event_id,))
        return NewsCard(**json.loads(rows[0]["payload"])) if rows else None

    def news_run(self, batch_id):
        rows = self.query("SELECT payload FROM news_runs WHERE batch_id=?", (batch_id,))
        return json.loads(rows[0]["payload"]) if rows else None

    def claim_scheduled_run(self, slot, recipient, mode, query):
        with self.transaction() as db:
            result = db.execute("INSERT OR IGNORE INTO scheduled_runs(slot,recipient_id,mode,query) VALUES (?,?,?,?)",
                                (slot, recipient, mode, query))
            return result.lastrowid if result.rowcount else None

    def finish_scheduled_run(self, run_id, state, batch_id=None, error=""):
        with self.transaction() as db:
            db.execute("UPDATE scheduled_runs SET state=?,batch_id=?,error=?,finished_at=CURRENT_TIMESTAMP "
                       "WHERE id=? AND state='running'", (state, batch_id, error, run_id))

    def interrupt_scheduled_runs(self):
        with self.transaction() as db:
            rows = db.execute("SELECT * FROM scheduled_runs WHERE state='running'").fetchall()
            db.execute("""UPDATE scheduled_runs SET state='interrupted',finished_at=CURRENT_TIMESTAMP,
                          batch_id=(SELECT id FROM batches WHERE request_id=-scheduled_runs.id),
                          error='Перезапуск службы во время сбора' WHERE state='running'""")
            return rows

    def last_scheduled_run(self):
        rows = self.query("SELECT * FROM scheduled_runs ORDER BY id DESC LIMIT 1")
        return rows[0] if rows else None

    def search_annotation(self, event_id):
        rows = self.query("SELECT annotation FROM search_cards WHERE event_id=?", (event_id,))
        return rows[0]["annotation"] if rows else ""

    def search_is_foreign(self, event_id):
        rows = self.query("SELECT foreign_selected FROM search_cards WHERE event_id=?", (event_id,))
        return bool(rows and rows[0]["foreign_selected"])

    def news_archive(self):
        rows = self.query(
            """SELECT events.url, events.title, news_cards.payload, drafts.release FROM events
               LEFT JOIN news_cards ON news_cards.event_id=events.id
               LEFT JOIN drafts ON drafts.event_id=events.id AND drafts.version=events.version
               WHERE events.state='approved' ORDER BY events.id DESC"""
        )
        archive = []
        for row in rows:
            urls = json.loads(row["payload"])["related"] if row["payload"] else [row["url"]]
            if row["release"]:
                urls.append(json.loads(row["release"])["source"]["url"])
            archive.append({"title": row["title"], "urls": list(dict.fromkeys(urls))})
        return archive

    def new_batch(self, request_id, query, candidates: list[Candidate], *, international=False, foreign_only=False,
                  news_report=None):
        with self.transaction() as db:
            existing = db.execute("SELECT id FROM batches WHERE request_id=?", (request_id,)).fetchone()
            if existing:
                return existing["id"]
            batch = db.execute(
                "INSERT INTO batches(request_id, query) VALUES (?, ?)", (request_id, query)
            ).lastrowid
            deferred = db.execute(
                """SELECT id FROM events WHERE state='deferred' AND eligible_from<=?
                   AND NOT EXISTS (SELECT 1 FROM news_cards WHERE event_id=events.id)
                   AND (?=0 OR EXISTS (SELECT 1 FROM search_cards WHERE event_id=events.id AND foreign_selected=1))
                   ORDER BY eligible_from, id LIMIT 3""", (batch, foreign_only),
            ) if not international else ()
            selected = [row["id"] for row in deferred]
            available = {}
            for candidate in candidates:
                key = article_key(candidate.url)
                if key is None:
                    continue
                if isinstance(candidate, NewsCard):
                    event = self._save_news_card(db, candidate, key)
                    if event["state"] == "deferred" and event["eligible_from"] <= batch:
                        available[event["id"]] = -1
                    elif event["state"] == "new":
                        available.setdefault(event["id"], 0 if candidate.resonance else int(event["offered_in"] is not None))
                    continue
                db.execute(
                    "INSERT OR IGNORE INTO events(url_key,url,title) VALUES (?,?,?)",
                    (key, candidate.url, candidate.title.strip() or key),
                )
                event = db.execute(
                    "SELECT id,state,offered_in,eligible_from FROM events WHERE url_key=?", (key,)
                ).fetchone()
                if event["state"] in {"new", "deferred"} and (candidate.annotation or foreign_only):
                    db.execute("UPDATE events SET title=? WHERE id=?", (candidate.title.strip() or key, event["id"]))
                    db.execute(
                        """INSERT INTO search_cards(event_id,annotation,foreign_selected) VALUES (?,?,?)
                           ON CONFLICT(event_id) DO UPDATE SET annotation=CASE WHEN excluded.annotation<>''
                           THEN excluded.annotation ELSE search_cards.annotation END,
                           foreign_selected=max(search_cards.foreign_selected,excluded.foreign_selected)""",
                        (event["id"], candidate.annotation.strip()[:500], foreign_only),
                    )
                if event["state"] == "new":
                    available[event["id"]] = event["offered_in"] is not None
                elif foreign_only and event["state"] == "deferred" and event["eligible_from"] <= batch and event["id"] not in selected:
                    available[event["id"]] = -1
            selected.extend(sorted(available, key=available.get)[:3 - len(selected)])
            for place, event_id in enumerate(selected):
                db.execute(
                    "UPDATE events SET state='new',offered_in=?,stamp=stamp+1 WHERE id=?",
                    (batch, event_id),
                )
                db.execute("INSERT INTO batch_events VALUES (?,?,?)", (batch, event_id, place))
            if news_report:
                selection = [json.loads(db.execute("SELECT payload FROM news_cards WHERE event_id=?", (event_id,))
                                        .fetchone()["payload"])["url"] for event_id in selected]
                report = {**news_report, "selection": selection, "selected_event_ids": selected}
                db.execute("INSERT INTO news_runs VALUES (?,?)", (batch, json.dumps(report, ensure_ascii=False)))
            return batch

    @staticmethod
    def _save_news_card(db, card, key):
        aliases = tuple(dict.fromkeys(article_key(url) for url in (card.url, *card.related)))
        placeholders = ",".join("?" for _ in aliases)
        event = db.execute(
            f"""SELECT * FROM events WHERE url_key IN ({placeholders}) OR id IN (
                    SELECT event_id FROM news_sources WHERE url_key IN ({placeholders})
                ) ORDER BY state IN ('approved','skipped','draft') DESC, id LIMIT 1""", aliases + aliases,
        ).fetchone()
        if event is None:
            event_id = db.execute("INSERT INTO events(url_key,url,title) VALUES (?,?,?)",
                                  (key, card.url, card.title)).lastrowid
            event = db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if event["state"] in {"new", "deferred"}:
            db.execute("UPDATE events SET title=? WHERE id=?", (card.title, event["id"]))
            db.execute("INSERT OR REPLACE INTO news_cards VALUES (?,?)",
                       (event["id"], json.dumps(asdict(card), ensure_ascii=False)))
        db.executemany("INSERT OR IGNORE INTO news_sources VALUES (?,?)",
                       [(alias, event["id"]) for alias in aliases if alias])
        return event

    def decide(self, event_id, stamp, decision):
        with self.transaction() as db:
            event = db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
            self.require(event, stamp, {"new"})
            next_batch = db.execute("SELECT coalesce(max(id),0)+1 FROM batches").fetchone()[0]
            db.execute(
                "UPDATE events SET state=?,eligible_from=?,stamp=stamp+1 WHERE id=?",
                (decision, next_batch if decision == "deferred" else None, event_id),
            )

    def put_facts(self, event_id, stamp, facts):
        with self.transaction() as db:
            event = db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
            self.require(event, stamp, {"new"})
            db.execute("UPDATE events SET facts=?,stamp=stamp+1 WHERE id=?", (facts, event_id))

    def save_draft(self, event_id, stamp, draft):
        version = draft.release["revision"]
        with self.transaction() as db:
            event = db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
            self.require(event, stamp, {"new", "draft"})
            if version != event["version"] + 1:
                raise StaleAction("У черновика уже другая версия.")
            db.execute(
                """INSERT INTO drafts VALUES (?,?,?,?,?,?,?,?,?)""",
                (event_id, version, draft.release_json, draft.brief,
                 draft.illustration.content if draft.illustration else None,
                 json.dumps([draft.review.verdict, draft.review.notes]),
                 draft.parent_revision, draft.feedback_json, draft.fingerprint),
            )
            db.execute("UPDATE events SET state='draft',version=?,stamp=stamp+1 WHERE id=?", (version, event_id))

    def draft(self, event_id, version):
        rows = self.query("SELECT * FROM drafts WHERE event_id=? AND version=?", (event_id, version))
        if not rows:
            raise StaleAction("Версия не найдена.")
        row = rows[0]
        return Draft(
            row["release"], row["brief"], Illustration(row["image"]) if row["image"] else None,
            Review(*json.loads(row["review"])), row["parent"], row["feedback"],
        )

    def approve(self, event_id, stamp, fingerprint, editor):
        with self.transaction() as db:
            event = db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
            self.require(event, stamp, {"draft"})
            draft = db.execute(
                "SELECT * FROM drafts WHERE event_id=? AND version=?", (event_id, event["version"])
            ).fetchone()
            if draft["fingerprint"] != fingerprint:
                raise StaleAction("Сначала посмотри актуальный предпросмотр.")
            db.executemany(
                """INSERT INTO deliveries(event_id,version,channel,fingerprint,approved_by)
                   VALUES (?,?,?,?,?)""",
                [(event_id, event["version"], channel, fingerprint, editor)
                 for channel in json.loads(draft["release"])["materials"]],
            )
            db.execute("UPDATE events SET state='approved',stamp=stamp+1 WHERE id=?", (event_id,))

    def start_delivery(self, event_id, version, channel, fingerprint, destination):
        with self.transaction() as db:
            updated = db.execute(
                """UPDATE deliveries SET state='sending' WHERE event_id=? AND version=? AND channel=?
                   AND fingerprint=? AND state IN ('pending','failed')
                   AND EXISTS (SELECT 1 FROM events WHERE id=? AND version=? AND state='approved')""",
                (event_id, version, channel, fingerprint, event_id, version),
            )
            if updated.rowcount != 1:
                raise StaleAction("Доставка уже начата, выполнена или требует сверки.")
            return db.execute(
                "INSERT INTO delivery_attempts(event_id,version,channel,destination) VALUES (?,?,?,?)",
                (event_id, version, channel, json.dumps(destination)),
            ).lastrowid

    def delivery_progress(self, attempt_id, receipt):
        with self.transaction() as db:
            db.execute("UPDATE delivery_attempts SET receipt=? WHERE id=? AND state='sending'",
                       (json.dumps(receipt), attempt_id))

    def finish_delivery(self, attempt_id, state, receipt, error=""):
        if state not in {"published", "failed", "uncertain"}:
            raise ValueError("Неизвестный итог доставки.")
        with self.transaction() as db:
            attempt = db.execute("SELECT * FROM delivery_attempts WHERE id=? AND state='sending'",
                                 (attempt_id,)).fetchone()
            if attempt is None:
                raise StaleAction("Попытка доставки уже завершена.")
            db.execute("""UPDATE delivery_attempts SET state=?,receipt=?,error=?,finished_at=CURRENT_TIMESTAMP
                          WHERE id=?""", (state, json.dumps(receipt), error, attempt_id))
            db.execute("UPDATE deliveries SET state=? WHERE event_id=? AND version=? AND channel=?",
                       (state, attempt['event_id'], attempt['version'], attempt['channel']))

    def delivery_status(self, event_id, version):
        return self.query("""SELECT d.*, a.receipt, a.error FROM deliveries d LEFT JOIN delivery_attempts a
            ON a.id=(SELECT max(id) FROM delivery_attempts WHERE event_id=d.event_id AND version=d.version
                     AND channel=d.channel) WHERE d.event_id=? AND d.version=? ORDER BY d.channel""",
                          (event_id, version))

    def buttons(self, editor, options):
        with self.transaction() as db:
            return [
                [{"text": label, "callback_data": str(db.execute(
                    "INSERT INTO actions(editor,payload) VALUES (?,?)", (editor, json.dumps(payload))
                ).lastrowid)}]
                for label, payload in options
            ]

    def action(self, editor, token):
        if not token.isascii() or not token.isdecimal() or len(token) > 19:
            return None
        result = self.query("SELECT payload FROM actions WHERE editor=? AND id=?", (editor, token))
        return json.loads(result[0]["payload"]) if result else None

    def set_reply(self, editor, message_id, payload):
        with self.transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO replies VALUES (?,?,?)", (editor, message_id, json.dumps(payload))
            )

    def reply(self, editor, message_id):
        rows = self.query(
            "SELECT payload FROM replies WHERE editor=? AND message_id=?", (editor, message_id)
        )
        return json.loads(rows[0]["payload"]) if rows else None

    def clear_reply(self, editor, message_id=None):
        with self.transaction() as db:
            db.execute(
                "DELETE FROM replies WHERE editor=? AND (? IS NULL OR message_id=?)",
                (editor, message_id, message_id),
            )
