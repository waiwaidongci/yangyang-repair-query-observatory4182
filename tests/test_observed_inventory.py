from service.domain import inventory
from tests.observatory_sample import ObservatoryCase, document


class InventoryTests(ObservatoryCase):
    def test_drafts_have_isolated_postings(self):
        self.corpus(document())
        draft = inventory.create(self.db, "draft")["revision"]
        inventory.load(self.db, draft, [document("c", "Wheel caster")])
        self.assertEqual(inventory.active(self.db), 1)
        self.assertEqual(inventory.seek(self.db, draft, "caster")[0]["doc"], "c")
        self.assertEqual(inventory.seek(self.db, 1, "caster"), [])

    def test_revised_draft_doc_replaces_postings(self):
        draft = inventory.create(self.db, "draft")["revision"]
        inventory.load(self.db, draft, [document("p", "Old zipper")])
        inventory.load(self.db, draft, [document("p", "New button")])
        self.assertNotIn("zipper", inventory.vocabulary(self.db, draft))
        self.assertEqual(inventory.seek(self.db, draft, "button")[0]["doc"], "p")

    def test_empty_release_and_stale_active_expectation_fail(self):
        self.corpus(document())
        draft = inventory.create(self.db, "empty")["revision"]
        with self.assertRaisesRegex(ValueError, "Empty"):
            inventory.publish(self.db, draft, 1)
        inventory.load(self.db, draft, [document("b", "Stitch pattern")])
        with self.assertRaisesRegex(ValueError, "changed"):
            inventory.publish(self.db, draft, None)
        self.assertEqual(inventory.active(self.db), 1)

    def test_rare_term_relevance_and_matching_explanations(self):
        self.corpus(document("a", "Cloth Backing"), document("b", "Backing Knot"),
                    document("c", "Button Backing"), document("d", "Buttonhole"))
        matches = inventory.seek(self.db, 1, "knot backing")
        self.assertEqual(matches[0]["doc"], "b")
        self.assertEqual(matches[0]["matches"], ["backing", "knot"])
        self.assertEqual(matches[1]["matches"], ["backing"])

    def test_bad_rows_are_reported_without_overwriting_first_valid_doc(self):
        draft = inventory.create(self.db, "draft")["revision"]
        loaded = inventory.load(self.db, draft, [document(), document(title="Wrong"),
                                                document("bad", "???"), document("r", "Rug")])
        self.assertEqual(loaded["accepted"], 2)
        self.assertEqual([x["row"] for x in loaded["rejected"]], [1, 2])
        self.assertEqual(inventory.seek(self.db, draft, "wrong"), [])

    def test_corpus_report_keeps_archived_statistics(self):
        self.corpus(document(), document("c", "Chair wobble", category="wood"))
        self.corpus(document("b", "Button"), name="new", previous=1)
        report = inventory.corpus_report(self.db, 1)
        self.assertEqual(report["status"], "archived")
        self.assertEqual(report["vocabulary_size"], 4)
        self.assertEqual(report["categories"], [{"category": "textile", "documents": 1},
                                               {"category": "wood", "documents": 1}])
