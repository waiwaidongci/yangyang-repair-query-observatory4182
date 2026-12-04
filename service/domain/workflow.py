"""Operator actions for repair-query incidents and online updates."""
from . import events, inventory, rules, signals, trials


def configure(db):
    for statement in events.DDL + inventory.DDL + rules.DDL + trials.DDL:
        db.execute(statement)
    events.migrate(db)
    db.execute(
        """CREATE TABLE IF NOT EXISTS incident_review(
            source TEXT NOT NULL, query TEXT NOT NULL, at INTEGER NOT NULL, status TEXT NOT NULL,
            note TEXT NOT NULL, corpus INTEGER, PRIMARY KEY(source,query,at)
        )"""
    )


def add_events(db, data):
    return events.ingest(db, data["events"])


def begin_corpus(db, data):
    return inventory.create(db, data["name"])


def load_corpus(db, data):
    return inventory.load(db, data["revision"], data["documents"])


def publish_corpus(db, data):
    return inventory.publish(db, data["revision"], data.get("expected_active"))


def checkpoint(db, data):
    return events.checkpoint(db, data["source"], data["upto"])


def review_pool(db, data):
    coverage = events.coverage(db, data["source"], data["start"], data["end"])
    revision = inventory.active(db)
    work = signals.incidents(db, data["source"], data["start"], data["end"],
                             data.get("minimum", 3), data.get("confidence", 0.3))
    page_size = events.integer(data.get("limit", 20), 1, 50)
    limit = events.integer(data.get("suggestions", 3), 0, 10)
    rows = []
    for incident in work[:page_size]:
        row = incident.record()
        row["suggestions"] = signals.suggest(db, revision, incident.query, limit) if limit else []
        previous = db.execute(
            """SELECT at,status,note FROM incident_review WHERE source=? AND query=?
               ORDER BY at DESC LIMIT 1""", (data["source"], incident.query),
        ).fetchone()
        row["last_review"] = dict(previous) if previous else None
        rows.append(row)
    return {"source": data["source"], "count": len(work), "queries": [entry.query for entry in work[:page_size]],
            "incidents": rows, "corpus": revision, "coverage": coverage}


def review_incident(db, data):
    source = events.identifier(data["source"])
    phrase = events.query(data["query"])
    at = events.integer(data["at"])
    stage = data["status"]
    if stage not in {"investigate", "dismissed", "resolving"}:
        raise ValueError("Invalid review state")
    note = data.get("note", "").strip()
    if not note or len(note) > 300:
        raise ValueError("Review note must be 1–300 characters")
    revision = inventory.active(db)
    db.execute("INSERT INTO incident_review VALUES(?,?,?,?,?,?)",
               (source, phrase, at, stage, note, revision))
    return {"source": source, "query": phrase, "status": stage, "corpus": revision}


def submit_rewrite(db, data):
    return rules.submit(db, data)


def promote_rewrite(db, data):
    return rules.promote(db, data["proposal"], data["reviewer"], data["expected_version"])


def revert_rewrites(db, data):
    return rules.revert(db, data["source"], data["expected_version"], data["restore_version"])


def run_query(db, data):
    return rules.runtime(db, data["source"], data["query"])


def policy_report(db, data):
    source = events.identifier(data["source"])
    current = rules.version(db, source)
    ledger = [dict(row) for row in db.execute(
        """SELECT version,parent,corpus,operation,proposal FROM policy_release
           WHERE source=? ORDER BY version DESC LIMIT 100""", (source,),
    )]
    return {"source": source, "version": current, "rewrites": rules.dictionary(db, source, current),
            "releases": ledger}


def proposal_card(db, data):
    proposal = rules.proposal(db, data["proposal"])
    revision = inventory.active(db)
    report = signals.replay_delta(db, revision, proposal["before_query"], proposal["after_query"])
    return {"proposal": proposal, "live_corpus": revision, "stale": revision != proposal["corpus"],
            "current_replay": report}


def evidence_window(db, data):
    coverage = events.coverage(db, data["source"], data["start"], data["end"])
    terms = signals.supporting_observations(db, data["source"], data["start"],
                                           data["end"], data["queries"])
    return {"coverage": coverage, "terms": terms}


def source_activity(db, data):
    return events.source_activity(db, data["start"], data["end"])


def corpus_report(db, data):
    return inventory.corpus_report(db, data["revision"])


def timeline(db, data):
    return signals.series(db, data["source"], data["query"], data["start"], data["end"],
                          data.get("bucket_minutes", 60))


def replay_proposal(db, data):
    return rules.rerun_proposal(db, data["proposal"], data["expected_corpus"])


def review_history(db, data):
    phrase = events.query(data["query"])
    source = events.identifier(data["source"])
    limit = events.integer(data.get("limit", 10), 1, 100)
    records = db.execute(
        """SELECT at,status,note,corpus FROM incident_review
           WHERE source=? AND query=? ORDER BY at DESC LIMIT ?""", (source, phrase, limit)
    )
    return {"source": source, "query": phrase, "history": [dict(row) for row in records]}


def unresolved(db, data):
    rows = review_pool(db, dict(data, suggestions=0))
    selected = []
    for row in rows["incidents"]:
        if row["last_review"] and row["last_review"]["status"] == "dismissed":
            continue
        selected.append({"query": row["query"], "urgency": row["urgency"], "misses": row["zero"]})
    return {"corpus": rows["corpus"], "open_items": selected, "source": rows["source"]}


def compare_queries(db, data):
    original, candidate = events.query(data["original"]), events.query(data["candidate"])
    start, end = events.interval(data["start"], data["end"])
    revision = inventory.active(db)
    evidence = signals.supporting_observations(db, data["source"], start, end, [original, candidate])
    replay = signals.replay_delta(db, revision, original, candidate)
    return {"source": data["source"], "corpus": revision, "original": original,
            "candidate": candidate, "observed": evidence, "replay": replay}


def start_trial(db, data):
    return trials.start(db, data)


def trial_route(db, data):
    return trials.route(db, data)


def trial_report(db, data):
    return trials.report(db, data)


def expand_trial(db, data):
    return trials.expand(db, data)


def stop_trial(db, data):
    return trials.stop(db, data)


ACTIONS = {
    "add-events": add_events, "checkpoint": checkpoint, "create-corpus": begin_corpus,
    "load-corpus": load_corpus, "publish-corpus": publish_corpus, "review-pool": review_pool,
    "review-incident": review_incident, "submit-rewrite": submit_rewrite,
    "promote-rewrite": promote_rewrite, "revert-rewrites": revert_rewrites,
    "run-query": run_query, "policy-report": policy_report, "proposal-card": proposal_card,
    "evidence-window": evidence_window, "source-activity": source_activity,
    "corpus-report": corpus_report, "timeline": timeline, "replay-proposal": replay_proposal,
    "review-history": review_history, "unresolved": unresolved, "compare-queries": compare_queries,
    "start-trial": start_trial, "trial-route": trial_route, "trial-report": trial_report,
    "expand-trial": expand_trial, "stop-trial": stop_trial,
}
