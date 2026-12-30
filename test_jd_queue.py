"""Offline tests using fictional Library.detail records."""

import unittest
from copy import deepcopy

from jd_queue import plan, remaining


def job(jid, decision="Keep", label="Missing", stage="Not applied"):
    return {
        "job_id": jid,
        "stage": stage,
        "jd_label": label,
        "analysis": {"decision": decision},
        "sources": [],
    }


class QueueTests(unittest.TestCase):
    def test_stable_groups_without_links(self):
        jobs = [
            job("s2", "Skip"),
            job("u2", "Check"),
            job("k2", label="Excerpt"),
            job("p2", "Check", "Pending"),
            job("s1", "Skip", "Pending"),
            job("k1"),
            job("u1", "Check", "Excerpt"),
            job("p1", "Keep", "Pending"),
            job("k2", label="Excerpt"),
            job("s2", "Skip"),
        ]
        expected = ["p2", "p1", "k2", "k1", "u2", "u1"]
        self.assertEqual(plan(jobs), expected)
        self.assertEqual(plan(jobs, include_skipped=True), expected + ["s2", "s1"])

    def test_stage_and_confirmation_apply_to_both_functions(self):
        jobs = [job(stage, label="Pending", stage=stage)
                for stage in ("Applied", "Interview", "Rejected", "Archived")]
        jobs.extend([job("done", label="Confirmed"), job("open")])
        ids = [row["job_id"] for row in jobs]
        self.assertEqual(plan(jobs, True), ["open"])
        self.assertEqual(remaining(ids, jobs), ["open"])

    def test_resume_saved_order_including_skips(self):
        jobs = [job("new"), job("preview", label="Pending"),
                job("keep"), job("skip", "Skip")]
        ids = ["skip", "gone", "keep", "skip", "preview", "keep"]
        self.assertEqual(remaining(ids, jobs), ["skip", "keep", "preview"])

    def test_inputs_unchanged(self):
        jobs = [job("a"), job("b", label="Pending"), job("a")]
        ids = ["b", "a", "b"]
        before = deepcopy((jobs, ids))
        plan(jobs)
        remaining(ids, jobs)
        self.assertEqual((jobs, ids), before)

    def test_empty(self):
        self.assertEqual(plan([]), [])
        self.assertEqual(remaining([], [job("a")]), [])
        self.assertEqual(remaining(["a"], []), [])
