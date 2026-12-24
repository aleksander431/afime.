import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

import rutracker_refresh as jobs


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(jobs, "REPORT", root / "report.json"))
        self.enterContext(patch.object(jobs, "PAUSE", root / "paused"))
        self.enterContext(patch.object(jobs, "time", return_value=10000))
        self.request = self.enterContext(patch.object(jobs, "request"))
        self.state = {"success": 123}
        self.stop = Event()

    def run_cycle(self):
        jobs.run_cycle(self.stop, self.state, 43200, 86400)

    def test_timeout_stops_batch_preserves_success_and_backs_off(self):
        for delay in (43200, 43200, 86400, 86400):
            self.state["next"] = 0
            self.request.reset_mock()
            self.request.side_effect = ['{"jobs":[]}', TimeoutError()]
            self.run_cycle()
            self.assertEqual(self.request.call_count, 2)
            self.assertGreater(self.request.call_args.kwargs["timeout"], 1204)
            self.assertEqual(self.state["next"], 10000 + delay)
            self.assertEqual(self.state["success"], 123)
            self.run_cycle()
            self.assertEqual(self.request.call_count, 2)

    def test_report_keeps_last_50_finished_attempts(self):
        for number in range(55):
            jobs.publish(self.state, "checking")
            jobs.publish(self.state, "failed")
        jobs.publish(self.state, "ok")
        jobs.publish(self.state, "ok", archive_due=12000)
        self.assertEqual(len(self.state["events"]), 50)
        self.assertEqual([e["phase"] for e in self.state["events"][:2]], ["ok", "failed"])

    def test_paused_busy_and_unconfirmed(self):
        jobs.PAUSE.touch()
        self.run_cycle()
        self.request.assert_not_called()
        jobs.PAUSE.unlink()
        self.request.side_effect = ['{"jobs":[{"tracker":"rutracker","job":"ParseAllTask"}]}']
        self.run_cycle()
        self.assertEqual(self.state["phase"], "busy")
        self.state["next"] = 0
        self.request.side_effect = ['{"jobs":[]}', "33 - 0 - False"]
        self.run_cycle()
        self.assertEqual(self.state["phase"], "failed")

    def test_upgrade_and_restart_keep_deadline(self):
        self.state.update(phase="failed", updated=9000, next=9900, failures=3)
        jobs.restore_schedule(self.state, 43200)
        self.assertEqual(self.state["next"], 95400)
        self.run_cycle()
        self.request.assert_not_called()
        self.state.update(phase="checking", next=50000)
        jobs.restore_schedule(self.state, 43200)
        self.assertEqual(self.state["phase"], "interrupted")
        self.assertEqual(self.state["next"], 50000)

    def test_complete_cycle_and_archive(self):
        self.request.side_effect = ['{"jobs":[]}'] + [f"{n} - 0 - True" for n in jobs.ANIME_FORUMS] + [
            "ok", '{"jobs":[]}', "ok", '{"jobs":[]}', "ok"]
        self.run_cycle()
        self.assertEqual(self.state["next"], 53200)
        self.assertEqual(self.state["success"], 10000)
        self.assertEqual(self.state["archive_due"], 96400)
        self.assertIn("1391", self.request.call_args.args[0])
