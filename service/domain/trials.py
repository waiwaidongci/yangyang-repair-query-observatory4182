"""Small randomized trials that decide whether a rewrite may take more traffic."""
from hashlib import sha256

from . import events, inventory, signals

DDL = (
    """CREATE TABLE IF NOT EXISTS trial(
       id TEXT PRIMARY KEY, source TEXT NOT NULL, proposal TEXT NOT NULL REFERENCES proposal(id),
       original TEXT NOT NULL, proposed TEXT NOT NULL, corpus INTEGER NOT NULL REFERENCES corpus(revision),
       percent INTEGER NOT NULL, state TEXT NOT NULL
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS trial_live ON trial(source,original)
       WHERE state='running'""",
)
STATES = frozenset({"running", "stopped"})


def placement(trial, percent, search):
    """Stable split: a retried search never switches groups."""
    if not isinstance(search, str) or not 1 <= len(search) <= 200:
        raise ValueError("Trial search key must be 1–200 characters")
    seed = sha256(f"trial:{trial}\x1f{search}".encode()).hexdigest()
    enrolled = int(sha256(seed.encode()).hexdigest(), 16) % 100 < percent
    group = "rewrite" if int(sha256((seed + "g").encode()).hexdigest(), 16) % 2 == 0 else "original"
    return {"enrolled": enrolled, "group": group}


def start(db, data):
    identity = events.identifier(data["trial"])
    percent = events.integer(data["percent"], 1, 100)
    source, proposal_id = events.identifier(data["source"]), events.identifier(data["proposal"])
    live = inventory.active(db)
    if live is None:
        raise ValueError("No live corpus")
    proposal = db.execute("SELECT * FROM proposal WHERE id=?", (proposal_id,)).fetchone()
    if proposal is None or proposal["source"] != source:
        raise ValueError("Proposal does not belong to this source")
    if proposal["stage"] != "ready" or proposal["corpus"] != live:
        raise ValueError("Replay proposal against the current corpus before starting a trial")
    if db.execute("SELECT 1 FROM trial WHERE id=?", (identity,)).fetchone():
        raise ValueError("Trial identifier already exists")
    if db.execute("""SELECT 1 FROM trial WHERE source=? AND original=? AND state='running'""",
                  (source, proposal["before_query"])).fetchone():
        raise ValueError("A trial is already running for this query")
    current = db.execute("SELECT coalesce(max(version),0) FROM policy_release WHERE source=?",
                         (source,)).fetchone()[0]
    if db.execute("SELECT 1 FROM rewrite WHERE source=? AND version=? AND before_query=?",
                  (source, current, proposal["before_query"])).fetchone():
        raise ValueError("Rewrite is already published for this query")
    db.execute("INSERT INTO trial VALUES(?,?,?,?,?,?,?, 'running')",
               (identity, source, proposal_id, proposal["before_query"], proposal["after_query"],
                live, percent))
    return {"trial": identity, "source": source, "proposal": proposal_id,
            "query": proposal["before_query"], "proposed": proposal["after_query"],
            "percent": percent, "corpus": live, "state": "running"}


def record(db, identity):
    row = db.execute("SELECT * FROM trial WHERE id=?", (events.identifier(identity),)).fetchone()
    if row is None:
        raise ValueError("Unknown trial")
    return dict(row)


def route(db, data):
    """Serve one search in a trial, falling back when the rewrite lost its hits."""
    source, phrase = events.identifier(data["source"]), events.query(data["query"])
    trial = db.execute(
        """SELECT * FROM trial WHERE source=? AND original=? AND state='running'""",
        (source, phrase),
    ).fetchone()
    if trial is None:
        latest = db.execute(
            """SELECT state FROM trial WHERE source=? AND original=?
               ORDER BY rowid DESC LIMIT 1""", (source, phrase),
        ).fetchone()
        reason = "trial_stopped" if latest and latest["state"] == "stopped" else "no_trial"
        return {"trial": None, "enrolled": False, "effective": phrase, "reason": reason}
    placed = placement(trial["id"], trial["percent"], data.get("search", phrase))
    if not placed["enrolled"]:
        return {"trial": trial["id"], "enrolled": False, "effective": phrase, "reason": "not_enrolled"}
    revision = inventory.active(db)
    if revision is None:
        raise ValueError("No live corpus")
    replay = signals.replay_delta(db, revision, trial["original"], trial["proposed"])
    group = placed["group"]
    fallback = group == "rewrite" and not replay["good"]
    if group == "original":
        effective, reason = trial["original"], "trial_original"
    elif fallback:
        effective, reason = trial["original"], "trial_fallback"
    else:
        effective, reason = trial["proposed"], "trial_rewrite"
    return {"trial": trial["id"], "enrolled": True, "group": group, "fallback": fallback,
            "effective": effective, "reason": reason, "corpus": revision,
            "suitable": replay["good"], "results": inventory.seek(db, revision, effective)}


