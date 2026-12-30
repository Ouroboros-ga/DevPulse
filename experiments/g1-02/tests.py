"""Public queries and offline comparison only. All times here are literal FILETIMEs."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent


def query(events, *filters, exit_code=0):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "stream.jsonl"
        path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        result = subprocess.run([sys.executable, "-IBS", str(ROOT / "query.py"),
                                 str(path), *map(str, filters)], capture_output=True)
        if result.returncode != exit_code:
            raise AssertionError((result.returncode, result.stderr, result.stdout))
        return json.loads(result.stdout)


class History(unittest.TestCase):
    def test_preexisting_not_created_at_first_sample_and_disappearance_is_not_exit(self):
        result = query([dict(op="open", at=200), dict(op="sample", at=210, pid=8, born=100),
                        dict(op="sample", at=222, pid=8, born=100), dict(op="close", at=400)])
        row, = result["instances"]
        self.assertEqual([row[k] for k in ("pid", "created_ft", "first_ft", "last_ft",
                                          "exit_ft", "exit_seen_ft", "origin", "start_event")],
                         [8, 100, 210, 222, None, None, "preexisting", False])

    def test_late_exit_matches_old_generation_even_when_pid_has_returned(self):
        rows = query([dict(op="open", at=100), dict(op="start", at=160, pid=8, born=150),
                      dict(op="sample", at=255, pid=8, born=250),
                      dict(op="stop", at=269, pid=8, born=150, end=199, code=7),
                      dict(op="start", at=275, pid=8, born=250),
                      dict(op="close", at=300)])["instances"]
        self.assertEqual([(r["created_ft"], r["first_ft"], r["last_ft"], r["exit_ft"],
                           r["exit_seen_ft"], r["exit_code"], r["start_event"]) for r in rows],
                         [(150, 160, 160, 199, 269, 7, True),
                          (250, 255, 275, None, None, None, True)])

    def test_pause_loss_and_weak_pid_do_not_fill_in_history(self):
        result = query([dict(op="open", at=100), dict(op="sample", at=125, pid=7, born=115),
                        dict(op="pause", at=160), dict(op="resume", at=200),
                        dict(op="start", at=201, pid=7, born=170),
                        dict(op="sample", at=210, pid=7, born=170),
                        dict(op="stop", at=220, pid=7, born=0, end=215, code=0),
                        dict(op="loss", since=225, at=265, count=2),
                        dict(op="stop", at=288, pid=9, born=245, end=277, code=7),
                        dict(op="close", at=300)])
        self.assertEqual(result["gaps"], [
            dict(reason="pause", begin_ft=160, end_ft=200),
            dict(reason="loss", begin_ft=225, end_ft=265, count=2)])
        self.assertEqual([(r["pid"], r["created_ft"], r["first_ft"], r["exit_ft"], r["origin"])
                          for r in result["instances"]],
                         [(7, 115, 125, None, "in_window"), (7, 170, 210, None, "gap"),
                          (9, 245, None, 277, "gap")])
        self.assertEqual(result["unlinked"], 1)

    def test_query_pid_and_half_open_time_window_never_borrows_future_stop(self):
        result = query([dict(op="open", at=100), dict(op="sample", at=125, pid=7, born=115),
                        dict(op="sample", at=150, pid=8, born=120),
                        dict(op="sample", at=180, pid=7, born=115),
                        dict(op="wait", at=205, pid=7, born=115, end=195, code=0),
                        dict(op="pause", at=210), dict(op="resume", at=260),
                        dict(op="close", at=300)], "--pid", 7, "--since-ft", 150, "--until-ft", 205)
        row, = result["instances"]
        self.assertEqual((result["begin_ft"], result["end_ft"], result["gaps"], row["origin"],
                          row["first_ft"], row["exit_ft"], row["verdict"]),
                         (150, 205, [], "preexisting", 180, None, "confirmed"))

    def test_repeated_pid_filters_keep_all_selected_generations_only(self):
        events = [dict(op="open", at=50),
                  *(dict(op="sample", at=born + 1, pid=pid, born=born)
                    for pid, born in ((2, 100), (3, 110), (2, 140), (4, 150))),
                  dict(op="close", at=200)]
        result = query(events, "--pid", 2, "--pid", 4)
        self.assertEqual([(r["pid"], r["created_ft"]) for r in result["instances"]],
                         [(2, 100), (2, 140), (4, 150)])
        self.assertEqual(query(events, "--until-ft", 0, exit_code=2)["error"],
                         "invalid observation stream")

    def test_closed_session_loss_is_not_hidden_by_narrowing_the_time_range(self):
        events = [dict(op="open", at=50), dict(op="sample", at=90, pid=4, born=88),
                  dict(op="wait", at=180, pid=4, born=88, end=165, code=7),
                  dict(op="loss", since=110, at=135, count=1),
                  dict(op="close", at=200, lost=5)]
        result = query(events, "--since-ft", 80, "--until-ft", 125)
        self.assertEqual([(gap["begin_ft"], gap["end_ft"], gap["count"]) for gap in result["gaps"]],
                         [(110, 125, 1), (80, 125, 5)])
        row, = result["instances"]
        self.assertIsNone(row["exit_ft"])
        self.assertEqual(row["origin"], "gap")

    def test_kernel_signal_without_creation_time_cannot_join_a_reused_pid(self):
        signals = [dict(op="kstart", at=150, stamp=120, pid=42),
                   dict(op="kstop", at=258, stamp=170, pid=42, code=7)]
        stream = [dict(op="open", at=100), signals[0], dict(op="sample", at=250, pid=42, born=225),
                  signals[1], dict(op="close", at=300)]
        result = query(stream)
        self.assertEqual(result["signals"], signals)
        self.assertEqual(result["unlinked"], 2)
        row, = result["instances"]
        self.assertEqual((row["created_ft"], row["first_ft"], row["exit_ft"]), (225, 250, None))
        self.assertEqual(query(stream, "--until-ft", 251)["signals"], signals[:1])
        self.assertFalse(query(stream, "--pid", 8)["instances"])

    def test_closed_trace_counters_and_conflicting_exits_remain_explicit(self):
        result = query([dict(op="open", at=100), dict(op="sample", at=140, pid=8, born=110),
                        dict(op="stop", at=160, pid=8, born=110, end=150, code=0),
                        dict(op="wait", at=165, pid=8, born=110, end=155, code=7),
                        dict(op="close", at=170, lost=3, buffers_lost=1, decode_errors=2)])
        row, = result["instances"]
        self.assertEqual([row["verdict"], row["exit_ft"], row["exit_seen_ft"]], ["unknown", None, None])
        self.assertEqual(result["gaps"], [dict(reason="loss", begin_ft=100, end_ft=170,
                                                count=3, buffers_lost=1, decode_errors=2)])

    def test_a_denied_or_truncated_stream_cannot_be_queried_as_a_quiet_window(self):
        for events in ([dict(op="blocked", stage="start", rc=5)],
                       [dict(op="open", at=5), dict(op="sample", at=55, pid=4, born=50)],
                       [dict(op="open", at=5), dict(op="resume", at=20), dict(op="close", at=50)]):
            with self.subTest(events=events):
                self.assertEqual(query(events, exit_code=2)["error"], "invalid observation stream")


class Scoring(unittest.TestCase):
    def test_measured_lifetimes_and_distinct_start_exit_denominators(self):
        from score import compare
        truth = [dict(scenario="normal", pid=1, created_ft=1_000_000, exited_ft=1_450_000,
                      code=7, sleep_ms=1000),
                 dict(scenario="normal", pid=2, created_ft=2_000_000, exited_ft=3_000_000,
                      code=0, sleep_ms=85)]
        observed = query([dict(op="open", at=900_000),
                          dict(op="sample", at=1_250_000, pid=1, born=1_000_000),
                          dict(op="stop", at=3_200_000, pid=2, born=2_000_000, end=3_000_000, code=0),
                          dict(op="close", at=5_000_000)])
        score = compare(truth, observed)
        self.assertEqual([d["bucket"] for d in score["details"]], ["10-100", "100-1000"])
        self.assertEqual(score["details"][0]["discovery_ms"], 25)
        self.assertEqual(score["details"][1]["exit_delay_ms"], 20)
        self.assertEqual(score["total"]["start_rate"], 0.5)
        self.assertEqual(score["total"]["exit_rate"], 0.5)
        self.assertEqual(score["buckets"]["10000+"]["undefined"]["coverage"], "no valid truth")
        self.assertFalse(score["complete"])

    def test_pid_only_signals_are_unknown_even_if_event_times_look_exact(self):
        from score import compare
        truth = [dict(scenario="brief", pid=7, created_ft=11, exited_ft=31, code=7)]
        observed = query([dict(op="open", at=5), dict(op="kstart", at=14, stamp=11, pid=7),
                          dict(op="kstop", at=35, stamp=31, pid=7, code=7), dict(op="close", at=50)])
        result = compare(truth, observed)
        self.assertEqual(result["total"]["unknown"], 1)
        self.assertEqual((result["total"]["starts"], result["total"]["exits"]), (0, 0))
        self.assertFalse(result["complete"])
        self.assertEqual(result["unlinked_events"], 2)

    def test_unidentified_event_remains_unresolved_when_all_known_targets_are_correct(self):
        from score import compare
        truth = [dict(scenario="normal", pid=7, created_ft=11, exited_ft=31, code=0)]
        observed = query([dict(op="open", at=5), dict(op="sample", pid=7, born=11, at=13),
                          dict(op="stop", at=33, pid=7, born=0, end=31, code=0),
                          dict(op="wait", at=35, pid=7, born=11, end=31, code=0),
                          dict(op="close", at=50)])
        result = compare(truth, observed)
        self.assertEqual(result["total"]["correct"], 1)
        self.assertFalse(result["complete"])
        self.assertEqual(result["unlinked_events"], 1)

    def test_wrong_identity_duplicate_missing_unknown_and_empty_cannot_pass(self):
        from score import compare
        truth = [dict(scenario="restart", pid=i, created_ft=1000, exited_ft=2000, code=0)
                 for i in range(1, 8)]
        actual = query([dict(op="open", at=1),
                        *(dict(op="sample", at=1500, pid=i, born=1000) for i in range(1, 7)),
                        dict(op="sample", at=1501, pid=20, born=1100), dict(op="close", at=3000)])
        rows = actual["instances"]
        rows[0]["created_ft"] = 900
        rows.append(rows[1])
        for row, status in zip(rows[2:5], ["unknown", "candidate", "not_applicable"]):
            row["verdict"] = status
        score = compare(truth, actual)
        self.assertFalse(score["complete"])
        self.assertEqual([d["status"] for d in score["details"]], [
            "wrong", "duplicate", "unknown", "candidate", "not_applicable", "correct", "missing"])
        self.assertEqual(score["unexpected"], [6])
        total = score["scenarios"]["restart"]
        self.assertEqual((total["accuracy"], total["coverage"], total["wrong_link"],
                          total["duplicates"]), (0.5, 2/7, 1/7, 1))
        empty = compare([], actual)
        self.assertFalse(empty["complete"])
        self.assertIsNone(empty["total"]["accuracy"])
        self.assertEqual(empty["total"]["undefined"]["accuracy"], "no confirmations")
        self.assertEqual(compare([{}], actual)["total"]["no_truth"], 1)

    def test_cross_generation_exit_and_fabricated_gap_are_rejected(self):
        from score import compare
        truth = [dict(scenario="reuse", pid=17, created_ft=b, exited_ft=e, code=0)
                 for b, e in [(100, 200), (300, 450)]]
        observed = query([dict(op="open", at=1), dict(op="sample", at=120, pid=17, born=100),
                          dict(op="stop", at=480, pid=17, born=100, end=450, code=0),
                          dict(op="sample", at=350, pid=17, born=300),
                          dict(op="pause", at=380), dict(op="resume", at=430),
                          dict(op="close", at=500)])
        observed["instances"][1]["last_ft"] = 400
        score = compare(truth, observed)
        self.assertEqual(score["total"]["wrong_link"], 1)
        self.assertEqual(score["details"][0]["diff"]["exit_ft"], [200, 450])
        self.assertIn("last_ft", score["details"][1]["diff"])
        self.assertFalse(score["complete"])

    def test_score_cli_returns_failure_when_a_whole_lifetime_is_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "truth").write_text(json.dumps([dict(pid=56, created_ft=1100, exited_ft=1900,
                                                        code=0, scenario="missing")]))
            (root / "candidate").write_text(json.dumps(dict(begin_ft=950, end_ft=3000,
                                                           instances=[], gaps=[])))
            run = subprocess.run([sys.executable, "-IBS", str(ROOT / "score.py"),
                                  str(root / "truth"), str(root / "candidate")], capture_output=True)
            self.assertEqual(run.returncode, 1)
            self.assertEqual(json.loads(run.stdout)["total"]["missing"], 1)

    def test_unverified_controller_identity_does_not_become_ground_truth(self):
        from score import compare
        export = query([dict(op="open", at=5), dict(op="sample", pid=8, born=41, at=45),
                        dict(op="wait", pid=8, born=41, at=92, end=85, code=0),
                        dict(op="close", at=100)])
        item = dict(scenario="live", launched=True, pid=8, created_ft=41, final_created_ft=41,
                    exited_ft=85, code=0, requested_code=0, challenge=7, response=7)
        self.assertTrue(compare([item], export)["complete"])
        for bad in (dict(final_created_ft=44), dict(launched=False), dict(response=6),
                    dict(requested_code=7)):
            with self.subTest(bad=bad):
                scored = compare([dict(item, **bad)], export)
                self.assertFalse(scored["complete"])
                self.assertEqual(scored["total"]["no_truth"], 1)
                self.assertIsNone(scored["total"]["coverage"])

    def test_refuses_claiming_preexisting_service_started_under_observation(self):
        from score import compare
        truth = [dict(scenario="preexisting", pid=12, created_ft=101, exited_ft=900, code=0)]
        export = query([dict(op="open", at=250), dict(op="sample", at=255, pid=12, born=101),
                        dict(op="wait", at=920, pid=12, born=101, end=900, code=0),
                        dict(op="close", at=950)])
        export["instances"][0]["origin"] = "in_window"
        result = compare(truth, export)
        self.assertEqual(result["details"][0]["diff"]["origin"], ["preexisting", "in_window"])
        self.assertFalse(result["complete"])


class Plan(unittest.TestCase):
    def test_delivery_diagnostics_rotate_both_event_sources_and_reject_excess_sessions(self):
        cmd = [sys.executable, "-EBS", str(ROOT / "batch.py"), "--diagnostics", "--plan", "--rounds"]
        result = subprocess.run([*cmd, "6"], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        jobs = json.loads(result.stdout)
        self.assertEqual(len(jobs), 6)
        for i, job in enumerate(jobs):
            self.assertEqual(job["seed"], 10200 + i)
            self.assertEqual(set(job["modes"]), {"etwWide", "etwWide100", "mixWide", "kernel100"})
        # The helper is bounded to 36 sessions including the initial checks and pauses.
        self.assertEqual(subprocess.run([*cmd, "8"], capture_output=True).returncode, 2)


    def test_high_resolution_polling_has_its_own_ordinary_baseline(self):
        plan = subprocess.run([sys.executable, "-EBS", str(ROOT / "batch.py"), "--timer",
                               "--plan", "--rounds", "6"], capture_output=True)
        self.assertEqual(plan.returncode, 0, plan.stderr)
        jobs = json.loads(plan.stdout)
        self.assertEqual([j["seed"] for j in jobs], list(range(10200, 10206)))
        self.assertTrue(all(sorted(j["modes"]) == ["baseline", "timer10", "timer5"] for j in jobs))
        self.assertEqual({j["modes"][0] for j in jobs}, {"baseline", "timer10", "timer5"})

    def test_ordinary_and_consented_plans_use_the_same_seeds_and_rotate_order(self):
        def plan(*flags):
            cmd = [sys.executable, "-EBS", str(ROOT / "batch.py"), "--plan", "--rounds", "6", *flags]
            result = subprocess.run(cmd, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        ordinary = plan()
        elevated = plan("--enhanced")
        self.assertEqual([r["seed"] for r in ordinary], [r["seed"] for r in elevated])
        self.assertEqual({r["modes"][0] for r in ordinary},
                         {"baseline", "poll25", "poll100", "poll1000", "watch25", "watch100"})
        self.assertEqual({r["modes"][0] for r in elevated}, {"etw", "etw100", "mix"})
        self.assertTrue(all(sorted(r["modes"]) == ["etw", "etw100", "mix"] for r in elevated))


class Replay(unittest.TestCase):
    def test_controlled_reuse_and_removing_exit_cannot_change_the_second_generation(self):
        from controls import exercise
        truth = [dict(scenario="restart", pid=p, created_ft=b, exited_ft=e, code=c)
                 for p, b, e, c in ((8, 100, 250, 7), (4, 350, 500, 0))]
        events = [dict(op="open", at=10), dict(op="sample", pid=8, born=100, at=110),
                  dict(op="wait", pid=8, born=100, at=280, end=250, code=7),
                  dict(op="sample", pid=4, born=350, at=400),
                  dict(op="wait", pid=4, born=350, at=580, end=500, code=0),
                  dict(op="close", at=610)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            summary = exercise(truth, events, root)
            self.assertTrue(summary["reuse"]["complete"])
            self.assertEqual(summary["drop_exit"]["exits"], 1)
            self.assertEqual(summary["drop_lifetime"]["missing"], 1)
            self.assertEqual(summary["splice"]["wrong"], 1)
            self.assertEqual(summary["duplicate"]["duplicates"], 1)
            self.assertFalse(summary["empty"]["complete"])
            damaged = json.loads((root / "drop_exit" / "candidate.json").read_bytes())
            self.assertEqual([r["pid"] for r in damaged["instances"]], [8, 8])
            self.assertEqual([r["exit_code"] for r in damaged["instances"]], [None, 0])
            self.assertEqual(damaged["gaps"][0]["reason"], "loss")


class IndependentReview(unittest.TestCase):
    def test_review_must_verify_kernel_signals_without_promoting_them(self):
        from audit import crosscheck
        events = [dict(op="open", at=10), dict(op="kstart", at=50, stamp=40, pid=8),
                  dict(op="pause", at=70), dict(op="resume", at=100),
                  dict(op="kstop", at=110, stamp=85, pid=8, code=7),
                  dict(op="close", at=120)]
        output = query(events)
        crosscheck(events, output)
        self.assertEqual(output["unlinked"], 1)
        output["unlinked"] = 0
        with self.assertRaisesRegex(ValueError, "signal"):
            crosscheck(events, output)
        output["unlinked"] = 1
        output["signals"][0]["stamp"] -= 5
        with self.assertRaisesRegex(ValueError, "signal"):
            crosscheck(events, output)

    def test_conflicting_etw_and_handle_exit_must_stay_unresolved_in_audit(self):
        from audit import crosscheck
        events = [dict(op="open", at=10), dict(op="sample", at=40, pid=8, born=20),
                  dict(op="wait", at=66, end=60, code=0, pid=8, born=20),
                  dict(op="stop", at=90, end=59, code=0, pid=8, born=20),
                  dict(op="close", at=110)]
        output = query(events)
        crosscheck(events, output)
        self.assertEqual(output["instances"][0]["verdict"], "unknown")
        output["instances"][0].update(verdict="confirmed", exit_ft=60, exit_seen_ft=66, exit_code=0)
        with self.assertRaisesRegex(ValueError, "exit"):
            crosscheck(events, output)

    def test_every_etw_family_proves_own_session_closed_and_agrees_on_event_counts(self):
        import audit
        footer = dict(stop_rc=0, process_rc=0, check_rc=4201, delivered=30,
                      callbacks=40, provider_records=33, markers=1, decode_errors=0)
        for mode in ("etw", "mix", "etwWide", "etwWide100", "mixWide", "kernel100"):
            audit.validate_close(mode, footer)
            for edit in (dict(check_rc=0), dict(delivered=34), dict(callbacks=33),
                         dict(process_rc=5), dict(stop_rc=5)):
                with self.assertRaises(ValueError):
                    audit.validate_close(mode, {**footer, **edit})
        audit.validate_close("timer10", dict(stop_rc=0, process_rc=0, check_rc=0))

    def test_signal_timing_requires_unique_pid_coherent_bounds_and_exit_status(self):
        import audit
        target = dict(request_ft=1000, ready_ft=7000, created_ft=2000, exited_ft=102000,
                      waited_ft=105000, code=7, pid=85, scenario="restart")
        start = dict(op="kstart", stamp=3000, at=42000, pid=85)
        stop = dict(op="kstop", stamp=101500, at=152000, pid=85, code=7)
        def check(events, truth=None):
            return audit.signal_checks(truth or [target], events)
        rows, counts = check([start, stop])
        self.assertEqual((counts["start"], counts["stop"], counts["rejected"]), (1, 1, 0))
        self.assertEqual((rows[0]["start_ms"], rows[0]["stop_ms"], rows[0]["bucket"]), (4, 5, "10-100"))
        for invalid in (dict(start, at=1999), dict(start, stamp=999), dict(start, stamp=7001),
                        dict(stop, code=0), dict(stop, at=100000), dict(stop, stamp=105001),
                        dict(stop, stamp=6999), dict(stop, pid=86)):
            rows, counts = check([invalid])
            self.assertEqual((counts["rejected"], rows[0]["start_ms"], rows[0]["stop_ms"]), (1, None, None))
        rows, counts = check([start, start, stop])
        self.assertEqual((counts["repeated"], counts["rejected"], rows[0]["start_ms"]), (1, 2, None))
        rows, counts = check([start], [target, dict(target, created_ft=220000, exited_ft=320000)])
        self.assertEqual((counts["ambiguous"], counts["rejected"]), (1, 1))
        self.assertTrue(all(item["start_ms"] is None for item in rows))

    def test_kernel_notification_totals_keep_preexisting_out_of_launch_denominators(self):
        import audit
        rows = [dict(scenario="preexisting", bucket="1000-10000", start_ms=None, stop_ms=52, lifetime_ms=1400),
                dict(scenario="restart", bucket="10-100", start_ms=15, stop_ms=31, lifetime_ms=12),
                dict(scenario="restart", bucket="10-100", start_ms=3, stop_ms=None, lifetime_ms=31)]
        summary = audit.notification_summary(rows)
        active = summary["after_open"]
        self.assertEqual((active["n"], active["start"], active["stop"], active["late"]), (2, 2, 1, 1))
        self.assertEqual((active["start_p50"], active["start_p95"], active["stop_p95"]), (9, 15, 31))
        self.assertEqual(summary["total"]["stop"], 2)
        self.assertEqual(summary["buckets"]["10-100"], summary["scenarios"]["restart"])
        self.assertIsNone(summary["buckets"]["<10"]["start_p50"])

    def test_trace_accounting_never_counts_markers_or_snapshots_as_target_events(self):
        import audit
        foot = dict(callbacks=14, markers=1, marker_rc=0, provider_records=12, delivered=10, lost=2,
                    decode_errors=1, buffers_lost=0, buffers_written=3, allocated=64, buffer_kb=128)
        events = [dict(op="sample"), dict(op="wait"), dict(op="start"), dict(op="stop")]
        series = [("mixWide", foot, events), ("mixWide", dict(foot, marker_rc=5, markers=0), [])]
        summary = audit.trace_counts(series)
        self.assertEqual((summary["callbacks"], summary["delivered"], summary["markers"]), (28, 20, 1))
        self.assertEqual((summary["marker_attempts"], summary["marker_ok"], summary["provider_records"]),
                         (2, 1, 24))
        self.assertEqual((summary["starts"], summary["stops"], summary["lost"], summary["decode_errors"]),
                         (1, 1, 4, 2))
        old = dict(foot)
        for key in ("markers", "marker_rc", "callbacks", "provider_records"):
            del old[key]
        legacy = audit.trace_counts([("etw100", old, [])])
        self.assertIsNone(legacy["callbacks"])
        self.assertIsNone(legacy["provider_records"])
        self.assertEqual(legacy["marker_attempts"], 0)
        classic = audit.trace_counts([("kernel100", dict(foot, markers=0), [dict(op="kstart")])])
        self.assertEqual((classic["marker_attempts"], classic["starts"], classic["stops"]), (0, 1, 0))

    def test_diagnostic_unavailability_is_reported_and_cannot_replace_a_matrix_trial(self):
        import audit
        denied = dict(op="blocked", rc=5, elevated=0, stage="start", stop_rc=0)
        log = dict(blocked=True, open=denied)
        probe = dict(case="permission", rc=5, blocked=True, mode="kernel100")
        self.assertTrue(audit.probe_result(probe, log, True, True)["blocked"])
        for bad in (dict(probe, blocked=False), dict(probe, rc=0), dict(probe, case="matrix")):
            with self.assertRaises(ValueError):
                audit.probe_result(bad, log, True, True)
        check = dict(probe, case="check")
        with self.assertRaises(ValueError):
            audit.probe_result(check, log, True, True)
        log["open"]["elevated"] = 1
        result = audit.probe_result(check, log, True, True)
        self.assertEqual((result["elevated"], result["case"], result["rc"]), (1, "check", 5))
        with self.assertRaises(ValueError):
            audit.probe_result(check, log, True, False)

    def test_trace_appendix_separates_session_scoped_counters_from_filtered_targets(self):
        import tables
        for name in ("etwWide", "etwWide100", "mixWide", "kernel100"):
            self.assertIn(name, tables.MODES)
        entry = dict(rounds=2, marker_attempts=2, marker_ok=1, markers=1, callbacks=121,
                     provider_records=118, delivered=108, starts=6, stops=8, lost=49, buffers_lost=0,
                     decode_errors=1, path="private-path", buffers_written=6)
        legacy = dict(entry, marker_attempts=0, markers=None, callbacks=None, provider_records=None)
        data = dict(traces=dict(matrix=dict(mixWide=entry, etw=legacy)), notifications={})
        text = "\n".join(tables.trace_tables(data))
        self.assertIn("mixWide | 2 | 1 / 1 / 2 | 121 | 118 | 108 | 6 / 8 | 49 | 0 | 1 |", text)
        self.assertIn("etw | 2 | — | — | — | 108", text)
        self.assertNotIn("private", text)

    def test_notification_appendix_does_not_publish_a_pid_or_invent_identity_accuracy(self):
        import audit
        import tables
        rows = [dict(scenario="restart", bucket="10-100", start_ms=15, stop_ms=31,
                     lifetime_ms=12, pid=123456789)]
        summary = audit.notification_summary(rows)
        summary["counts"] = dict(received=2, rejected=0, ambiguous=0, repeated=0)
        text = "\n".join(tables.notification_tables({"matrix": {"kernel100": summary}}))
        self.assertIn("10–100 ms | 1 | 1/1 (100.0%) | 1/1 (100.0%) | 15.00 / 15.00 | 31.00 / 31.00 | 1 |", text)
        self.assertIn("100 ms–1 s | 0 | — | — |", text)
        self.assertIn("快速重启", text)
        self.assertNotIn("123456789", text)
        self.assertNotIn("正确率", text)

    def test_cost_requires_consistent_raw_rss_cpu_and_writes_and_a_quiet_baseline(self):
        import audit
        candidate = dict(cpu_ms=12.5, rss_bytes=70, peak_bytes=90, samples=3, write_bytes=190)
        cost = dict(cpu_ms=30, write_bytes=400, rss_bytes=95, peak_bytes=120,
                    workload_cpu_ms=17.5, workload_write_bytes=210, candidate=candidate,
                    samples=[[10, 70, 55, 76], [20, 120, 66, 90]])
        close = dict(cpu_ft=125000, resident=70, peak=90, rss_samples=3, write_bytes=140)
        truth = [dict(cpu_ms=15, written=10)]
        audit.validate_cost(cost, truth, close, 190, 50)
        for change in (dict(cpu_ms=17.5), dict(write_bytes=210), dict(peak_bytes=119),
                       dict(rss_bytes=120), dict(candidate=dict(candidate, samples=4))):
            with self.assertRaises(ValueError):
                audit.validate_cost({**cost, **change}, truth, close, 190, 50)
        with self.assertRaises(ValueError):
            audit.validate_cost(cost, truth, close, 190, 49)
        with self.assertRaises(ValueError):
            audit.validate_cost(cost, truth)
        base = dict(cost, candidate=None, write_bytes=210, cpu_ms=17.5,
                    samples=[[10, 70, 0, 0], [20, 120, 0, 0]])
        audit.validate_cost(base, truth)
        with self.assertRaises(ValueError):
            audit.validate_cost(base, [dict(cpu_ms=20, written=10)])

    def test_controller_timeline_cannot_claim_creation_before_request_or_exit_after_wait(self):
        from score import compare
        event = dict(pid=8, born=41)
        export = query([dict(op="open", at=5), dict(event, op="sample", at=45),
                        dict(event, op="wait", at=92, end=85, code=0), dict(op="close", at=100)])
        item = dict(scenario="live", launched=True, pid=8, created_ft=41, final_created_ft=41,
                    request_ft=30, returned_ft=43, ready_ft=48, waited_ft=89,
                    exited_ft=85, code=0, requested_code=0, challenge=7, response=7)
        self.assertTrue(compare([item], export)["complete"])
        # A cached reply can be read after a fast child exited.
        self.assertTrue(compare([dict(item, ready_ft=87)], export)["complete"])
        for edit in (dict(request_ft=42), dict(returned_ft=40), dict(ready_ft=42),
                     dict(waited_ft=81), dict(waited_ft=None)):
            output = compare([dict(item, **edit)], export)
            self.assertEqual(output["total"]["no_truth"], 1)
            self.assertFalse(output["complete"])

    def test_unlinked_count_cannot_be_cleared_while_unassigned_notifications_remain(self):
        from score import compare
        truth = [dict(scenario="one", pid=1, created_ft=20, exited_ft=50, code=0)]
        out = query([dict(op="open", at=1), dict(op="sample", at=25, pid=1, born=20),
                     dict(op="kstart", at=32, pid=2, stamp=14),
                     dict(op="wait", at=60, pid=1, born=20, end=50, code=0), dict(op="close", at=100)])
        self.assertFalse(compare(truth, out)["complete"])
        out["unlinked"] = 0
        with self.assertRaisesRegex(ValueError, "unlinked"):
            compare(truth, out)

    def test_diagnostic_trials_are_visible_but_kept_out_of_the_main_schedule(self):
        import audit
        import tables
        entries = [dict(status="missing", scenario="preexisting", bucket="1000-10000"),
                   dict(status="missing", scenario="check", bucket="100-1000")]
        data = dict(matrix={}, gap={}, costs={}, check={"etwProbe": audit.summarize(entries)})
        text = tables.render(data)
        self.assertIn("## 独立诊断窗口", text)
        self.assertIn("| etwProbe | 诊断目标 | 1 |", text)
        self.assertIn("| etwProbe | 先有服务 | 1 |", text)
        self.assertNotIn("etwProbe", text.split("## 独立诊断窗口")[0])

    def test_last_positive_delivery_is_not_liveness_even_if_first_was_on_time(self):
        import audit
        truth = [dict(pid=p, created_ft=1000, exited_ft=3000, code=0) for p in (1, 2, 3, 4)]
        events = [dict(op="open", at=500),
                  dict(op="sample", pid=1, born=1000, at=2000),
                  dict(op="wait", pid=1, born=1000, at=3050, end=3000, code=0),
                  dict(op="sample", pid=1, born=1000, at=4000),
                  dict(op="sample", pid=2, born=1000, at=8000),
                  dict(op="sample", pid=3, born=1000, at=2900),
                  dict(op="stop", pid=4, born=1000, at=3200, end=3000, code=0),
                  dict(op="close", at=9000)]
        export = query(events)
        rows = audit.last_observations(truth, export["instances"])
        info = audit.last_summary(rows)
        self.assertEqual((info["observed"], info["first_late"], info["last_late"]), (3, 1, 2))
        self.assertEqual((info["p50"], info["p95"], info["max"], info["already_exited"]), (0.3, 0.5, 0.5, 1))
        self.assertIsNone(audit.last_summary([])["max"])
        self.assertEqual(audit.last_observations([dict(truth[0], created_ft=900)], export["instances"]), [])

    def test_last_delivery_appendix_excludes_exit_only_evidence_and_empty_denominators(self):
        import tables
        import audit
        d = {"timer10": audit.last_summary([dict(first_late=False, delta=1.25, already_exited=False),
                                            dict(first_late=False, delta=-2, already_exited=False)]),
             "etw": audit.last_summary([])}
        text = "\n".join(tables.last_table(d))
        self.assertIn("| timer10 | 2 | 0 | 1/2 (50.0%) | 1.25 / 1.25 / 1.25 | 0 |", text)
        self.assertIn("| etw | 0 | 0 | — | — | 0 |", text)

    def test_real_event_timestamp_offsets_are_signed_and_distinct_from_delivery_latency(self):
        import audit
        target = dict(request_ft=500, created_ft=1000, ready_ft=1600, exited_ft=111000,
                      waited_ft=112500, scenario="check", code=7, pid=12)
        signals = [dict(pid=12, op="kstart", at=11000, stamp=1200),
                   dict(pid=12, op="kstop", at=161000, stamp=110900, code=7)]
        rows, counts = audit.signal_checks([target], signals)
        info = audit.notification_summary(rows)["after_open"]
        self.assertEqual((info["start_p50"], info["stop_p50"]), (1, 5))
        self.assertEqual((info["start_offset_p50"], info["stop_offset_p50"]), (0.02, -0.01))
        self.assertEqual((info["start_exact"], info["stop_exact"]), (0, 0))
        signals[0]["stamp"] = 1000
        rows, _ = audit.signal_checks([target], signals[:1])
        info = audit.notification_summary(rows)["total"]
        self.assertEqual((info["start_exact"], info["start_offset_p95"]), (1, 0))
        self.assertIsNone(info["stop_offset_p95"])

    def test_notifications_show_exact_timestamp_counts_even_when_delivery_covers_every_target(self):
        import tables
        import audit
        info = audit.notification_summary([dict(scenario="restart", bucket="10-100", start_ms=100,
                                                stop_ms=130, lifetime_ms=42,
                                                start_offset_ms=0.0412, stop_offset_ms=-0.0724)])
        info["counts"] = dict(received=2, rejected=0, ambiguous=0, repeated=0)
        rendered = "\n".join(tables.notification_tables({"matrix": {"kernel100": info}}))
        self.assertIn("| 启动 | 0/1 (0.0%) | +0.0412 | +0.0412 |", rendered)
        self.assertIn("| 停止 | 0/1 (0.0%) | -0.0724 | -0.0724 |", rendered)

    def test_hybrid_schedule_balances_paired_loads_and_bounds_privileged_sessions(self):
        from hybrid import schedule
        jobs = schedule(6)
        for case, count in (("matrix",6), ("boundary",4), ("gap",1)):
            block = [x for x in jobs if x["case"] == case]
            self.assertEqual(len(block), count)
            for j in block:
                self.assertEqual(set(j["modes"]), {"timer10","timer5","kernelMix10","kernelMix25","kernelMix100"}
                                 | (set() if case == "gap" else {"baseline"}))
            self.assertEqual(len({j["modes"][0] for j in block}), count)
        self.assertEqual(sum(m.startswith("kernel") for x in jobs for m in x["modes"]),33)
        with self.assertRaises(ValueError):
            schedule(7)

    def test_hybrid_counts_incremental_hints_only_for_real_snapshot_misses(self):
        import hybrid_review as review
        truth = [dict(pid=p, created_ft=2000, exited_ft=502000, code=7, scenario="mixed",
                      request_ft=1, ready_ft=10000, waited_ft=510000) for p in (1, 2, 3)]
        signals = [dict(op="kstart", pid=p, stamp=2300, at=1502000) for p in (1, 2)]
        signals += [dict(op="kstop", pid=p, stamp=502300, at=1512000, code=7) for p in (1, 2)]
        details = [dict(status="correct", start=True, exit=True, discovery_ms=4,
                        exit_delay_ms=6, lifetime_ms=50, scenario="mixed", bucket="10-100"),
                   dict(status="unknown", lifetime_ms=50, scenario="mixed", bucket="10-100"),
                   dict(status="missing", lifetime_ms=50, scenario="mixed", bucket="10-100")]
        rows, counts = review.annotate(truth, details, signals)
        stats = review.summary(rows)
        self.assertEqual((stats["n"],stats["start"],stats["exit"],stats["confirmed"]), (3,1,1,1))
        self.assertEqual((stats["notice"],stats["notice_exit"],stats["extra"],stats["extra_pair"]), (2,2,1,1))
        self.assertEqual((stats["before"],stats["extra_live"],stats["seen_either"]), (1,0,2))
        self.assertEqual((stats["extra_p95"],stats["notice_p95"]), (150,150))
        self.assertEqual((stats["unknown"],stats["missing"],stats["wrong"]), (1,1,0))
        self.assertEqual(counts["rejected"],0)
        bad = signals + [signals[1]]
        rows, counts = review.annotate(truth,details,bad)
        self.assertEqual(review.summary(rows)["extra"],0)
        self.assertEqual(counts["repeated"],1)

    def test_same_window_replay_detects_pid_only_promotion(self):
        from hybrid_review import verify_layers
        events = [dict(op="open", at=5), dict(op="sample", at=15, pid=7, born=10),
                  dict(op="wait", pid=7, born=10, end=18, at=20, code=7),
                  dict(op="kstart", pid=7, stamp=11, at=25),
                  dict(op="kstop", pid=7, stamp=19, at=27, code=7),
                  dict(op="kstart", pid=8, stamp=23, at=28), dict(op="close", at=50)]
        v = query(events)
        self.assertEqual(verify_layers(events, v), 3)
        v["instances"].append(dict(pid=8, created_ft=23))
        with self.assertRaisesRegex(ValueError, "snapshot"):
            verify_layers(events,v)

    def test_hybrid_cost_is_paired_by_seed(self):
        from hybrid_review import paired
        def sample(seed, cpu):
            return dict(seed=seed, cost=dict(cpu_ms=cpu+10,write_bytes=3,elapsed_ms=100,
                        candidate=dict(cpu_ms=cpu,write_bytes=1,rss_bytes=2,peak_bytes=3)))
        left = [sample(1, 3), sample(2, 100), sample(3, 200)]
        right = [sample(3, 120), sample(1, 8), sample(2, 99)]
        self.assertEqual(paired(left, right)["observer_cpu_ms"], dict(low=-5, mid=1, high=80))
        with self.assertRaisesRegex(ValueError, "seed"):
            paired(left, right[1:]+right[1:2])

    def test_hybrid_rejects_missing_or_reordered_control(self):
        from hybrid_review import validate_schedule
        plan = [dict(case="matrix", seed=12300, modes=["timer10","kernelMix10","baseline","kernelMix25","timer5","kernelMix100"])]
        plan += [dict(plan[0], case="boundary"),
                 dict(case="gap",seed=12300,modes=[m for m in plan[0]["modes"] if m!="baseline"])]
        trials = [dict(mode=m,case="permission",seed=0) for m in plan[0]["modes"] if m.startswith("kernel")]
        trials += [dict(mode=m,case=p["case"],seed=p["seed"]) for p in plan for m in p["modes"]]
        validate_schedule(1,plan,trials)
        plan[1]["modes"] = plan[1]["modes"][1:]
        del trials[9]
        with self.assertRaisesRegex(ValueError,"schedule"):
            validate_schedule(1,plan,trials)

    def test_hybrid_summary_preserves_preexisting_and_empty_buckets(self):
        from hybrid_review import cohort
        def row(name):
            return dict(status="missing",bucket="10-100",scenario=name,notice_ms=None,notice_exit_ms=None)
        r = cohort([row("preexisting"), row("restart")])
        self.assertEqual(r["total"]["n"],1)
        self.assertEqual(r["scenarios"]["preexisting"]["n"],1)
        self.assertEqual(r["buckets"]["10000+"]["n"],0)
        self.assertIsNone(r["buckets"]["10000+"]["p95"])

    def test_reject_unfinished_hybrid_batches(self):
        from hybrid_review import check_index
        for index in [dict(finished=False), dict(finished=True, hybrid=True, enhanced=True, helper_exit=1)]:
            with self.assertRaisesRegex(ValueError, "unfinished"):
                check_index(index)

    def test_hybrid_event_stamp_is_not_creation(self):
        from hybrid_review import annotate, summary
        t = dict(pid=1, created_ft=2000, exited_ft=502000, code=7, scenario="mixed",
                 request_ft=1, ready_ft=10000, waited_ft=510000)
        d = dict(status="unknown", lifetime_ms=50, scenario="mixed", bucket="10-100")
        signal = dict(op="kstart", pid=1, stamp=2300, at=1502000)
        r = summary(annotate([t],[d],[signal])[0])
        self.assertEqual((r["stamp_equal"],r["offset_p50"],r["start"]),(0,0.03,0))

    def test_public_hybrid_tables_use_counts_only(self):
        from hybrid_tables import capture, hints
        from hybrid_review import summary
        r = summary([])
        r.update(pid=9999999, raw="PRIVATE")
        self.assertNotIn("PRIVATE", str(capture(r)) + str(hints(r)))
        self.assertNotIn("9999999", str(capture(r)))
        self.assertIn("—", capture(r))
        self.assertNotIn("0/0", str(capture(r)))

    def test_actionable_discovery_requires_strictly_before_exit(self):
        from hybrid_review import summary
        d = dict(status="correct", start=True, exit=True, lifetime_ms=6, discovery_ms=6,
                 exit_delay_ms=10, notice_ms=None, notice_exit_ms=None)
        s = summary([d,dict(d,discovery_ms=5.9),dict(d,lifetime_ms=15,discovery_ms=11)])
        self.assertEqual((s["within10_live"],s["before"],s["late"]), (1,2,1))

    def test_recompute_detects_a_missing_exit_even_after_score_is_rewritten(self):
        from audit import crosscheck
        events = [dict(op="open", at=10), dict(op="sample", pid=7, born=45, at=50),
                  dict(op="sample", pid=7, born=45, at=55),
                  dict(op="wait", pid=7, born=45, at=85, end=75, code=0),
                  dict(op="close", at=90)]
        observed = query(events)
        crosscheck(events, observed)
        observed["instances"][0].update(exit_ft=None, exit_seen_ft=None, exit_code=None)
        with self.assertRaisesRegex(ValueError, "exit"):
            crosscheck(events, observed)
        observed["instances"].clear()
        with self.assertRaisesRegex(ValueError, "instance"):
            crosscheck(events, observed)

    def test_discovers_early_and_late_delivery_and_empty_buckets(self):
        from audit import metrics
        details = [
            dict(status="correct", lifetime_ms=10, discovery_ms=35, exit_delay_ms=80,
                 start=True, exit=True, event=True),
            dict(status="correct", lifetime_ms=20, discovery_ms=5, exit_delay_ms=None,
                 start=True, exit=False, event=False),
            dict(status="missing", lifetime_ms=30),
            dict(status="wrong", lifetime_ms=40)]
        m = metrics(details)
        self.assertEqual((m["n"], m["start"], m["exit"], m["late"], m["events"]), (4, 2, 1, 1, 1))
        self.assertEqual((m["p50"], m["p95"], m["exit_p50"]), (20, 35, 80))
        self.assertEqual((m["correct"], m["confirmed"], m["wrong"]), (2, 3, 1))
        self.assertIsNone(metrics([])["p95"])

    def test_launch_latency_is_measured_to_the_fixture_reply_excluding_preexisting(self):
        from audit import launch_summary
        jobs = [[dict(scenario="preexisting", request_ft=100, ready_ft=10000000),
                 dict(scenario="restart", request_ft=500, ready_ft=5500),
                 dict(scenario="mixed", request_ft=10000, ready_ft=35000)],
                [dict(scenario="long", request_ft=22000, ready_ft=42000)]]
        self.assertEqual(launch_summary(jobs), dict(launch_n=3, launch_p50_ms=2, launch_p95_ms=2.5))
        with self.assertRaises(ValueError):
            launch_summary([[dict(scenario="bad", request_ft=1000, ready_ft=2)]])

    def test_audit_rejects_different_fixtures_and_unpaired_or_repeated_seeds(self):
        from audit import validate_pairs
        a = dict(seed=10, mode="baseline", sha256={"g1-02\\.local\\target.exe": "a" * 64})
        b = dict(a, seed=11)
        x, y = dict(a, mode="poll25"), dict(b, mode="poll25")
        validate_pairs({"baseline-main": [a, b], "poll25": [y, x]})
        for runs in ([y, y, x], [x], [x, dict(y, sha256={"g1-02\\.local\\target.exe": "b"*64})]):
            with self.assertRaises(ValueError):
                validate_pairs({"baseline-main": [a, b], "poll25": runs})

    def test_public_cost_table_converts_units_and_excludes_private_metadata(self):
        from tables import cost_tables
        base = dict(rounds=6, elapsed_ms=12100, cpu_ms=395, write_bytes=1024, group_rss=33554432,
                    group_peak=50331648, launch_p50_ms=17.123, launch_p95_ms=19.9999, extensions=0)
        item = dict(base, candidate_cpu=105.5, cpu_percent=0.027, candidate_write=3000,
                    rss_bytes=6291456, peak_bytes=7077888, cpu_delta_ms=97, write_delta=2800,
                    wall_delta_ms=25, ready_ms=15, query_ms=60, trace_pool_kib=0,
                    interval_mean_ms=15.67, interval_p95_ms=16.2, path="private-fixture")
        public = "\n".join(cost_tables({"baseline-lite": base, "lite10": item, "private-route": item}))
        self.assertIn("17.12 / 20.00", public)
        self.assertIn("6.00 / 6.75", public)
        self.assertIn("15.67 / 16.20", public)
        self.assertNotIn("private", public)

    def test_short_lived_summary_never_pools_service_or_unpaired_seeds(self):
        from audit import transient_summary

        def trial(mode, seed):
            log = dict(mode=mode, case="transient", seed=seed,
                       sha256={"g1-02\\.local\\target.exe": "a" * 64})
            details = [dict(scenario="preexisting", lifetime_ms=250, status="missing")]
            details += [dict(scenario="transient", lifetime_ms=13 + seed, status="missing")] * 24
            return log, [], details

        pair = [trial("lite10", 1), trial("lite25", 1)]
        result = transient_summary(pair)
        self.assertEqual(result["lite25"]["metrics"]["n"], 24)
        self.assertEqual(result["lite10"]["max_ms"], 14)
        for incomplete in (pair[:1], [pair[0], trial("lite25", 2)], pair * 2):
            with self.assertRaises(ValueError):
                transient_summary(incomplete)

    def test_real_reuse_audit_checks_pid_slices_against_each_original_handle(self):
        from audit import reuse_summary
        pair = [dict(pid=41, created_ft=born, exited_ft=end, code=code)
                for born, end, code in [(12, 21, 7), (54, 80, 0)]]
        events = [dict(op="open", at=10), dict(op="sample", at=13, pid=41, born=12),
                  dict(op="wait", at=23, pid=41, born=12, end=21, code=7),
                  dict(op="sample", at=60, pid=41, born=54),
                  dict(op="wait", at=83, pid=41, born=54, end=80, code=0),
                  dict(op="close", at=90)]
        with tempfile.TemporaryDirectory() as tmp:
            stream = Path(tmp) / "stream.jsonl"
            stream.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
            self.assertIsNone(reuse_summary(pair[:1], stream))
            summary = reuse_summary(pair, stream)
            self.assertEqual(summary["slice_counts"], [2, 1, 1])
            self.assertTrue(summary["verified"])
            pair[0]["code"] = 0
            self.assertFalse(reuse_summary(pair, stream)["verified"])

    def test_windowless_summary_counts_true_buckets_even_if_the_shorter_job_lives_longer(self):
        from audit import boundary_summary

        def trial(mode):
            log = dict(mode=mode, case="boundary", seed=12, fixture="target-windowless.exe",
                       sha256={"g1-02\\.local\\target-windowless.exe": "a" * 64})
            details = [dict(scenario="preexisting", lifetime_ms=250, status="missing")]
            details += [dict(scenario="immediate", lifetime_ms=11, bucket="10-100", status="missing")] * 24
            details += [dict(scenario="brief", lifetime_ms=9, bucket="<10", status="missing")] * 24
            return log, [], details

        pair = [trial("lite10"), trial("lite25")]
        result = boundary_summary(pair)
        self.assertEqual(result["lite10"]["buckets"]["<10"]["n"], 24)
        self.assertEqual(result["lite25"]["total"]["n"], 48)
        self.assertEqual(result["lite10"]["buckets"]["10-100"]["min_ms"], 11)
        self.assertIsNone(result["lite25"]["buckets"]["10000+"]["min_ms"])
        self.assertEqual(boundary_summary([trial("timer10"), trial("timer5")])["timer5"]["total"]["n"], 48)
        with self.assertRaises(ValueError):
            boundary_summary([trial("lite25"), trial("timer5")])
        pair[0][2].reverse()
        with self.assertRaises(ValueError):
            boundary_summary(pair)

    def test_saved_file_hashes_detect_changes_even_before_rescoring(self):
        import hashlib
        import shutil
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copyfile(ROOT / "audit.py", root / "audit.py")
            (root / "evidence").mkdir()
            stream = root / "evidence" / "stream.jsonl"
            stream.write_bytes(b"initial")
            name = "audit-123456abcdef.json"
            audit = root / "evidence" / name
            sha = hashlib.sha256(stream.read_bytes()).hexdigest()
            audit.write_text(json.dumps({"hashes": {"stream.jsonl": sha}}))
            cmd = [sys.executable, "-IBS", "audit.py", "--verify", name]
            good = subprocess.run(cmd, cwd=root, capture_output=True)
            self.assertEqual(good.returncode, 0, good.stderr)
            self.assertEqual(json.loads(good.stdout)["verified_files"], 1)
            stream.write_bytes(b"altered")
            self.assertNotEqual(subprocess.run(cmd, cwd=root, capture_output=True).returncode, 0)
            audit.write_text(json.dumps({"hashes": {}}))
            self.assertNotEqual(subprocess.run(cmd, cwd=root, capture_output=True).returncode, 0)

    def test_public_cadence_uses_only_repeated_snapshots_of_the_same_instance(self):
        from audit import sample_intervals
        events = [dict(op="sample", pid=1, born=5, at=100_000),
                  dict(op="start", pid=1, born=5, at=130_000),
                  dict(op="sample", pid=2, born=9, at=180_000),
                  dict(op="sample", pid=1, born=5, at=350_000),
                  dict(op="sample", pid=1, born=455_000, at=510_000)]
        self.assertEqual(sample_intervals(events), [25])


if __name__ == "__main__":
    unittest.main()
