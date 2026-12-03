"""Searchable workshop knowledge revisions and low-cost lexical evidence."""
from collections import Counter
from dataclasses import dataclass
import math

from .events import identifier, integer, query

DDL = (
    """CREATE TABLE IF NOT EXISTS corpus(
       revision INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, status TEXT NOT NULL
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS corpus_live ON corpus(status) WHERE status='live'""",
    """CREATE TABLE IF NOT EXISTS topic(
       revision INTEGER NOT NULL REFERENCES corpus(revision), doc TEXT NOT NULL,
       title TEXT NOT NULL, terms TEXT NOT NULL, category TEXT NOT NULL,
       PRIMARY KEY(revision,doc)
    )""",
    """CREATE TABLE IF NOT EXISTS term_posting(
       revision INTEGER NOT NULL, doc TEXT NOT NULL, term TEXT NOT NULL, tf INTEGER NOT NULL,
       FOREIGN KEY(revision,doc) REFERENCES topic(revision,doc) ON DELETE CASCADE,
       PRIMARY KEY(revision,term,doc)
    )""",
)


@dataclass(frozen=True)
class Document:
    doc: str
    title: str
    terms: tuple[str, ...]
    category: str

    @classmethod
    def parse(cls, raw):
        doc = identifier(raw["doc"])
        title = raw["title"].strip()
        terms = query(title).split()
        descriptors = raw.get("keywords", [])
        if not isinstance(descriptors, list) or len(descriptors) > 24:
            raise ValueError("Topic keywords must be a list of at most 24 phrases")
        for descriptor in descriptors:
            terms.extend(query(descriptor).split())
        return cls(doc, title, tuple(terms), identifier(raw["category"]))


def create(db, name):
    label = identifier(name)
    existing = db.execute("SELECT revision,status FROM corpus WHERE name=?", (label,)).fetchone()
    if existing:
        return {"revision": existing["revision"], "created": False}
    inserted = db.execute("INSERT INTO corpus(name,status) VALUES(?,'draft')", (label,))
    return {"revision": inserted.lastrowid, "created": True}


def active(db):
    row = db.execute("SELECT revision FROM corpus WHERE status='live'").fetchone()
    return row[0] if row else None


def require(db, revision, state=None):
    revision = integer(revision, 1)
    found = db.execute("SELECT status FROM corpus WHERE revision=?", (revision,)).fetchone()
    if found is None or (state and found[0] != state):
        raise ValueError("Corpus revision is unavailable for this operation")
    return found[0]


def load(db, revision, raw):
    require(db, revision, "draft")
    if not isinstance(raw, list) or not 1 <= len(raw) <= 500:
        raise ValueError("Load requires 1–500 topics")
    accepted = set()
    rejected = []
    for offset, record in enumerate(raw):
        try:
            row = Document.parse(record)
            if row.doc in accepted:
                raise ValueError("Document appears twice in the same upload")
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            rejected.append({"row": offset, "reason": str(exc)})
            continue
        accepted.add(row.doc)
        db.execute("DELETE FROM topic WHERE revision=? AND doc=?", (revision, row.doc))
        db.execute("INSERT INTO topic VALUES(?,?,?,?,?)",
                   (revision, row.doc, row.title, " ".join(row.terms), row.category))
        db.executemany("INSERT INTO term_posting VALUES(?,?,?,?)",
                       ((revision, row.doc, term, count) for term, count in Counter(row.terms).items()))
    return {"revision": revision, "accepted": len(accepted), "rejected": rejected}


def publish(db, revision, expected):
    current = active(db)
    if current != expected:
        raise ValueError("Live corpus changed")
    require(db, revision, "draft")
    count = db.execute("SELECT count(*) FROM topic WHERE revision=?", (revision,)).fetchone()[0]
    if not count:
        raise ValueError("Empty corpus cannot go live")
    db.execute("UPDATE corpus SET status='archived' WHERE status='live'")
    db.execute("UPDATE corpus SET status='live' WHERE revision=?", (revision,))
    return {"revision": revision, "previous": current, "documents": count}


def seek(db, revision, phrase, limit=10):
    if revision is None:
        return []
    normalized = query(phrase)
    terms = tuple(dict.fromkeys(normalized.split()))
    placeholders = ",".join("?" for _ in terms)
    postings = list(db.execute(
        f"""SELECT term,tf,doc,title,category,terms FROM term_posting JOIN topic USING(revision,doc)
            WHERE revision=? AND term IN ({placeholders})""", (revision, *terms)
    ))
    df = Counter(row["term"] for row in postings)
    scores = {}
    by_term = {}
    total = db.execute("SELECT count(*) FROM topic WHERE revision=?", (revision,)).fetchone()[0]
    for row in postings:
        doc = row["doc"]
        entry = by_term.setdefault(doc, {"doc": doc, "title": row["title"],
                                         "category": row["category"], "matches": []})
        entry["matches"].append(row["term"])
        scores[doc] = scores.get(doc, 0) + math.log(1 + total / df[row["term"]]) * min(2, row["tf"])
    for doc, row in by_term.items():
        row["matches"].sort()
        row["score"] = round(scores[doc] + len(row["matches"]) / len(terms), 6)
    rank = sorted(by_term.values(), key=lambda row: (-row["score"], row["doc"]))
    return rank[:integer(limit, 1, 100)]


def vocabulary(db, revision):
    if revision is None:
        return []
    return [row[0] for row in db.execute(
        "SELECT DISTINCT term FROM term_posting WHERE revision=? ORDER BY term", (revision,),
    )]


def corpus_report(db, revision):
    status = require(db, revision)
    records = list(db.execute(
        """SELECT category,count(*) AS documents FROM topic
           WHERE revision=? GROUP BY category ORDER BY category""", (revision,)
    ))
    return {"revision": revision, "status": status, "vocabulary_size": len(vocabulary(db, revision)),
            "categories": [dict(row) for row in records]}
