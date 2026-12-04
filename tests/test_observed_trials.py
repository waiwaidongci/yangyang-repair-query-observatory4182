from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from service.application import Application
from service.domain import events, trials, workflow
from tests.observatory_sample import ObservatoryCase, document, event

TRIAL = {"trial": "t1", "source": "kiosk", "proposal": "P", "percent": 10}
ROUTE = {"source": "kiosk", "query": "zippper"}


def routed(trial, group, phrase, effective, fallback=False, minute=110, count=0):
    return event(f"{group}-{minute}-{effective}", minute=minute, phrase=phrase,
                 query=phrase, trial=trial, group=group, corpus=1,
                 effective=effective, fallback=fallback, result_count=count)


class TrialTests(ObservatoryCase):
    def setUp(self):
        super().setUp()
        self.corpus(document())
        workflow.submit_rewrite(self.db, {"source": "kiosk", "proposal": "P",
                                          "original": "zippper", "proposed": "zipper"})

    def searches(self, trial="t1", percent=10):
        """Find a search key that lands in each group for the given share."""
        found = {}
        for index in range(2000):
            key = f"s{index}"
            placed = trials.placement(trial, percent, key)
            if placed["enrolled"]:
                found.setdefault(placed["group"], key)
            if len(found) == 2:
                break
        return found

    def test_trial_requires_current_ready_proposal(self):
        started = workflow.start_trial(self.db, TRIAL)
        self.assertEqual((started["query"], started["state"]), ("zippper", "running"))
        with self.assertRaisesRegex(ValueError, "already"):
            workflow.start_trial(self.db, dict(TRIAL, trial="t2"))
        self.corpus(document(), name="second", previous=1)
        with self.assertRaisesRegex(ValueError, "current corpus"):
            workflow.start_trial(self.db, dict(TRIAL, trial="t3"))

    def test_retried_search_keeps_group_and_route_is_stable(self):
        workflow.start_trial(self.db, TRIAL)
        keys = self.searches()
        original = workflow.trial_route(self.db, dict(ROUTE, search=keys["original"]))
        rewrite = workflow.trial_route(self.db, dict(ROUTE, search=keys["rewrite"]))
        repeated = workflow.trial_route(self.db, dict(ROUTE, search=keys["rewrite"]))
        self.assertEqual(original["group"], "original")
        self.assertEqual(original["effective"], "zippper")
        self.assertEqual(rewrite["group"], "rewrite")
        self.assertEqual(rewrite["effective"], "zipper")
        self.assertEqual(repeated, rewrite)
        self.assertEqual([row["doc"] for row in rewrite["results"]], ["zip"])

    def test_unlisted_search_stays_unenrolled(self):
        workflow.start_trial(self.db, TRIAL)
        keys = self.searches()
        unlisted = next(f"s{start}" for start in range(2000)
                        if not trials.placement("t1", 10, f"s{start}")["enrolled"])
        result = workflow.trial_route(self.db, dict(ROUTE, search=unlisted))
        self.assertEqual(result["reason"], "not_enrolled")
        self.assertEqual(result["effective"], "zippper")
        self.assertNotEqual(keys, unlisted)

    def test_index_change_makes_rewrite_fall_back_to_original(self):
        workflow.start_trial(self.db, TRIAL)
        keys = self.searches()
        self.corpus(document("chair", "Chair wobble"), name="trimmed", previous=1)
        rewrite = workflow.trial_route(self.db, dict(ROUTE, search=keys["rewrite"]))
        self.assertEqual(rewrite["reason"], "trial_fallback")
        self.assertTrue(rewrite["fallback"])
        self.assertEqual(rewrite["effective"], "zippper")
        self.assertEqual(rewrite["corpus"], 2)
        self.assertEqual(rewrite["results"], [])

    def test_late_records_book_by_index_and_served_words(self):
        workflow.start_trial(self.db, TRIAL)
        # A record from index 1 arriving after index 2 is still booked to index 1.
        self.traffic(routed("t1", "original", "zippper", "zippper"),
                     routed("t1", "rewrite", "zippper", "zipper"))
        report = workflow.trial_report(self.db, {"trial": "t1", "start": 100, "end": 120, "minimum": 1})
        self.assertEqual([row["corpus"] for row in report["indices"]], [1])
        self.assertEqual(report["groups"]["original"]["words"], {"zippper": 1})
        self.assertEqual(report["groups"]["rewrite"]["words"], {"zipper": 1})

    def test_retry_is_not_counted_twice(self):
        workflow.start_trial(self.db, TRIAL)
        sample = routed("t1", "rewrite", "zippper", "zipper")
        out = self.traffic(sample, dict(sample))
        self.assertEqual((out["written"], out["duplicates"]), (1, 1))
        report = workflow.trial_report(self.db, {"trial": "t1", "start": 100, "end": 120})
        self.assertEqual(report["groups"]["rewrite"]["total"], 1)

    def test_attribution_is_validated_at_ingest(self):
        out = events.ingest(self.db, [routed("missing", "rewrite", "zippper", "zipper")])
        self.assertEqual(out["rejected"], [{"row": 0, "reason": "trial_attribution_conflict"}])
        workflow.start_trial(self.db, TRIAL)
        # The query does not belong to this trial even though the trial id resolves.
        out = events.ingest(self.db, [routed("t1", "rewrite", "zipper", "zippper")])
        self.assertEqual([row["reason"] for row in out["rejected"]],
                         ["trial_attribution_conflict"])
        self.assertEqual(events.coverage(self.db, "kiosk", 0, 200)["received"], 0)
        # The rewrite group must have been served the proposal, not some other word.
        out = events.ingest(self.db, [routed("t1", "rewrite", "zippper", "zippper")])
        self.assertEqual([row["reason"] for row in out["rejected"]],
                         ["The rewrite group must serve the rewritten query"])
        self.assertEqual(events.coverage(self.db, "kiosk", 0, 200)["received"], 0)

    def test_fallback_rows_stay_out_of_rewrite_denominator(self):
        workflow.start_trial(self.db, TRIAL)
        records = [routed("t1", "original", "zippper", "zippper", minute=110),
                   routed("t1", "rewrite", "zippper", "zipper", minute=111),
                   routed("t1", "rewrite", "zippper", "zippper", fallback=True, minute=112),
                   routed("t1", "rewrite", "zippper", "zipper", minute=113, count=1)]
        self.traffic(*records)
        report = workflow.trial_report(self.db, {"trial": "t1", "start": 100, "end": 120, "minimum": 2})
        rewrite = report["groups"]["rewrite"]
        self.assertEqual(rewrite["total"], 2)
        self.assertEqual(rewrite["fallback"], 1)
        self.assertEqual(rewrite["fallback_zero"], 1)
        self.assertEqual(rewrite["zero"], 1)
        self.assertEqual(rewrite["zero_rate"], 0.5)
        self.assertEqual(rewrite["words"], {"zipper": 2, "zippper": 1})

    def test_expansion_needs_current_index_samples_and_lower_rate(self):
        workflow.start_trial(self.db, TRIAL)
        with self.assertRaisesRegex(ValueError, "evidence"):
            workflow.expand_trial(self.db, {"trial": "t1", "percent": 25,
                                            "start": 100, "end": 120, "minimum": 1})
        self.traffic(routed("t1", "original", "zippper", "zippper", minute=110),
                     routed("t1", "original", "zippper", "zippper", minute=111),
                     routed("t1", "rewrite", "zippper", "zipper", minute=112),
                     routed("t1", "rewrite", "zippper", "zipper", minute=113, count=1))
        report = workflow.trial_report(self.db, {"trial": "t1", "start": 100, "end": 120, "minimum": 1})
        self.assertTrue(report["expandable"])
        expanded = workflow.expand_trial(self.db, {"trial": "t1", "percent": 25,
                                                  "start": 100, "end": 120, "minimum": 1})
        self.assertEqual((expanded["percent"], expanded["state"]), (25, "running"))
        with self.assertRaisesRegex(ValueError, "increase"):
            workflow.expand_trial(self.db, {"trial": "t1", "percent": 20,
                                            "start": 100, "end": 120, "minimum": 1})
        workflow.stop_trial(self.db, {"trial": "t1"})
        with self.assertRaisesRegex(ValueError, "not active"):
            workflow.expand_trial(self.db, {"trial": "t1", "percent": 50,
                                            "start": 100, "end": 120, "minimum": 1})

    def test_older_index_samples_do_not_qualify_expansion(self):
        workflow.start_trial(self.db, TRIAL)
        self.traffic(routed("t1", "original", "zippper", "zippper", minute=110),
                     routed("t1", "rewrite", "zippper", "zipper", minute=111),
                     routed("t1", "rewrite", "zippper", "zipper", minute=112))
        self.corpus(document(), name="second", previous=1)
        report = workflow.trial_report(self.db, {"trial": "t1", "start": 100, "end": 120, "minimum": 1})
        self.assertIn("no_current_index_samples", report["blockers"])
        self.assertFalse(report["expandable"])
        self.assertEqual(report["indices"][0]["corpus"], 1)
        self.assertTrue(report["indices"][0]["replay"]["good"])

    def test_stopping_lands_everyone_on_the_original_query(self):
        workflow.start_trial(self.db, TRIAL)
        keys = self.searches()
        workflow.stop_trial(self.db, {"trial": "t1"})
        result = workflow.trial_route(self.db, dict(ROUTE, search=keys["rewrite"]))
        self.assertEqual(result["reason"], "trial_stopped")
        self.assertEqual(result["effective"], "zippper")

    def test_unknown_search_query_stays_on_its_own_words(self):
        result = workflow.trial_route(self.db, {"source": "kiosk", "query": "wheel caster"})
        self.assertEqual(result["reason"], "no_trial")
        self.assertEqual(result["effective"], "wheel caster")

    def test_old_databases_gain_attribution_columns(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.sqlite"
            legacy = sqlite3.connect(path)
            legacy.execute(
                """CREATE TABLE observation(event_id TEXT PRIMARY KEY, minute INTEGER NOT NULL,
                   query TEXT NOT NULL, source TEXT NOT NULL, count INTEGER NOT NULL,
                   sampled INTEGER NOT NULL, fingerprint TEXT NOT NULL)"""
            )
            legacy.execute("INSERT INTO observation VALUES('old',100,'zippper','kiosk',0,1,'fp')")
            legacy.commit()
            legacy.close()
            app = Application(path, workflow.configure, workflow.ACTIONS, ())
            result, _ = app.dispatch("source-activity", {"start": 100, "end": 120})
            self.assertEqual(result["sources"][0]["received"], 1)
