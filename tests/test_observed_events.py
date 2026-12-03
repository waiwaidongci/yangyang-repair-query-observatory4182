from service.domain import events
from tests.observatory_sample import ObservatoryCase, event


class EventTests(ObservatoryCase):
    def test_retries_after_normalization_do_not_double_count(self):
        out = events.ingest(self.db, [event("aa", phrase="ＺＩＰＰＰＥＲ!"), event("aa")])
        self.assertEqual((out["written"], out["duplicates"]), (1, 1))
        self.assertEqual(events.counts(self.db, "kiosk", 109, 111), {"zippper": (1, 1)})

    def test_identity_changes_are_conflicts(self):
        out = events.ingest(self.db, [event("same"), event("same", minute=111)])
        self.assertEqual(out["rejected"], [{"row": 1, "reason": "event_id_conflict"}])
        self.assertEqual(events.coverage(self.db, "kiosk", 0, 200)["received"], 1)

    def test_personal_data_is_not_persisted(self):
        records = [event("private1", phrase="case@example.test"),
                   event("private2", phrase="order 1234567"),
                   event("private3", phrase="call +1 202 555 0199")]
        out = events.ingest(self.db, records)
        self.assertEqual(out["written"], 0)
        self.assertEqual(len(out["rejected"]), 3)
        self.assertEqual(self.db.execute("SELECT count(*) FROM observation").fetchone()[0], 0)

    def test_source_and_sampling_filter_are_independent(self):
        self.traffic(event("a"), event("b", sampled=False), event("c", source="staff"))
        self.assertEqual(events.counts(self.db, "kiosk", 100, 120), {"zippper": (1, 1)})
        self.assertEqual(events.coverage(self.db, "kiosk", 100, 120)["received"], 2)
        self.assertEqual(events.counts(self.db, "staff", 100, 120), {"zippper": (1, 1)})

    def test_interval_lower_bound_included_upper_excluded(self):
        self.traffic(event("a", minute=109), event("b", minute=110), event("c", minute=111))
        self.assertEqual(events.counts(self.db, "kiosk", 110, 111), {"zippper": (1, 1)})

    def test_checkpoint_can_advance_and_does_not_discard_late_samples(self):
        self.traffic(event("a", minute=110), event("b", minute=130))
        self.assertEqual(events.checkpoint(self.db, "kiosk", 120)["pending"], 1)
        with self.assertRaises(ValueError):
            events.checkpoint(self.db, "kiosk", 119)
        self.traffic(event("late", minute=110))
        activity = events.source_activity(self.db, 100, 140)["sources"][0]
        self.assertEqual(activity, {"source": "kiosk", "received": 3, "sampled": 3,
                                    "misses": 3, "checkpoint": 120})

    def test_invalid_individual_rows_leave_other_records(self):
        payload = [event("bad", minute=True), None, event("good", count=2),
                   event("bad-count", count=50001)]
        out = events.ingest(self.db, payload)
        self.assertEqual(out["written"], 1)
        self.assertEqual([row["row"] for row in out["rejected"]], [0, 1, 3])
