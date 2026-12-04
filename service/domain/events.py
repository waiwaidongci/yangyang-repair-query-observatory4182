"""Bounded ingestion of anonymous search outcomes and filter decisions."""
from dataclasses import dataclass
from hashlib import sha256
import re
import unicodedata

DDL = (
    """CREATE TABLE IF NOT EXISTS observation(
       event_id TEXT PRIMARY KEY, minute INTEGER NOT NULL, query TEXT NOT NULL,
       source TEXT NOT NULL, count INTEGER NOT NULL, sampled INTEGER NOT NULL,
       fingerprint TEXT NOT NULL, corpus INTEGER, grp TEXT, effective TEXT,
       fallback INTEGER NOT NULL DEFAULT 0, trial TEXT
    )""",
    """CREATE INDEX IF NOT EXISTS observation_window ON observation(source,minute,query)""",
    """CREATE TABLE IF NOT EXISTS query_signal_cursor(
       source TEXT PRIMARY KEY, upto INTEGER NOT NULL
    )""",
)
# Older databases predate trial attribution; add the columns without losing rows.
COLUMNS = (
    ("corpus", "INTEGER"),
    ("grp", "TEXT"),
    ("effective", "TEXT"),
    ("fallback", "INTEGER NOT NULL DEFAULT 0"),
    ("trial", "TEXT"),
)
ATTRIBUTION = ("trial", "group", "corpus", "effective", "fallback")
GROUPS = frozenset({"original", "rewrite"})
PII = re.compile(r"\b[^\s@]+@[^\s@]+\b|\d{6,}|(?:\+\d[\s-]*)?(?:\d[\s-]*){8,}")


def migrate(db):
    present = {row[1] for row in db.execute("PRAGMA table_info(observation)")}
    for name, declaration in COLUMNS:
        if name not in present:
            db.execute(f"ALTER TABLE observation ADD COLUMN {name} {declaration}")


def query(raw):
    if not isinstance(raw, str) or not 1 <= len(raw) <= 200:
        raise ValueError("Search text must be 1–200 characters")
    folded = unicodedata.normalize("NFKC", raw).casefold()
    if PII.search(folded):
        raise ValueError("Potential personal data was excluded")
    output = " ".join(re.findall(r"[^\W_]+", folded))
    if not output or len(output.split()) > 20:
        raise ValueError("Search text must have between 1 and 20 terms")
    return output


