"""Statistical query incident scoring and viable repair candidates."""
from dataclasses import dataclass
from itertools import chain
from math import sqrt

from . import events, inventory


def lower_confidence(successes, total, z=1.96):
    if not total:
        return 0.0
    p = successes / total
    denominator = 1 + z**2 / total
    bound = (p + z**2 / (2 * total) -
             z * sqrt(p * (1 - p) / total + z**2 / (4 * total**2))) / denominator
    return max(0.0, bound)


def edit_distance(source, target):
    prev = list(range(len(target) + 1))
    for i, left in enumerate(source, 1):
        nxt = [i]
        for j, right in enumerate(target, 1):
            nxt.append(min(prev[j] + 1, nxt[-1] + 1, prev[j - 1] + (left != right)))
        prev = nxt
    return prev[-1]


def neighbors(phrase, vocab):
    words = phrase.split()
    for position, token in enumerate(words):
        if len(token) < 3:
            continue
        for alternative in vocab:
            if abs(len(alternative) - len(token)) > 2 or alternative == token:
                continue
            distance = edit_distance(token, alternative)
            if 0 < distance <= (1 if len(token) <= 5 else 2):
                copy = list(words)
                copy[position] = alternative
                yield " ".join(copy), distance


@dataclass(frozen=True)
class Incident:
    query: str
    current_total: int
    current_zero: int
    previous_total: int
    previous_zero: int
    confidence: float

    def urgency(self):
        before = self.previous_zero / self.previous_total if self.previous_total else 0
        increase = max(0, self.current_zero / self.current_total - before)
        return round(self.confidence * sqrt(self.current_total) + increase, 6)

    def label(self):
        if self.previous_total and self.previous_zero == 0:
            return "new_zero_result_cluster"
        if self.previous_total and self.current_total > self.previous_total * 2:
            return "surging_failed_query"
        return "persistent_failed_query" if self.previous_zero else "zero_result_query"

    def record(self):
        return {"query": self.query, "total": self.current_total, "zero": self.current_zero,
                "prior_total": self.previous_total, "prior_zero": self.previous_zero,
                "confidence": round(self.confidence, 5), "urgency": self.urgency(),
                "reason": self.label()}


def incidents(db, source, start, end, minimum, threshold):
    start, end = events.interval(start, end)
    minimum = events.integer(minimum, 1, 5000)
    if type(threshold) not in (float, int) or not 0 <= threshold <= 1:
        raise ValueError("Confidence threshold must be between zero and one")
    newer = events.counts(db, source, start, end)
    earlier_start = max(0, start - (end - start))
    older = events.counts(db, source, earlier_start, start) if start else {}
    rows = []
    for phrase, (total, zero) in newer.items():
        if total < minimum or not zero:
            continue
        rate = lower_confidence(zero, total)
        if rate < threshold:
            continue
        prev, prev_zero = older.get(phrase, (0, 0))
        rows.append(Incident(phrase, total, zero, prev, prev_zero, rate))
    return sorted(rows, key=lambda incident: (-incident.urgency(), incident.query))


def suggest(db, revision, phrase, limit=5):
    phrase = events.query(phrase)
    if revision is None:
        return []
    possible = {}
    vocab = inventory.vocabulary(db, revision)
    shortened = ((" ".join(word for i, word in enumerate(phrase.split()) if i != offset), 2)
                 for offset in range(len(phrase.split())))
    for target, distance in chain(neighbors(phrase, vocab), shortened):
        if not target or target in possible and possible[target]["edit_cost"] <= distance:
            continue
        hits = inventory.seek(db, revision, target, 5)
        if hits:
            possible[target] = {"target": target, "edit_cost": distance,
                                "top_documents": [hit["doc"] for hit in hits],
                                "quality": round(hits[0]["score"] / (1 + distance), 5)}
    return sorted(possible.values(), key=lambda x: (-x["quality"], x["target"]))[:limit]


def replay_delta(db, revision, original, proposed, limit=10):
    base = inventory.seek(db, revision, original, limit)
    after = inventory.seek(db, revision, proposed, limit)
    base_ids, new_ids = [row["doc"] for row in base], [row["doc"] for row in after]
    return {"before": base_ids, "after": new_ids,
            "added": [doc for doc in new_ids if doc not in base_ids],
            "lost": [doc for doc in base_ids if doc not in new_ids],
            "good": bool(new_ids) and set(base_ids) <= set(new_ids)}


def supporting_observations(db, source, start, end, queries):
    if not isinstance(queries, list) or len(queries) > 25:
        raise ValueError("Select up to 25 queries")
    current = events.counts(db, source, start, end)
    return {
        phrase: {"total": current.get(phrase, (0, 0))[0], "zero": current.get(phrase, (0, 0))[1]}
        for phrase in dict.fromkeys(events.query(raw) for raw in queries)
    }


def series(db, source, phrase, start, end, width):
    start, end = events.interval(start, end)
    width = events.integer(width, 1, 1440)
    if (end - start + width - 1) // width > 144:
        raise ValueError("Timeline is limited to 144 time buckets")
    phrase = events.query(phrase)
    buckets = []
    for lo in range(start, end, width):
        hi = min(end, lo + width)
        total, missing = events.counts(db, source, lo, hi).get(phrase, (0, 0))
        buckets.append({"start": lo, "end": hi, "requests": total, "zero_results": missing,
                        "failure_rate": round(missing / total, 4) if total else None})
    return {"query": phrase, "source": source, "buckets": buckets}
