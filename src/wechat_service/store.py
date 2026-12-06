import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path
from time import time
from uuid import uuid4

from .ilink import Binding

SCHEMA = """
CREATE TABLE IF NOT EXISTS cursor (bot TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS context (
 bot TEXT, peer TEXT, token TEXT, updated REAL, PRIMARY KEY(bot,peer)
);
CREATE TABLE IF NOT EXISTS inbox (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, bot TEXT, peer TEXT, message_id TEXT, text TEXT,
 received REAL, handled INTEGER DEFAULT 0, UNIQUE(bot,peer,message_id)
);
CREATE TABLE IF NOT EXISTS notices (
 id TEXT PRIMARY KEY, client TEXT, request_key TEXT, fingerprint TEXT, bot TEXT,
 peer TEXT, level TEXT, created REAL, UNIQUE(client,request_key)
);
CREATE TABLE IF NOT EXISTS parts (
 notice TEXT REFERENCES notices(id) ON DELETE CASCADE, n INTEGER, text TEXT,
 state TEXT DEFAULT 'queued', attempts INTEGER DEFAULT 0, due REAL, error TEXT,
 attempted_at REAL, resolved_at REAL,
 PRIMARY KEY(notice,n)
);
CREATE TABLE IF NOT EXISTS prefs (
 bot TEXT, peer TEXT, muted INTEGER DEFAULT 0, session TEXT, model TEXT, PRIMARY KEY(bot,peer)
);
CREATE TABLE IF NOT EXISTS turns (
 id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT, user_text TEXT, reply TEXT
);
CREATE TABLE IF NOT EXISTS usage (
 bot TEXT, peer TEXT, day TEXT, tokens INTEGER, PRIMARY KEY(bot,peer,day)
);
CREATE TABLE IF NOT EXISTS audit (
 notice TEXT PRIMARY KEY REFERENCES notices(id), bot TEXT, peer TEXT, interval_hours INTEGER,
 anchor_seq INTEGER, anchor_at REAL, due REAL, observed TEXT, observed_at REAL
);
CREATE INDEX IF NOT EXISTS parts_due ON parts(state,due);
CREATE INDEX IF NOT EXISTS inbox_pending ON inbox(bot,handled,seq);
"""


class Conflict(ValueError):
    pass