def identifier(raw):
    if not isinstance(raw, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", raw):
        raise ValueError("Malformed observation identifier")
    return raw


def integer(raw, lower=0, upper=10**9):
    if type(raw) is not int or not lower <= raw <= upper:
        raise ValueError(f"Expected integer between {lower} and {upper}")
    return raw


@dataclass(frozen=True)
class Event:
    event_id: str
    minute: int
    phrase: str
    source: str
    count: int
    sampled: bool
    trial: str | None = None
    corpus: int | None = None
    group: str | None = None
    effective: str | None = None
    fallback: bool = False

    @classmethod
    def parse(cls, raw):
        sampled = raw.get("sampled", True)
        if type(sampled) is not bool:
            raise ValueError("Sample flag must be a boolean")
        phrase = query(raw["query"])
        source = identifier(raw["source"])
        if any(name in raw for name in ATTRIBUTION):
            trial = identifier(raw["trial"])
            group = raw["group"]
            if group not in GROUPS:
                raise ValueError("Trial group must be original or rewrite")
            corpus = integer(raw["corpus"], 1)
            effective = query(raw["effective"])
            fallback = raw.get("fallback", False)
            if type(fallback) is not bool:
                raise ValueError("Fallback flag must be a boolean")
            if group == "original":
                if fallback:
                    raise ValueError("Only the rewrite group can fall back")
                if effective != phrase:
                    raise ValueError("The original group must serve the original query")
            elif fallback:
                if effective != phrase:
                    raise ValueError("Fallback must serve the original query")
            elif effective == phrase:
                raise ValueError("The rewrite group must serve the rewritten query")
        else:
            trial = corpus = group = effective = None
            fallback = False
        return cls(identifier(raw["event"]), integer(raw["minute"]), phrase, source,
                   integer(raw["result_count"], upper=50000), sampled,
                   trial, corpus, group, effective, fallback)

    def digest(self):
        parts = (str(self.minute), self.phrase, self.source, str(self.count), str(self.sampled),
                 self.trial or "", str(self.corpus or ""), self.group or "",
                 self.effective or "", str(int(self.fallback)))
        return sha256("\x1f".join(parts).encode()).hexdigest()


def ingest(db, batch):
    if not isinstance(batch, list) or not 1 <= len(batch) <= 500:
        raise ValueError("Observation batch must contain 1–500 events")
    written = duplicate = 0
    rejected = []
    for offset, raw in enumerate(batch):
        try:
            event = Event.parse(raw)
        except (KeyError, ValueError, AttributeError, TypeError) as exc:
            rejected.append({"row": offset, "reason": str(exc)})
            continue
        if event.trial is not None:
            attribution = db.execute(
                "SELECT source,original,proposed FROM trial WHERE id=?", (event.trial,)
            ).fetchone()
            unknown = db.execute("SELECT 1 FROM corpus WHERE revision=?", (event.corpus,)).fetchone()
            if (attribution is None or attribution["source"] != event.source
                    or attribution["original"] != event.phrase or unknown is None):
                rejected.append({"row": offset, "reason": "trial_attribution_conflict"})
                continue
            served = attribution["original"] if event.group == "original" or event.fallback \
                else attribution["proposed"]
            if event.effective != served:
                rejected.append({"row": offset, "reason": "trial_attribution_conflict"})
                continue
        existing = db.execute("SELECT fingerprint FROM observation WHERE event_id=?",
                              (event.event_id,)).fetchone()
        if existing:
            if existing["fingerprint"] == event.digest():
                duplicate += 1
            else:
                rejected.append({"row": offset, "reason": "event_id_conflict"})
            continue
        db.execute(
            """INSERT INTO observation(event_id,minute,query,source,count,sampled,fingerprint,
                                        corpus,grp,effective,fallback,trial)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (event.event_id, event.minute, event.phrase, event.source, event.count,
             event.sampled, event.digest(), event.corpus, event.group, event.effective,
             int(event.fallback), event.trial),
        )
        written += 1
    return {"written": written, "duplicates": duplicate, "rejected": rejected}


def interval(start, end):
    lower, upper = integer(start), integer(end)
    if not 0 < upper - lower <= 60 * 24 * 31:
        raise ValueError("Observation range must be 1 minute to 31 days")
    return lower, upper


def counts(db, source, start, end):
    lo, hi = interval(start, end)
    return {
        phrase: (total, zero)
        for phrase, total, zero in db.execute(
            """SELECT query,count(*),sum(count=0) FROM observation
               WHERE source=? AND minute>=? AND minute<? AND sampled=1 GROUP BY query""",
            (identifier(source), lo, hi),
        )
    }


def checkpoint(db, source, upto):
    source, upto = identifier(source), integer(upto)
    existing = db.execute("SELECT upto FROM query_signal_cursor WHERE source=?", (source,)).fetchone()
    if existing and upto < existing["upto"]:
        raise ValueError("Observation checkpoint cannot move backwards")
    db.execute("INSERT INTO query_signal_cursor VALUES(?,?) ON CONFLICT(source) DO UPDATE SET upto=excluded.upto",
               (source, upto))
    pending = db.execute("SELECT count(*) FROM observation WHERE source=? AND minute>=?", (source, upto)).fetchone()
    return {"source": source, "checkpoint": upto, "pending": pending[0]}


def coverage(db, source, start, end):
    start, end = interval(start, end)
    row = db.execute(
        """SELECT count(*) AS received, coalesce(sum(sampled),0) AS sampled,
                  min(minute) AS first_minute,max(minute) AS last_minute
           FROM observation WHERE source=? AND minute>=? AND minute<?""", (identifier(source), start, end),
    ).fetchone()
    cursor = db.execute("SELECT upto FROM query_signal_cursor WHERE source=?", (source,)).fetchone()
    return {"source": source, "start": start, "end": end, **dict(row),
            "checkpoint": cursor["upto"] if cursor else None}


def source_activity(db, start, end):
    start, end = interval(start, end)
    rows = db.execute(
        """SELECT observation.source,count(*) AS received,sum(sampled) AS sampled,
                  sum(sampled AND count=0) AS misses,
                  max(query_signal_cursor.upto) AS checkpoint
           FROM observation LEFT JOIN query_signal_cursor USING(source)
           WHERE minute>=? AND minute<? GROUP BY observation.source
           ORDER BY observation.source""", (start, end)
    )
    return {"start": start, "end": end, "sources": [dict(row) for row in rows]}
