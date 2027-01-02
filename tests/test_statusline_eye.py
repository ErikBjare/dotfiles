"""Eye time split per AW day in the Claude Code status line."""

import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "home/.claude/scripts/statusline.py"
spec = importlib.util.spec_from_file_location("statusline", SCRIPT)
statusline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(statusline)


def local(*ymdhm):
    return time.mktime((*ymdhm, 0, 0, 0, -1))


class EyeDaysTest(unittest.TestCase):
    def setUp(self):
        self._tz = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/Stockholm"
        time.tzset()

    def tearDown(self):
        if self._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._tz
        time.tzset()

    def test_periods_split_at_the_aw_day_start_not_midnight(self):
        periods = statusline.day_periods(local(2026, 12, 7, 22, 0), local(2026, 12, 8, 10, 0), 4.0)
        self.assertEqual(
            periods,
            [
                ("2026-12-07", local(2026, 12, 7, 22, 0), local(2026, 12, 8, 4, 0)),
                ("2026-12-08", local(2026, 12, 8, 4, 0), local(2026, 12, 8, 10, 0)),
            ],
        )

    def test_one_hour_past_midnight_still_belongs_to_the_previous_day(self):
        periods = statusline.day_periods(local(2026, 12, 7, 23, 0), local(2026, 12, 8, 1, 0), 4.0)
        self.assertEqual([d for d, _, _ in periods], ["2026-12-07"])

    def test_boundary_is_wall_clock_on_dst_nights(self):
        spring = statusline.day_periods(local(2026, 3, 28, 22, 0), local(2026, 3, 29, 6, 0), 4.0)
        self.assertEqual(spring[0][2], local(2026, 3, 29, 4, 0))
        self.assertEqual(time.localtime(spring[0][2]).tm_hour, 4)
        autumn = statusline.day_periods(local(2026, 10, 24, 22, 0), local(2026, 10, 25, 6, 0), 4.0)
        self.assertEqual(time.localtime(autumn[0][2]).tm_hour, 4)
        self.assertEqual([d for d, _, _ in autumn], ["2026-10-24", "2026-10-25"])

    def test_single_day_has_no_suffix(self):
        self.assertEqual(statusline.eye_days_suffix([["2026-12-08", 900]], "2026-12-08"), "")

    def test_days_under_a_minute_are_ignored(self):
        self.assertEqual(statusline.eye_days_suffix([["2026-12-07", 30], ["2026-12-08", 900]], "2026-12-08"), "")

    def test_two_days_name_yesterday_and_today(self):
        self.assertEqual(
            statusline.eye_days_suffix([["2026-12-07", 3600], ["2026-12-08", 900]], "2026-12-08"),
            " (1h00m yesterday, 15m today)",
        )

    def test_today_comes_from_now_not_the_last_queried_period(self):
        days = [["2026-12-07", 3600], ["2026-12-08", 900], ["2026-12-09", 0]]
        self.assertEqual(statusline.eye_days_suffix(days, "2026-12-08"), " (1h00m yesterday, 15m today)")

    def test_idle_today_still_names_yesterday(self):
        days = [["2026-12-06", 600], ["2026-12-07", 900], ["2026-12-08", 0]]
        self.assertEqual(statusline.eye_days_suffix(days, "2026-12-08"), " (10m Sun, 15m yesterday)")

    def test_more_than_three_days_keeps_the_last_three(self):
        days = [["2026-12-01", 600], ["2026-12-03", 120], ["2026-12-07", 3600], ["2026-12-08", 900]]
        self.assertEqual(
            statusline.eye_days_suffix(days, "2026-12-08"), " (…, 2m Thu, 1h00m yesterday, 15m today)"
        )


class AskAwTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        patch = mock.patch.object(statusline, "CACHE_DIR", self.dir)
        patch.start()
        self.addCleanup(patch.stop)
        self.asked = 0

    def answer(self):
        self.asked += 1
        return "answer"

    def no_answer(self):
        self.asked += 1
        raise TimeoutError

    def test_after_no_answer_nobody_asks_for_a_while(self):
        self.assertIsNone(statusline.ask_aw(self.no_answer))
        self.assertIsNone(statusline.ask_aw(self.answer))
        self.assertEqual(self.asked, 1)
        resting = os.path.join(self.dir, "aw-no-answer")
        old = time.time() - statusline.AW_REST - 1
        os.utime(resting, (old, old))
        self.assertEqual(statusline.ask_aw(self.answer), "answer")
        self.assertEqual(statusline.ask_aw(self.answer), "answer")
        self.assertEqual(self.asked, 3)

    def test_one_question_at_a_time(self):
        self.assertIsNone(statusline.ask_aw(lambda: statusline.ask_aw(self.answer)))
        self.assertEqual(self.asked, 0)

    def test_without_an_answer_the_last_known_time_stays(self):
        out = Path(self.dir, "x.eye.json")
        out.write_text('{"name": "x", "secs": 60}')
        with mock.patch.object(statusline.urllib.request, "urlopen", side_effect=TimeoutError):
            statusline.eye_time_query("x", time.time() - 60, str(out))
        self.assertEqual(out.read_text(), '{"name": "x", "secs": 60}')

    def test_sessions_share_one_question_and_finished_days_are_asked_once(self):
        now = local(2027, 1, 2, 12, 0)
        asked = []

        def titles(periods):
            asked.append(len(periods))
            return [{"[main] ✳ one (~)": 60.0, "[main] ✳ two (~/x)": 30.0, "[main] one and more (~)": 5.0} for _ in periods]

        out = Path(self.dir, "x.eye.json")
        for patch in (
            mock.patch.object(statusline, "_titles_per_period", titles),
            mock.patch.object(statusline, "aw_day_start", return_value=4.0),
            mock.patch.object(statusline.time, "time", side_effect=lambda: now),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        statusline.eye_time_query("one", now - 2 * 86400, str(out))
        got = statusline.json.loads(out.read_text())
        self.assertEqual(got["days"], [["2026-12-31", 60], ["2027-01-01", 60], ["2027-01-02", 60]])
        self.assertEqual((got["secs"], got["today"]), (180, "2027-01-02"))
        statusline.eye_time_query("two", now - 2 * 86400, str(out))
        self.assertEqual(statusline.json.loads(out.read_text())["secs"], 90)
        self.assertEqual(asked, [3])
        now += 61
        statusline.eye_time_query("two", now - 2 * 86400, str(out))
        self.assertEqual(asked, [3, 1])
        # a day that starts at another hour is asked for again
        now += 61
        statusline.aw_day_start.return_value = 5.0
        statusline.eye_time_query("two", now - 2 * 86400, str(out))
        self.assertEqual(asked, [3, 1, 3])
        cache = Path(statusline.CACHE_DIR, "aw-eye-days.json")
        self.assertEqual(cache.stat().st_mode & 0o777, 0o600)

    def test_a_finished_day_is_asked_once_more_an_hour_after_its_end(self):
        now = local(2027, 1, 2, 4, 1)
        asked = []

        def titles(periods):
            asked.append(len(periods))
            return [{} for _ in periods]

        for patch in (
            mock.patch.object(statusline, "_titles_per_period", titles),
            mock.patch.object(statusline, "aw_day_start", return_value=4.0),
            mock.patch.object(statusline.time, "time", side_effect=lambda: now),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        for minutes in (0, 2, 60, 2, 120):  # 4:01, 4:03, 5:03, 5:05, 7:05
            now += minutes * 60
            statusline.eye_time_query("one", local(2027, 1, 1, 12, 0), str(Path(self.dir, "z.eye.json")))
        self.assertEqual(asked, [2, 1, 2, 1, 1])

    def test_an_unset_day_start_is_four_but_a_fault_is_no_answer(self):
        def answer(code):
            return statusline.urllib.error.HTTPError("", code, "", {}, None)

        with mock.patch.object(statusline.urllib.request, "urlopen", side_effect=answer(404)):
            self.assertEqual(statusline.aw_day_start(), 4.0)
        with mock.patch.object(statusline.urllib.request, "urlopen", side_effect=answer(503)):
            self.assertRaises(OSError, statusline.aw_day_start)

    def test_a_long_session_gets_its_days_in_parts_that_are_kept(self):
        now = local(2027, 1, 20, 12, 0)
        asked = []

        def titles(periods):
            asked.append(len(periods))
            if len(asked) == 2:
                raise TimeoutError
            return [{"[main] one (~)": 60.0} for _ in periods]

        for patch in (
            mock.patch.object(statusline, "_titles_per_period", titles),
            mock.patch.object(statusline, "aw_day_start", return_value=4.0),
            mock.patch.object(statusline, "AW_REST", 0),
            mock.patch.object(statusline.time, "time", side_effect=lambda: now),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        out = Path(self.dir, "long.eye.json")
        statusline.eye_time_query("one", now - 11 * 86400, str(out))
        self.assertEqual((asked, out.exists()), ([5, 5], False))
        statusline.eye_time_query("one", now - 11 * 86400, str(out))
        self.assertEqual(asked, [5, 5, 5, 2])
        self.assertEqual(statusline.json.loads(out.read_text())["secs"], 12 * 60)

    def test_nothing_is_stored_while_the_start_of_the_day_is_unknown(self):
        for patch in (
            mock.patch.object(statusline, "_titles_per_period", lambda periods: self.fail("asked anyway")),
            mock.patch.object(statusline, "aw_day_start", side_effect=OSError),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        out = Path(self.dir, "y.eye.json")
        statusline.eye_time_query("one", statusline.time.time() - 86400, str(out))
        self.assertFalse(out.exists())
        self.assertFalse(Path(statusline.CACHE_DIR, "aw-eye-days.json").exists())



if __name__ == "__main__":
    unittest.main()