class Store:
    def __init__(self, directory: Path):
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name == "posix" and self.directory.stat().st_mode & 0o077:
            raise ValueError("data_directory_permissions")
        self.credentials = self.directory / "credentials.json"
        self.db = self.directory / "messages.sqlite3"
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        try:
            os.close(os.open(self.db, flags, 0o600))
        except FileExistsError:
            if os.name == "posix" and self.db.stat().st_mode & 0o077:
                raise ValueError("database_file_permissions") from None
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
        with self.connect(write=True) as db:
            for table, columns in (("parts", ("attempted_at", "resolved_at")), ("audit", ("anchor_at",))):
                existing = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
                for column in columns:
                    if column not in existing:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} REAL")

    @contextmanager
    def connect(self, *, write=False):
        db = sqlite3.connect(self.db, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def binding(self):
        try:
            if os.name == "posix" and self.credentials.stat().st_mode & 0o077:
                raise ValueError("credentials_file_permissions")
            return Binding.model_validate_json(self.credentials.read_bytes())
        except FileNotFoundError:
            return None

    def bind(self, binding):
        payload = binding.model_dump()
        payload["token"] = binding.token.get_secret_value()
        fd, name = tempfile.mkstemp(dir=self.directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(payload, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(name, self.credentials)
        finally:
            Path(name).unlink(missing_ok=True)

    def unbind(self):
        binding = self.binding()
        self.credentials.unlink(missing_ok=True)
        if binding:
            with self.connect(write=True) as db:
                db.execute("DELETE FROM context WHERE bot=?", (binding.bot,))

    def cursor(self, bot):
        with self.connect() as db:
            row = db.execute("SELECT value FROM cursor WHERE bot=?", (bot,)).fetchone()
            return row[0] if row else ""

    def ingest(self, bot, messages, cursor):
        stamp = time()
        with self.connect(write=True) as db:
            for message in messages:
                if not isinstance(message, dict) or message.get("message_type") != 1:
                    continue
                peer = message.get("from_user_id")
                if not isinstance(peer, str) or not peer:
                    continue
                message_id = message.get("message_id")
                if message_id is None:
                    message_id = message.get("seq", message.get("client_id"))
                if message_id is None:
                    encoded = json.dumps(message, sort_keys=True, ensure_ascii=False).encode()
                    message_id = hashlib.sha256(encoded).hexdigest()
                items = message.get("item_list") or []
                if not isinstance(items, list):
                    items = []
                text = "\n".join(
                    item["text_item"]["text"] for item in items
                    if isinstance(item, dict) and item.get("type") == 1 and isinstance(item.get("text_item"), dict)
                    and isinstance(item["text_item"].get("text"), str)
                )
                inserted = db.execute(
                    "INSERT OR IGNORE INTO inbox(bot,peer,message_id,text,received,handled) VALUES(?,?,?,?,?,?)",
                    (bot, peer, str(message_id), text, stamp, int(not text)),
                ).rowcount
                token = message.get("context_token")
                if inserted and isinstance(token, str) and token:
                    db.execute("INSERT INTO context VALUES(?,?,?,?) ON CONFLICT(bot,peer) DO UPDATE "
                               "SET token=excluded.token,updated=excluded.updated", (bot, peer, token, stamp))
            db.execute("INSERT INTO cursor VALUES(?,?) ON CONFLICT(bot) DO UPDATE SET value=excluded.value",
                       (bot, cursor))

    def context(self, bot, peer):
        with self.connect() as db:
            row = db.execute("SELECT token FROM context WHERE bot=? AND peer=?", (bot, peer)).fetchone()
            return row[0] if row else None

    def pending(self, bot):
        with self.connect() as db:
            return db.execute("SELECT * FROM inbox WHERE bot=? AND handled=0 ORDER BY seq LIMIT 32",
                              (bot,)).fetchall()

    def last_inbound(self, bot, peer, *, db=None):
        if db is None:
            with self.connect() as conn:
                return self.last_inbound(bot, peer, db=conn)
        return db.execute("SELECT seq,received FROM inbox WHERE bot=? AND peer=? ORDER BY seq DESC LIMIT 1",
                          (bot, peer)).fetchone()

    def start_audit(self, binding, chunk_size):
        with self.connect(write=True) as db:
            anchor = self.last_inbound(binding.bot, binding.owner, db=db)
            if not anchor:
                raise ValueError("audit_requires_inbound_baseline")
            results = []
            for hours in (1, 6, 12, 24, 48, 72, 168):
                due = anchor["received"] + hours * 3600
                if due <= time():
                    continue
                tag = f"{anchor['seq']}-{hours}h"
                ident = self.enqueue("!audit", f"{binding.bot}:{tag}", binding.bot, binding.owner,
                                     "info", f"WeChat Service 主动推送验证 {tag}", chunk_size, due=due, db=db)
                db.execute("INSERT OR IGNORE INTO audit(notice,bot,peer,interval_hours,anchor_seq,anchor_at,due) "
                           "VALUES(?,?,?,?,?,?,?)",
                           (ident, binding.bot, binding.owner, hours, anchor["seq"], anchor["received"], due))
                results.append({"id": ident, "hours": hours, "due": due})
            if not results:
                raise ValueError("audit_baseline_too_old")
            return results

    def audit_results(self):
        with self.connect() as db:
            rows = db.execute("SELECT notice,interval_hours,anchor_seq,anchor_at,due,observed,observed_at FROM audit "
                              "ORDER BY anchor_seq,interval_hours").fetchall()
        return [{**dict(row), "api": self.summarize(row["notice"])} for row in rows]

    def observe(self, ident, observed):
        with self.connect(write=True) as db:
            return db.execute("UPDATE audit SET observed=?,observed_at=? WHERE notice=? AND due<=?",
                              (observed, time(), ident, time())).rowcount

    def handled(self, seq):
        with self.connect(write=True) as db:
            db.execute("UPDATE inbox SET handled=1 WHERE seq=?", (seq,))

    def enqueue(self, client, key, bot, peer, level, text, chunk_size, *, due=None, db=None):
        if db is None:
            with self.connect(write=True) as conn:
                return self.enqueue(client, key, bot, peer, level, text, chunk_size, due=due, db=conn)
        fingerprint = hashlib.sha256(json.dumps([level, text], ensure_ascii=False).encode()).hexdigest()
        existing = db.execute("SELECT id,fingerprint FROM notices WHERE client=? AND request_key=?",
                              (client, key)).fetchone()
        if existing:
            if existing["fingerprint"] != fingerprint:
                raise Conflict("idempotency_conflict")
            return existing["id"]
        ident = uuid4().hex
        db.execute("INSERT INTO notices VALUES(?,?,?,?,?,?,?,?)",
                   (ident, client, key, fingerprint, bot, peer, level, time()))
        db.executemany("INSERT INTO parts(notice,n,text,due) VALUES(?,?,?,?)",
                       ((ident, i // chunk_size, text[i:i + chunk_size], due or time())
                        for i in range(0, len(text), chunk_size)))
        return ident

    def recover(self):
        with self.connect(write=True) as db:
            db.execute("UPDATE parts SET state='unknown',error='interrupted_send',resolved_at=? WHERE state='sending'",
                       (time(),))

    def claim(self, bot):
        with self.connect(write=True) as db:
            row = db.execute("""
              SELECT p.*,n.peer,n.level,n.client,a.anchor_seq
              FROM parts p JOIN notices n ON n.id=p.notice
              LEFT JOIN prefs f ON f.bot=n.bot AND f.peer=n.peer
              LEFT JOIN audit a ON a.notice=n.id
              WHERE n.bot=? AND p.state='queued' AND p.due<=?
              AND (n.client IN ('!reply','!audit') OR n.level='critical' OR COALESCE(f.muted,0)=0)
              AND NOT EXISTS(SELECT 1 FROM parts prior WHERE prior.notice=p.notice AND prior.n<p.n
                             AND prior.state<>'accepted')
              ORDER BY p.due,p.notice,p.n LIMIT 1
            """, (bot, time())).fetchone()
            if row:
                db.execute("UPDATE parts SET state='sending',attempts=attempts+1,attempted_at=? WHERE notice=? AND n=?",
                           (time(), row["notice"], row["n"]))
            return row

    def settle(self, row, state, error=None, delay=0):
        with self.connect(write=True) as db:
            db.execute("UPDATE parts SET state=?,error=?,due=?,resolved_at=? WHERE notice=? AND n=? AND state='sending'",
                       (state, error, time() + delay, time(), row["notice"], row["n"]))

    def summarize(self, ident, client=None):
        with self.connect() as db:
            row = db.execute("SELECT id,created FROM notices WHERE id=? AND (? IS NULL OR client=?)",
                             (ident, client, client)).fetchone()
            if not row:
                return None
            parts = db.execute("SELECT state,attempts,error,attempted_at,resolved_at FROM parts WHERE notice=? ORDER BY n",
                               (ident,)).fetchall()
        states = {part["state"] for part in parts}
        state = "unknown" if "unknown" in states else "failed" if "failed" in states else (
            "accepted" if states == {"accepted"} else "queued"
        )
        return {**dict(row), "state": state, "delivery": "unconfirmed",
                "parts": [dict(part) for part in parts]}

    def notices(self):
        with self.connect() as db:
            return [row[0] for row in db.execute("SELECT id FROM notices ORDER BY created DESC LIMIT 100")]

    def retry(self, ident):
        with self.connect(write=True) as db:
            return db.execute("UPDATE parts SET state='queued',attempts=0,due=?,error=NULL "
                              "WHERE notice=? AND state='failed' AND COALESCE(error,'')<>'audit_interaction'",
                              (time(), ident)).rowcount

    def preferences(self, bot, peer, *, model=None, muted=None, reset=False):
        with self.connect(write=True) as db:
            db.execute("INSERT OR IGNORE INTO prefs(bot,peer,session) VALUES(?,?,?)", (bot, peer, uuid4().hex))
            if reset:
                db.execute("UPDATE prefs SET session=? WHERE bot=? AND peer=?", (uuid4().hex, bot, peer))
            if model is not None:
                db.execute("UPDATE prefs SET model=? WHERE bot=? AND peer=?", (model, bot, peer))
            if muted is not None:
                db.execute("UPDATE prefs SET muted=? WHERE bot=? AND peer=?", (int(muted), bot, peer))
            return dict(db.execute("SELECT * FROM prefs WHERE bot=? AND peer=?", (bot, peer)).fetchone())

    def history(self, session):
        with self.connect() as db:
            return list(reversed(db.execute("SELECT user_text,reply FROM turns WHERE session=? "
                                            "ORDER BY id DESC LIMIT 40", (session,)).fetchall()))

    def used(self, bot, peer, day):
        with self.connect() as db:
            row = db.execute("SELECT tokens FROM usage WHERE bot=? AND peer=? AND day=?", (bot, peer, day)).fetchone()
            return row[0] if row else 0

    def reserve_usage(self, bot, peer, day, amount, limit):
        with self.connect(write=True) as db:
            row = db.execute("SELECT tokens FROM usage WHERE bot=? AND peer=? AND day=?", (bot, peer, day)).fetchone()
            if (row[0] if row else 0) + amount > limit:
                return False
            self.add_usage(db, bot, peer, day, amount)
            return True

    @staticmethod
    def add_usage(db, bot, peer, day, amount):
        db.execute("INSERT INTO usage VALUES(?,?,?,?) ON CONFLICT(bot,peer,day) DO UPDATE "
                   "SET tokens=tokens+excluded.tokens", (bot, peer, day, amount))
