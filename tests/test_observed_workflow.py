from service.domain import workflow
from tests.observatory_sample import ObservatoryCase, document, event


class OperatorTests(ObservatoryCase):
    window = {"source": "kiosk", "start": 100, "end": 120}

    def setUp(self):
        super().setUp()
        self.corpus(document())
        self.traffic(*(event(f"err{i}", minute=105 + i) for i in range(5)))

    def test_incident_pool_reports_results_and_lexical_suggestions(self):
        review = workflow.review_pool(self.db, self.window)
        self.assertEqual(review["queries"], ["zippper"])
        incident = review["incidents"][0]
        self.assertEqual(incident["zero"], 5)
        self.assertEqual(incident["suggestions"][0]["top_documents"], ["zip"])

    def test_operator_dismissal_excludes_review_from_unresolved_list(self):
        self.assertEqual(len(workflow.unresolved(self.db, self.window)["open_items"]), 1)
        item = {"source": "kiosk", "query": "ZIPPPER", "at": 121,
                "status": "dismissed", "note": "duplicate report"}
        workflow.review_incident(self.db, item)
        self.assertEqual(workflow.unresolved(self.db, self.window)["open_items"], [])
        history = workflow.review_history(self.db, item)
        self.assertEqual(history["history"][0]["corpus"], 1)

    def test_compare_observations_uses_same_revision_for_both_queries(self):
        request = dict(self.window, original="zippper", candidate="zipper")
        compared = workflow.compare_queries(self.db, request)
        self.assertEqual(compared["observed"]["zippper"], {"total": 5, "zero": 5})
        self.assertEqual(compared["observed"]["zipper"], {"total": 0, "zero": 0})
        self.assertEqual(compared["replay"]["after"], ["zip"])
        self.assertEqual(compared["corpus"], 1)

    def test_stale_proposal_card_preserves_original_evidence_version(self):
        choice = {"source": "kiosk", "proposal": "P", "original": "zippper", "proposed": "zipper"}
        workflow.submit_rewrite(self.db, choice)
        self.corpus(document("chair", "Chair wobble"), name="snapshot-2", previous=1)
        card = workflow.proposal_card(self.db, {"proposal": "P"})
        self.assertTrue(card["stale"])
        self.assertEqual(card["proposal"]["corpus"], 1)
        self.assertFalse(card["current_replay"]["good"])

    def test_evidence_window_provides_coverage_for_missing_phrase(self):
        data = dict(self.window, queries=["zippper", "nonexistent"])
        observed = workflow.evidence_window(self.db, data)
        self.assertEqual(observed["coverage"]["sampled"], 5)
        self.assertEqual(observed["terms"]["nonexistent"], {"total": 0, "zero": 0})

    def test_review_history_latest_first_and_validation(self):
        item = {"source": "kiosk", "query": "zippper", "at": 121,
                "status": "investigate", "note": "collect more evidence"}
        workflow.review_incident(self.db, item)
        workflow.review_incident(self.db, dict(item, at=122, status="resolving"))
        with self.assertRaises(ValueError):
            workflow.review_incident(self.db, dict(item, at=123, status="finished"))
        statuses = workflow.review_history(self.db, dict(item, limit=1))["history"]
        self.assertEqual([row["status"] for row in statuses], ["resolving"])

    def test_service_restarts_with_index_and_rewrite_binding(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from service.application import Application

        with TemporaryDirectory() as directory:
            path = Path(directory) / "warehouse.sqlite"
            app = Application(path, workflow.configure, workflow.ACTIONS, ())
            app.dispatch("create-corpus", {"name": "initial"})
            app.dispatch("load-corpus", {"revision": 1, "documents": [document()]})
            app.dispatch("publish-corpus", {"revision": 1})
            app.dispatch("add-events", {"events": [event("id")]})
            app.dispatch("submit-rewrite", {"source": "kiosk", "proposal": "P",
                                            "original": "zippper", "proposed": "zipper"})
            app.dispatch("promote-rewrite", {"proposal": "P", "reviewer": "desk", "expected_version": 0})
            recovered = Application(path, workflow.configure, workflow.ACTIONS, ())
            query, _ = recovered.dispatch("run-query", {"source": "kiosk", "query": "zippper"})
            self.assertEqual(query["policy_version"], 1)
            self.assertEqual(query["corpus"], 1)
            self.assertEqual([item["doc"] for item in query["results"]], ["zip"])

    def test_promotion_after_new_index_fails_before_writing_policy(self):
        case = {"source": "kiosk", "proposal": "P", "original": "zippper", "proposed": "zipper"}
        workflow.submit_rewrite(self.db, case)
        self.corpus(document(), name="second", previous=1)
        with self.assertRaisesRegex(ValueError, "current corpus"):
            workflow.promote_rewrite(self.db, {"proposal": "P", "reviewer": "desk", "expected_version": 0})
        live = workflow.policy_report(self.db, {"source": "kiosk"})
        self.assertEqual(live["version"], 0)
        self.assertEqual(live["releases"], [])
        current = workflow.replay_proposal(self.db, {"proposal": "P", "expected_corpus": 2})
        self.assertEqual(current["stage"], "ready")
        self.assertTrue(current["replay"]["good"])
