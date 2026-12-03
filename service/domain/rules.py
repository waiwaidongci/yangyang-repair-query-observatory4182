"""Historically reproducible, guarded query modifications."""
from . import events, inventory, signals

DDL = (
    """CREATE TABLE IF NOT EXISTS proposal(
       id TEXT PRIMARY KEY, source TEXT NOT NULL, before_query TEXT NOT NULL, after_query TEXT NOT NULL,
       corpus INTEGER NOT NULL REFERENCES corpus(revision), stage TEXT NOT NULL,
       reviewed_by TEXT, policy_version INTEGER
    )""",
    """CREATE TABLE IF NOT EXISTS policy_release(
       source TEXT NOT NULL, version INTEGER NOT NULL, parent INTEGER NOT NULL, corpus INTEGER NOT NULL,
       operation TEXT NOT NULL, proposal TEXT, PRIMARY KEY(source,version)
    )""",
    """CREATE TABLE IF NOT EXISTS rewrite(
       source TEXT NOT NULL, version INTEGER NOT NULL, before_query TEXT NOT NULL,
       after_query TEXT NOT NULL, proposal TEXT NOT NULL REFERENCES proposal(id),
       PRIMARY KEY(source,version,before_query),
       FOREIGN KEY(source,version) REFERENCES policy_release(source,version)
    )""",
)


def version(db, source):
    return db.execute("SELECT coalesce(max(version),0) FROM policy_release WHERE source=?",
                      (events.identifier(source),)).fetchone()[0]


def proposal(db, identifier):
    row = db.execute("SELECT * FROM proposal WHERE id=?", (events.identifier(identifier),)).fetchone()
    if row is None:
        raise ValueError("Unknown proposal")
    return dict(row)


def submit(db, data):
    source = events.identifier(data["source"])
    identity = events.identifier(data["proposal"])
    original, updated = events.query(data["original"]), events.query(data["proposed"])
    revision = inventory.active(db)
    if revision is None or original == updated:
        raise ValueError("Select a live corpus and a change to the original query")
    explained = signals.replay_delta(db, revision, original, updated)
    state = "ready" if explained["good"] else "rejected"
    db.execute("INSERT INTO proposal VALUES(?,?,?,?,?,?,NULL,NULL)",
               (identity, source, original, updated, revision, state))
    return {"proposal": identity, "stage": state, "corpus": revision, "replay": explained}


def copy_rules(db, source, version_id, old):
    db.execute(
        """INSERT INTO rewrite SELECT source,?,before_query,after_query,proposal FROM rewrite
           WHERE source=? AND version=?""", (version_id, source, old)
    )


def promote(db, identity, reviewer, expected):
    row = proposal(db, identity)
    live = inventory.active(db)
    if row["stage"] != "ready" or row["corpus"] != live:
        raise ValueError("Replay proposal against the current corpus before promotion")
    source = row["source"]
    current = version(db, source)
    if events.integer(expected) != current:
        raise ValueError("Binding policy version changed")
    existing = dictionary(db, source, current)
    existing[row["before_query"]] = row["after_query"]
    if set(existing) & set(existing.values()):
        raise ValueError("Rewrite targets cannot be other rewrite sources")
    new = current + 1
    db.execute("INSERT INTO policy_release VALUES(?,?,?,?,?,?)",
               (source, new, current, live, "promote", identity))
    copy_rules(db, source, new, current)
    db.execute(
        """INSERT INTO rewrite VALUES(?,?,?,?,?)
           ON CONFLICT(source,version,before_query) DO UPDATE SET
                after_query=excluded.after_query,proposal=excluded.proposal""",
        (source, new, row["before_query"], row["after_query"], identity),
    )
    db.execute("UPDATE proposal SET stage='promoted',reviewed_by=?,policy_version=? WHERE id=?",
               (events.identifier(reviewer), new, identity))
    return {"source": source, "proposal": identity, "version": new, "corpus": live}


def dictionary(db, source, version_id):
    return {row["before_query"]: row["after_query"] for row in db.execute(
        "SELECT before_query,after_query FROM rewrite WHERE source=? AND version=? ORDER BY before_query",
        (events.identifier(source), events.integer(version_id)),
    )}


def revert(db, source, expected, restore):
    source = events.identifier(source)
    current = version(db, source)
    restore = events.integer(restore)
    if current != events.integer(expected) or not 0 <= restore < current:
        raise ValueError("Rollback requires a current version and an older target")
    corpus = inventory.active(db)
    if corpus is None:
        raise ValueError("No live corpus")
    db.execute("INSERT INTO policy_release VALUES(?,?,?,?,?,NULL)",
               (source, current + 1, current, corpus, "rollback"))
    copy_rules(db, source, current + 1, restore)
    return {"source": source, "version": current + 1, "restored": restore, "corpus": corpus}


def runtime(db, source, original):
    source = events.identifier(source)
    phrase = events.query(original)
    revision = inventory.active(db)
    current = version(db, source)
    row = db.execute(
        "SELECT after_query,proposal FROM rewrite WHERE source=? AND version=? AND before_query=?",
        (source, current, phrase),
    ).fetchone()
    if row is None:
        return {"input": phrase, "effective": phrase, "policy_version": current, "corpus": revision,
                "reason": "no_rewrite", "results": inventory.seek(db, revision, phrase)}
    replay = signals.replay_delta(db, revision, phrase, row["after_query"])
    changed = replay["good"]
    effective = row["after_query"] if changed else phrase
    return {"input": phrase, "effective": effective, "policy_version": current, "corpus": revision,
            "reason": "promoted" if changed else "corpus_regression",
            "proposal": row["proposal"], "results": inventory.seek(db, revision, effective)}


def rerun_proposal(db, identity, expected_corpus):
    record = proposal(db, identity)
    actual = inventory.active(db)
    if actual is None or actual != events.integer(expected_corpus, 1):
        raise ValueError("Proposal replay requires the current corpus")
    if record["stage"] == "promoted":
        raise ValueError("Promoted proposals remain historical")
    result = signals.replay_delta(db, actual, record["before_query"], record["after_query"])
    stage = "ready" if result["good"] else "rejected"
    changed = db.execute(
        """UPDATE proposal SET corpus=?,stage=? WHERE id=? AND corpus=?""",
        (actual, stage, record["id"], record["corpus"]),
    )
    if changed.rowcount != 1:
        raise ValueError("Proposal changed during replay")
    return {"proposal": identity, "stage": stage, "corpus": actual, "replay": result}