def _blank(corpus):
    return {"corpus": corpus, "received": 0, "current": False,
            "original": {"total": 0, "zero": 0, "unsampled": 0, "words": {},
                         "zero_rate": None, "qualified": False},
            "rewrite": {"total": 0, "zero": 0, "fallback": 0, "fallback_zero": 0,
                        "unsampled": 0, "words": {}, "zero_rate": None, "qualified": False}}


def _finish(bucket, minimum, live):
    original, rewrite = bucket["original"], bucket["rewrite"]
    original["zero_rate"] = round(original["zero"] / original["total"], 4) if original["total"] else None
    rewrite["zero_rate"] = round(rewrite["zero"] / rewrite["total"], 4) if rewrite["total"] else None
    original["qualified"] = original["total"] >= minimum
    rewrite["qualified"] = rewrite["total"] >= minimum
    bucket["current"] = bucket["corpus"] == live
    return bucket


def report(db, data):
    trial = record(db, data["trial"])
    start, end = events.interval(data["start"], data["end"])
    minimum = events.integer(data.get("minimum", 3), 1, 5000)
    live = inventory.active(db)
    buckets = {}
    # Late records are booked under the index and the words they were served with.
    for row in db.execute(
        """SELECT corpus,grp,effective,fallback,sampled,count(*) AS total,sum(count=0) AS zero
           FROM observation WHERE trial=? AND minute>=? AND minute<?
           GROUP BY corpus,grp,effective,fallback,sampled""",
        (trial["id"], start, end),
    ):
        bucket = buckets.setdefault(row["corpus"], _blank(row["corpus"]))
        bucket["received"] += row["total"]
        stats = bucket[row["grp"]]
        if not row["sampled"]:
            stats["unsampled"] += row["total"]
            continue
        stats["words"][row["effective"]] = stats["words"].get(row["effective"], 0) + row["total"]
        if row["grp"] == "rewrite" and row["fallback"]:
            stats["fallback"] += row["total"]
            stats["fallback_zero"] += row["zero"]
        else:
            stats["total"] += row["total"]
            stats["zero"] += row["zero"]
    indices = []
    for corpus in sorted(buckets):
        bucket = _finish(buckets[corpus], minimum, live)
        bucket["replay"] = signals.replay_delta(db, corpus, trial["original"], trial["proposed"])
        indices.append(bucket)
    current = buckets.get(live)
    groups = _finish(current, minimum, live) if current else _blank(live)
    replay = (signals.replay_delta(db, live, trial["original"], trial["proposed"]) if live is not None
              else {"before": [], "after": [], "added": [], "lost": [], "good": False})
    verdict = _verdict(trial, live, current, groups, replay)
    return {"trial": trial["id"], "source": trial["source"], "query": trial["original"],
            "proposed": trial["proposed"], "percent": trial["percent"], "state": trial["state"],
            "corpus": live, "start": start, "end": end, "minimum": minimum,
            "groups": groups, "indices": indices, "replay": replay, **verdict}


def _verdict(trial, live, current, groups, replay):
    """Widen only when both groups have sound current-index evidence and the rewrite misses less."""
    original, rewrite = groups["original"], groups["rewrite"]
    blockers = []
    if trial["state"] != "running":
        blockers.append("trial_not_running")
    if live is None:
        blockers.append("no_live_corpus")
    elif current is None:
        blockers.append("no_current_index_samples")
    else:
        if not original["qualified"]:
            blockers.append("insufficient_original_samples")
        if not rewrite["qualified"]:
            blockers.append("insufficient_rewrite_samples")
        if not replay["good"]:
            blockers.append("rewrite_not_suitable_on_current_index")
        if (original["zero_rate"] is not None and rewrite["zero_rate"] is not None
                and rewrite["zero_rate"] >= original["zero_rate"]):
            blockers.append("rewrite_zero_rate_not_lower")
    return {"expandable": not blockers, "blockers": blockers}


def expand(db, data):
    trial = record(db, data["trial"])
    if trial["state"] != "running":
        raise ValueError("Trial is not active")
    percent = events.integer(data["percent"], 1, 100)
    if percent <= trial["percent"]:
        raise ValueError("Expansion must increase the trial share")
    evidence = report(db, dict(data))
    if not evidence["expandable"]:
        raise ValueError("Trial has not met expansion evidence")
    db.execute("UPDATE trial SET percent=? WHERE id=?", (percent, trial["id"]))
    return {"trial": trial["id"], "percent": percent, "state": "running",
            "previous": trial["percent"], "evidence": evidence}


def stop(db, data):
    trial = record(db, data["trial"])
    if trial["state"] != "running":
        raise ValueError("Trial is not running")
    db.execute("UPDATE trial SET state='stopped' WHERE id=?", (trial["id"],))
    return {"trial": trial["id"], "state": "stopped"}
