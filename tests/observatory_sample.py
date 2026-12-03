"""Real schema and minimal event records for the observability tests."""
import sqlite3
import unittest

from service.domain import workflow


def event(identifier, minute=110, phrase="zippper", count=0, **kwargs):
    values = {"event": identifier, "source": "kiosk", "minute": minute,
              "query": phrase, "result_count": count}
    return dict(values, **kwargs)


def document(key="zip", title="Zipper slider", **kwargs):
    return dict({"doc": key, "title": title, "category": "textile"}, **kwargs)


class ObservatoryCase(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        self.db = db
        self.addCleanup(db.close)
        workflow.configure(db)

    def run_action(self, action, **data):
        return workflow.ACTIONS[action](self.db, data)

    def corpus(self, *docs, name="week-1", previous=None):
        revision = self.run_action("create-corpus", name=name)["revision"]
        self.run_action("load-corpus", revision=revision, documents=list(docs))
        return self.run_action("publish-corpus", revision=revision, expected_active=previous)

    def traffic(self, *samples):
        return self.run_action("add-events", events=list(samples))
