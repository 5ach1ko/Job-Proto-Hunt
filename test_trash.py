"""JPH-23 database tests for soft delete, restore and transactional purge.

Uses a temporary synthetic SQLite database only.
"""
import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from library import Library, matches


class TrashLibraryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.path = self.dir / "trash.sqlite3"
        self.db = Library(self.path)
        self.addCleanup(self.close_db)
        self.counter = 0

    def close_db(self):
        if self.db._conn is not None:
            self.db.close()

    def add_job(self, title, stage=None):
        self.counter += 1
        jid = self.db.save(
            None,
            {"title": title, "company": "Example Co", "location": "Melbourne",
             "jd": "Synthetic role " + title},
            False,
            f"https://example.invalid/careers/role-{self.counter}-{self.counter * 111}",
        )
        if stage:
            self.db.stage(jid, stage)
        return jid

    def set_queue(self, ids):
        with self.db._conn:
            self.db._conn.execute(
                "CREATE TABLE IF NOT EXISTS jd_batch("
                "singleton INTEGER PRIMARY KEY CHECK(singleton=1), ids TEXT NOT NULL)")
            self.db._conn.execute(
                "INSERT OR REPLACE INTO jd_batch VALUES(1,?)", (json.dumps(ids),))

    def queue(self):
        row = self.db._conn.execute(
            "SELECT ids FROM jd_batch WHERE singleton=1").fetchone()
        return json.loads(row[0]) if row else []

    def count_rows(self, table, jid):
        return self.db._conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE job_id=?", (jid,)).fetchone()[0]

    def snapshot(self):
        tables = [row[0] for row in self.db._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {
            table: self.db._conn.execute(
                f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            for table in tables
        }

    def purge_delete_tables(self, job_ids):
        statements = []
        self.db._conn.set_trace_callback(statements.append)
        try:
            removed = self.db.purge(job_ids)
        finally:
            self.db._conn.set_trace_callback(None)
        self.assertEqual(removed, len(job_ids))
        for jid in job_ids:
            with self.assertRaises(KeyError):
                self.db.detail(jid)
            self.assertNotIn(jid, self.db.ids(include_deleted=True))
        tables = []
        for sql in dict.fromkeys(statements):
            parts = sql.split()
            if parts[:2] == ["DELETE", "FROM"]:
                tables.append(parts[2])
        return tables

    def test_ids_detail_archived_and_deleted_flags(self):
        active = self.add_job("Active Role")
        archived = self.add_job("Archived Role", "Archived")
        self.assertEqual(set(self.db.ids()), {active, archived})
        self.assertTrue(self.db.detail(archived)["deleted"] is False)
        self.assertFalse(matches(self.db.detail(archived)))
        self.assertTrue(matches(self.db.detail(archived), stage="Archived"))

        self.assertEqual(self.db.soft_delete([active]), 1)
        self.assertEqual(set(self.db.ids()), {archived})
        self.assertIn(active, self.db.ids(include_deleted=True))
        self.assertIn(active, self.db.deleted_ids())
        self.assertTrue(self.db.detail(active)["deleted"])
        self.assertFalse(matches(self.db.detail(active)))

    def test_soft_delete_restore_preserves_stage_and_related_data(self):
        keep = self.add_job("Keep Role")
        target = self.add_job("Target Role", "Interview")
        row = self.db.detail(target)
        row["jd"] = "Verified synthetic JD"
        self.db.save(target, row, True)
        with self.db._conn:
            self.db._conn.execute(
                "INSERT OR REPLACE INTO jd_pages(job_id,page,preview) VALUES (?,?,?)",
                (target, "https://example.invalid/jobs/42", "fetched preview"))
        self.set_queue([target, keep])

        self.assertEqual(self.db.soft_delete([target]), 1)
        self.assertNotIn(target, self.db.ids())
        self.assertIn(target, self.db.ids(include_deleted=True))
        self.assertTrue(self.db.detail(target)["deleted"])
        self.assertEqual(self.db.detail(target)["stage"], "Interview")
        self.assertEqual(self.count_rows("edits", target), 1)
        self.assertEqual(self.count_rows("sources", target), 1)
        self.assertEqual(self.count_rows("jd_pages", target), 1)
        self.assertEqual(self.queue(), [keep])
        with self.assertRaises(ValueError):
            self.db.stage(target, "Applied")
        with self.assertRaises(ValueError):
            self.db.save(target, self.db.detail(target), False)

        self.assertEqual(self.db.restore([target]), 1)
        restored = self.db.detail(target)
        self.assertFalse(restored["deleted"])
        self.assertEqual(restored["stage"], "Interview")
        self.assertEqual(restored["jd"], "Verified synthetic JD")
        self.assertEqual(restored["jd_label"], "Confirmed")
        self.assertEqual(restored["jd_preview"], "fetched preview")
        self.assertIn(target, self.db.ids())
        self.assertNotIn(target, self.db.deleted_ids())
        self.assertEqual(self.queue(), [keep])

    def test_purge_requires_deleted_is_atomic_and_cleans_children(self):
        active = self.add_job("Active Role", "Applied")
        doomed = self.add_job("Doomed Role", "Interview")
        sentinel = self.dir / "outside-file.txt"
        sentinel.write_text("must survive", encoding="utf-8")
        with self.db._conn:
            self.db._conn.execute(
                "INSERT OR REPLACE INTO jd_pages(job_id,page,preview) VALUES (?,?,?)",
                (doomed, "https://example.invalid/jobs/77", "preview"))
        self.set_queue([doomed, active])
        self.db.soft_delete([doomed])

        with self.assertRaises(ValueError):
            self.db.purge([doomed, active])
        self.assertIn(doomed, self.db.deleted_ids())
        self.assertIn(active, self.db.ids())
        self.assertEqual(self.queue(), [active])

        self.assertEqual(self.db.permanent_delete([doomed]), 1)
        with self.assertRaises(KeyError):
            self.db.detail(doomed)
        self.assertNotIn(doomed, self.db.ids(include_deleted=True))
        for table in ("edits", "sources", "jd_pages", "deleted_jobs"):
            self.assertEqual(self.count_rows(table, doomed), 0)
        self.assertEqual(self.db._conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE job_id=?", (doomed,)).fetchone()[0], 0)
        self.assertEqual(self.queue(), [active])
        self.assertTrue(sentinel.exists())

        with self.assertRaises(sqlite3.DatabaseError):
            with self.db._conn:
                self.db._conn.execute("DELETE FROM jobs WHERE job_id=?", (active,))
        self.assertIn(active, self.db.ids())

    def test_restore_rejects_active_and_soft_delete_is_idempotent(self):
        jid = self.add_job("Only Role")
        with self.assertRaises(ValueError):
            self.db.restore([jid])
        self.assertEqual(self.db.soft_delete([jid]), 1)
        self.assertEqual(self.db.soft_delete([jid]), 0)
        self.assertEqual(self.db.restore([jid]), 1)
        self.assertFalse(self.db.detail(jid)["deleted"])

    def test_purge_trigger_failure_rolls_back_all_tables_and_queue(self):
        doomed = [self.add_job("Rollback One", "Interview"), self.add_job("Rollback Two", "Applied")]
        keep = self.add_job("Queue Survivor")
        with self.db._conn:
            for index, jid in enumerate(doomed):
                self.db._conn.execute(
                    "INSERT OR REPLACE INTO jd_pages(job_id,page,preview) VALUES (?,?,?)",
                    (jid, f"https://example.invalid/jobs/{index + 1}", f"preview-{index}"))
        self.db.soft_delete(doomed)
        self.set_queue([doomed[0], keep, doomed[1]])
        with self.db._conn:
            self.db._conn.execute(
                "CREATE TRIGGER fail_mid_purge AFTER DELETE ON sources "
                "BEGIN SELECT RAISE(ABORT, 'injected purge failure'); END")

        before = self.snapshot()
        with self.assertRaisesRegex(sqlite3.IntegrityError, "injected purge failure"):
            self.db.purge(doomed)
        self.assertEqual(before, self.snapshot())

    def test_purge_batch_delete_sql_count_is_independent_of_job_count(self):
        small = [self.add_job(f"Batch Small {index}") for index in range(2)]
        large = [self.add_job(f"Batch Large {index}") for index in range(5)]
        self.db.soft_delete(small + large)
        expected = ["jd_pages", "edits", "sources", "jobs", "deleted_jobs"]
        self.assertEqual(self.purge_delete_tables(small), expected)
        self.assertEqual(self.purge_delete_tables(large), expected)


if __name__ == "__main__":
    unittest.main()
