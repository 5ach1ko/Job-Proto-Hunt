"""Fictional records only. All database writes use a temporary directory."""
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from auto_jd import Bridge
from jd_inbox import refresh_targets, stage
from library import Library
from linkedin_import import permalink


BODY = ("Build reports for the fictional research team and maintain datasets. "
        "Work with analysts to review data quality and document changes each week.")
NEW_BODY = ("Maintain fictional laboratory records and prepare weekly summaries "
            "for the research team, checking every source table and noting revisions.")


def job(jid, sid, decision="Keep", **changes):
    return dict({"job_id": jid, "stage": "Not applied", "jd_label": "Missing",
                 "analysis": {"decision": decision},
                 "sources": [{"source": "linkedin", "source_id": sid}]}, **changes)


class RefreshTargetTests(unittest.TestCase):
    def test_all_undelivered_linkedin_jobs_in_order_without_mutation(self):
        jobs = [
            job("skip", "1", "Skip"),
            job("confirmed", "2", jd_label="Confirmed", jd="Confirmed"),
            job("draft", "3", jd="Draft", draft=True),
            job("preview", "4", jd="Old", jd_preview=BODY, jd_label="Pending"),
            job("missing", "5"),
            job("skip", "6", "Check"),
            job("delivered", "7", stage="Applied"),
            job("archived", "8", stage="Archived"),
            job("deleted", "9", deleted=True),
            job("no-source", "10", sources=[]),
            job("seek", "11", sources=[{"source": "seek", "source_id": "11"}]),
            job("", "12"),
        ]
        before = deepcopy(jobs)
        self.assertEqual(
            refresh_targets(jobs),
            [("skip", "1"), ("confirmed", "2"), ("draft", "3"),
             ("preview", "4"), ("missing", "5")])
        self.assertEqual(jobs, before)

    def test_first_valid_linkedin_source_wins(self):
        sources = [{"source": "seek", "source_id": "100"}]
        sources.extend({"source": "linkedin", "source_id": sid}
                       for sid in (None, 123, "", "1a", "１２", "٣", " 42", "42\n"))
        row = job("a", None, sources=sources)
        self.assertEqual(refresh_targets([row]), [])
        sources.extend(job("a", sid)["sources"][0] for sid in ("001", "002"))
        self.assertEqual(refresh_targets([row]), [("a", "001")])


class RefreshBridgeTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "fiction.sqlite3"
        self.db = Library(self.path)
        self.addCleanup(self.db.close)
        self.count = 0

    def make_job(self, sid=None, **fields):
        self.count += 1
        if sid is None:
            sid = f"00{self.count:04d}"
        data = dict(source="linkedin", source_id=sid, title="Data Analyst",
                    company="Example Lab", location="Melbourne VIC")
        data.update(fields)
        return self.db.upsert(data), sid

    def server(self, items, refresh=True):
        server = Bridge(self.path, items, refresh=refresh)
        self.addCleanup(server.stop)
        self.addCleanup(server.server_close)
        return server

    def start(self, server):
        first = server.dispatch({"start": True, "version": "1.3.20"})
        self.assertIn("ticket", first)
        return first

    def test_confirmed_refetch_overwrites_jd_and_clears_old_preview(self):
        jid, sid = self.make_job()
        self.db.save(jid, dict(self.db.detail(jid), title="Edited title",
                               location="Sydney NSW", jd="Old confirmed JD"), True)
        with self.db._conn:
            self.db._conn.execute(
                "INSERT OR REPLACE INTO jd_pages(job_id,page,preview) VALUES (?,?,?)",
                (jid, permalink(sid), "Old LinkedIn preview"))
        self.assertEqual(self.db.detail(jid)["jd_label"], "Confirmed")
        server = self.server([(jid, sid)])
        first = self.start(server)
        end = server.dispatch(
            {"ticket": first["ticket"], "id": sid, "body": "  " + NEW_BODY + "  "})
        self.assertEqual((end["saved"], end["archived"], end["failed"], end["remaining"]),
                         (1, 0, 0, 0))
        self.assertIn("Refreshed 1 / 1", server.summary())
        self.assertEqual(server.progress()["saved"], 1)
        with Library(self.path) as other:
            current = other.detail(jid)
            self.assertEqual(current["jd"], " ".join(NEW_BODY.split()))
            self.assertEqual(current["jd_label"], "Confirmed")
            self.assertEqual(current["title"], "Edited title")
            self.assertEqual(current["location"], "Sydney NSW")
            self.assertEqual(current["jd_page"], permalink(sid))
            self.assertIn("LinkedIn Auto-fetch", current["jd_origin"])
            self.assertFalse(current.get("jd_preview"))
            self.assertFalse(current.get("draft"))

    def test_refresh_overwrites_manual_draft_and_confirms(self):
        jid, sid = self.make_job()
        self.db.save(jid, dict(self.db.detail(jid), jd="Manual draft body"), False)
        server = self.server([(jid, sid)])
        first = self.start(server)
        end = server.dispatch(dict(ticket=first["ticket"], id=sid, body=NEW_BODY))
        self.assertEqual((end["saved"], end["failed"]), (1, 0))
        current = self.db.detail(jid)
        self.assertEqual(current["jd"], NEW_BODY)
        self.assertEqual(current["jd_label"], "Confirmed")
        self.assertFalse(current.get("draft"))
        self.assertFalse(current.get("jd_preview"))

    def test_concurrent_edit_and_invalid_body_preserve_original(self):
        jid, sid = self.make_job()
        self.db.save(jid, dict(self.db.detail(jid), jd="Original confirmed"), True)
        server = self.server([(jid, sid)])
        first = self.start(server)
        with Library(self.path) as other:
            other.save(jid, dict(other.detail(jid), jd="Concurrent confirmed"), True)
        end = server.dispatch(dict(ticket=first["ticket"], id=sid, body=NEW_BODY))
        self.assertEqual((end["saved"], end["archived"], end["failed"], end["remaining"]),
                         (0, 0, 1, 0))
        self.assertTrue(end["lastError"])
        current = self.db.detail(jid)
        self.assertEqual(current["jd"], "Concurrent confirmed")
        self.assertEqual(current["jd_label"], "Confirmed")
        self.assertFalse(current.get("draft"))
        self.assertFalse(self.db._conn.in_transaction)

        draft, draft_sid = self.make_job()
        self.db.save(draft, dict(self.db.detail(draft), jd="Draft original"), False)
        server2 = self.server([(draft, draft_sid)])
        first2 = self.start(server2)
        end2 = server2.dispatch(
            dict(ticket=first2["ticket"], id=draft_sid, body=BODY + "\nEasy Apply"))
        self.assertEqual((end2["saved"], end2["failed"]), (0, 1))
        current2 = self.db.detail(draft)
        self.assertEqual(current2["jd"], "Draft original")
        self.assertTrue(current2.get("draft"))
        self.assertNotEqual(current2["jd_label"], "Confirmed")

    def test_concurrent_preview_change_blocks_overwrite(self):
        jid, sid = self.make_job()
        stage(self.db, jid, sid, BODY)
        server = self.server([(jid, sid)])
        first = self.start(server)
        with self.db._conn:
            self.db._conn.execute(
                "UPDATE jd_pages SET preview=? WHERE job_id=?", ("Concurrent preview", jid))
        end = server.dispatch(dict(ticket=first["ticket"], id=sid, body=NEW_BODY))
        self.assertEqual((end["saved"], end["failed"]), (0, 1))
        current = self.db.detail(jid)
        self.assertEqual(current["jd_preview"], "Concurrent preview")
        self.assertNotEqual(current["jd"], NEW_BODY)
        self.assertEqual(current["jd_label"], "Pending")

    def test_visible_original_snapshot_blocks_changes_since_ui_display(self):
        jid, sid = self.make_job()
        self.db.save(jid, dict(self.db.detail(jid), jd="Shown confirmed"), True)
        visible = self.db.detail(jid)
        server = self.server([(jid, sid)])
        with Library(self.path) as other:
            other.save(jid, dict(other.detail(jid), jd="Edited after display"), True)
        server.set_snapshots([visible])
        first = self.start(server)
        end = server.dispatch(dict(ticket=first["ticket"], id=sid, body=NEW_BODY))
        self.assertEqual((end["saved"], end["failed"]), (0, 1))
        current = self.db.detail(jid)
        self.assertEqual(current["jd"], "Edited after display")

    def test_expired_archives_undelivered_and_preserves_original_data(self):
        jid, sid = self.make_job()
        self.db.save(jid, dict(self.db.detail(jid), title="Edited title",
                               jd="Manual draft body"), False)
        with self.db._conn:
            self.db._conn.execute(
                "INSERT OR REPLACE INTO jd_pages(job_id,page,preview) VALUES (?,?,?)",
                (jid, permalink(sid), "Old preview"))
        before = self.db.detail(jid)
        server = self.server([(jid, sid)])
        first = self.start(server)
        end = server.dispatch(
            {"ticket": first["ticket"], "id": sid, "closed": True})
        self.assertEqual((end["saved"], end["archived"], end["failed"], end["remaining"]),
                         (0, 1, 0, 0))
        self.assertEqual(end.get("lastError"), "")
        current = self.db.detail(jid)
        self.assertEqual(current["stage"], "Archived")
        self.assertEqual(current["title"], "Edited title")
        self.assertEqual(current["jd"], "Manual draft body")
        self.assertTrue(current.get("draft"))
        self.assertEqual(current["jd_preview"], before["jd_preview"])
        self.assertEqual(current["jd_page"], before["jd_page"])
        self.assertFalse(self.db._conn.in_transaction)

        delivered, delivered_sid = self.make_job()
        self.db.save(delivered, dict(self.db.detail(delivered), jd="Delivered body"), True)
        self.db.stage(delivered, "Applied")
        before_delivered = self.db.detail(delivered)
        server2 = self.server([(delivered, delivered_sid)])
        first2 = self.start(server2)
        end2 = server2.dispatch(
            {"ticket": first2["ticket"], "id": delivered_sid, "closed": True})
        self.assertEqual((end2["saved"], end2["archived"]), (0, 0))
        self.assertEqual(self.db.detail(delivered), before_delivered)

    def test_expired_changed_stage_is_skipped_without_overwrite(self):
        jid, sid = self.make_job()
        self.db.save(jid, dict(self.db.detail(jid), jd="Delivered body"), True)
        self.db.stage(jid, "Applied")
        before = self.db.detail(jid)
        server = self.server([(jid, sid)])
        first = self.start(server)
        end = server.dispatch(
            {"ticket": first["ticket"], "id": sid, "closed": True})
        self.assertEqual((end["saved"], end["archived"], end["failed"],
                          end["skipped"], end["remaining"]),
                         (0, 0, 0, 1, 0))
        self.assertEqual(end["total"],
                         sum(end[k] for k in ("saved", "archived", "failed",
                                              "skipped", "remaining")))
        self.assertIn("Skipped 1", server.summary())
        self.assertEqual(self.db.detail(jid), before)

    def test_unselected_job_is_untouched(self):
        chosen, chosen_sid = self.make_job()
        other, other_sid = self.make_job()
        self.db.save(other, dict(self.db.detail(other), jd="Unselected confirmed"), True)
        before = self.db.detail(other)
        server = self.server([(chosen, chosen_sid)])
        first = self.start(server)
        end = server.dispatch(
            dict(ticket=first["ticket"], id=chosen_sid, body=NEW_BODY))
        self.assertEqual((end["saved"], end["failed"]), (1, 0))
        self.assertEqual(self.db.detail(chosen)["jd"], NEW_BODY)
        self.assertEqual(self.db.detail(other), before)

    def test_normal_mode_ignores_client_refresh_and_protects_confirmed(self):
        jid, sid = self.make_job()
        self.db.save(jid, dict(self.db.detail(jid), jd="Already confirmed"), True)
        before = self.db.detail(jid)
        server = self.server([(jid, sid)], refresh=False)
        first = self.start(server)
        end = server.dispatch(
            {"ticket": first["ticket"], "id": sid, "body": NEW_BODY, "refresh": True})
        self.assertEqual((end["saved"], end["failed"]), (0, 1))
        self.assertEqual(self.db.detail(jid), before)

    def test_refresh_still_rejects_bad_ids_and_body(self):
        jid, sid = self.make_job()
        self.db.save(jid, dict(self.db.detail(jid), jd="Original confirmed"), True)
        before = self.db.detail(jid)
        server = self.server([(jid, sid)])
        first = self.start(server)
        end = server.dispatch(
            dict(ticket=first["ticket"], id="999999", body=NEW_BODY))
        self.assertEqual((end["saved"], end["failed"]), (0, 1))
        self.assertEqual(self.db.detail(jid), before)

        jid2, sid2 = self.make_job()
        self.db.save(jid2, dict(self.db.detail(jid2), jd="Draft original"), False)
        before2 = self.db.detail(jid2)
        for body in (None, "", "x" * 119, BODY + "\nEasy Apply"):
            with self.subTest(body=body):
                server3 = self.server([(jid2, sid2)])
                first3 = self.start(server3)
                end3 = server3.dispatch(
                    dict(ticket=first3["ticket"], id=sid2, body=body))
                self.assertEqual((end3["saved"], end3["failed"]), (0, 1))
                self.assertEqual(self.db.detail(jid2), before2)
