from service.domain import signals
from tests.observatory_sample import ObservatoryCase, document, event


class SignalTests(ObservatoryCase):
    def test_wilson_bound_respects_small_sample_uncertainty(self):
        self.assertEqual(signals.lower_confidence(0, 0), 0)
        self.assertLess(signals.lower_confidence(1, 1), signals.lower_confidence(10, 10))
        self.assertLess(signals.lower_confidence(5, 10), signals.lower_confidence(10, 10))

    def test_increased_zero_result_trend_uses_previous_sized_window(self):
        self.traffic(event("previous", minute=98, count=1),
                     *(event(f"recent{n}", minute=100 + n) for n in range(5)))
        incident, = signals.incidents(self.db, "kiosk", 100, 110, 3, 0.3)
        self.assertEqual(incident.label(), "new_zero_result_cluster")
        self.assertEqual((incident.previous_total, incident.current_total), (1, 5))

    def test_edit_neighbor_returns_relevant_documents_only(self):
        self.corpus(document(), document("c", "Furniture hinge"))
        suggested = signals.suggest(self.db, 1, "zippper")
        self.assertEqual(suggested[0]["target"], "zipper")
        self.assertEqual(suggested[0]["edit_cost"], 1)
        self.assertEqual(suggested[0]["top_documents"], ["zip"])

    def test_noisy_query_suggestion_can_remove_irrelevant_token(self):
        self.corpus(document())
        suggestions = signals.suggest(self.db, 1, "zipper yzz")
        self.assertIn("zipper", [row["target"] for row in suggestions])
        self.assertEqual(signals.edit_distance("zip", "zap"), 1)

    def test_replay_fails_if_new_query_drops_existing_hit(self):
        self.corpus(document(), document("c", "Chair wobble"))
        changed = signals.replay_delta(self.db, 1, "zipper", "chair")
        self.assertEqual(changed["added"], ["c"])
        self.assertEqual(changed["lost"], ["zip"])
        self.assertFalse(changed["good"])

    def test_timeline_counts_end_exclusively_and_flags_empty_buckets(self):
        self.traffic(event("left", minute=100), event("middle", minute=106, count=5),
                     event("right", minute=120))
        timeline = signals.series(self.db, "kiosk", "zippper", 100, 120, 5)["buckets"]
        self.assertEqual([x["requests"] for x in timeline], [1, 1, 0, 0])
        self.assertEqual([x["failure_rate"] for x in timeline], [1.0, 0.0, None, None])

    def test_low_count_failures_and_unsampled_noise_stay_out_of_queue(self):
        self.traffic(event("sample-one", phrase="odd one"),
                     event("not-sampled", phrase="odd one", sampled=False),
                     *(event(f"crowd-{index}", phrase="zipppper") for index in range(6)))
        incidents = signals.incidents(self.db, "kiosk", 100, 120, 2, 0.3)
        self.assertEqual([record.query for record in incidents], ["zipppper"])
        self.assertEqual(incidents[0].current_total, 6)
