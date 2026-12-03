from service.domain import rules
from tests.observatory_sample import ObservatoryCase, document


class RuleTests(ObservatoryCase):
    data = {"source": "kiosk", "proposal": "fix", "original": "zippper", "proposed": "zipper"}

    def setUp(self):
        super().setUp()
        self.corpus(document(), document("chair", "Chair wobble"))

    def test_online_policy_uses_published_replay(self):
        self.assertEqual(rules.submit(self.db, self.data)["stage"], "ready")
        self.assertEqual(rules.runtime(self.db, "kiosk", "zippper")["results"], [])
        rules.promote(self.db, "fix", "operator", 0)
        result = rules.runtime(self.db, "kiosk", "zippper")
        self.assertEqual(result["effective"], "zipper")
        self.assertEqual(result["proposal"], "fix")
        self.assertEqual(result["policy_version"], 1)

    def test_ready_proposal_requires_current_corpus(self):
        rules.submit(self.db, self.data)
        self.corpus(document(), name="second", previous=1)
        with self.assertRaisesRegex(ValueError, "current corpus"):
            rules.promote(self.db, "fix", "operator", 0)
        rerun = rules.rerun_proposal(self.db, "fix", 2)
        self.assertEqual(rerun["corpus"], 2)
        self.assertEqual(rules.promote(self.db, "fix", "operator", 0)["corpus"], 2)

    def test_proposed_change_without_results_never_publishes(self):
        change = dict(self.data, proposed="not-found")
        self.assertEqual(rules.submit(self.db, change)["stage"], "rejected")
        with self.assertRaises(ValueError):
            rules.promote(self.db, "fix", "operator", 0)
        self.assertEqual(rules.version(self.db, "kiosk"), 0)

    def test_rollback_adds_release_and_preserves_history(self):
        rules.submit(self.db, self.data)
        rules.promote(self.db, "fix", "operator", 0)
        reverted = rules.revert(self.db, "kiosk", 1, 0)
        self.assertEqual(reverted["version"], 2)
        self.assertEqual(rules.dictionary(self.db, "kiosk", 1), {"zippper": "zipper"})
        self.assertEqual(rules.dictionary(self.db, "kiosk", 2), {})

    def test_corpus_regression_does_not_apply_stale_rewrite(self):
        rules.submit(self.db, self.data)
        rules.promote(self.db, "fix", "operator", 0)
        self.corpus(document("chair", "Chair wobble"), name="trimmed", previous=1)
        result = rules.runtime(self.db, "kiosk", "zippper")
        self.assertEqual(result["reason"], "corpus_regression")
        self.assertEqual(result["effective"], "zippper")
        self.assertEqual(result["policy_version"], 1)

    def test_binding_policy_is_scoped_to_source(self):
        rules.submit(self.db, self.data)
        rules.promote(self.db, "fix", "operator", 0)
        outside = rules.runtime(self.db, "staff", "zippper")
        self.assertEqual(outside["reason"], "no_rewrite")
        self.assertEqual(outside["policy_version"], 0)

    def test_chain_rejected_without_partial_policy_release(self):
        rules.submit(self.db, self.data)
        rules.promote(self.db, "fix", "operator", 0)
        # "zipper slider" preserves the old hit, but would turn an existing target into a source.
        next_proposal = {"source": "kiosk", "proposal": "fix2",
                         "original": "zipper", "proposed": "zipper slider"}
        self.assertEqual(rules.submit(self.db, next_proposal)["stage"], "ready")
        with self.assertRaisesRegex(ValueError, "rewrite sources"):
            rules.promote(self.db, "fix2", "operator", 1)
        self.assertEqual(rules.version(self.db, "kiosk"), 1)
        self.assertEqual(rules.dictionary(self.db, "kiosk", 1), {"zippper": "zipper"})

    def test_rollback_can_restore_nonzero_prior_policy(self):
        rules.submit(self.db, self.data)
        rules.promote(self.db, "fix", "operator", 0)
        rules.submit(self.db, {"source": "kiosk", "proposal": "ch", "original": "chiar", "proposed": "chair"})
        rules.promote(self.db, "ch", "operator", 1)
        self.assertEqual(len(rules.dictionary(self.db, "kiosk", 2)), 2)
        restored = rules.revert(self.db, "kiosk", 2, 1)
        self.assertEqual((restored["version"], restored["restored"]), (3, 1))
        self.assertEqual(rules.dictionary(self.db, "kiosk", 3), {"zippper": "zipper"})
