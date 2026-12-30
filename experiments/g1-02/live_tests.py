"""Verify the actual Windows commands via their public output."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
BIN = HERE / ".local"


def observe(mode):
    import secrets
    import shutil
    import tempfile
    import time
    token = secrets.token_hex(5)[:9]
    with tempfile.TemporaryDirectory(dir=BIN) as root:
        exe = Path(root) / f"dp{token}.exe"
        shutil.copyfile(BIN / "target.exe", exe)
        with subprocess.Popen([str(BIN / "observer.exe"), mode, token], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, cwd=root) as watcher:
            ready = json.loads(watcher.stdout.readline())
            if ready["op"] != "open":
                raise AssertionError(ready)
            target = subprocess.Popen([str(exe), "320", "7", "92"], stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, cwd=root)
            if target.wait(timeout=4) != 7:
                raise AssertionError("fixture failed")
            time.sleep(0.18)
            data = watcher.communicate(b"X", timeout=5)[0]
            if watcher.returncode:
                raise AssertionError("observer failed")
            return target.pid, [json.loads(line) for line in data.splitlines()]


class Windows(unittest.TestCase):
    def test_etw_probe_distinguishes_denial_from_empty_capture(self):
        trial = subprocess.run([str(BIN / "observer.exe"), "--probe"], capture_output=True)
        result = json.loads(trial.stdout)
        self.assertEqual(result["elevated"], 0)
        self.assertEqual(result["stop_rc"], 0)
        if trial.returncode == 3:
            self.assertIn(result["stage"], ("start", "enable", "open"))
            self.assertGreater(result["rc"], 0)
        else:
            self.assertEqual((trial.returncode, result["rc"], result["stage"]), (0, 0, "ready"))

    def test_fixture_answers_challenge_then_exits_itself_with_requested_status(self):
        import time
        start = time.monotonic()
        child = subprocess.Popen([str(BIN / "target.exe"), "40", "7", "53241"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        with child.stdout:
            self.assertEqual(child.stdout.readline().split(), [str(child.pid).encode(), b"53241"])
        self.assertEqual(child.wait(timeout=5), 7)
        self.assertGreaterEqual(time.monotonic() - start, 0.035)

    def test_poll_finds_only_this_run_without_inventing_an_exit(self):
        pid, messages = observe("poll100")
        unique = {(e["pid"], e["born"]) for e in messages if e["op"] == "sample"}
        self.assertTrue(unique)
        (actual, created), = unique
        self.assertEqual(actual, pid)
        self.assertGreater(created, 0)
        self.assertEqual({e["op"] for e in messages}, {"sample", "close"})

    def test_watch_confirms_real_exit_status_on_original_discovered_object(self):
        pid, messages = observe("watch100")
        stop, = [e for e in messages if e["op"] == "wait"]
        samples = [e["born"] for e in messages if e["op"] == "sample"]
        self.assertIn(stop["born"], samples)
        self.assertEqual((stop["pid"], stop["code"]), (pid, 7))
        self.assertLess(stop["born"], stop["end"])
        self.assertLessEqual(stop["end"], stop["at"])

    def test_observer_acknowledges_blind_interval_before_resuming(self):
        import secrets
        with subprocess.Popen([str(BIN / "observer.exe"), "watch25", secrets.token_hex(5)[:9]],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as observer:
            events = [json.loads(line) for line in observer.communicate(b"PRX", timeout=6)[0].splitlines()]
        self.assertEqual([e["op"] for e in events], ["open", "pause", "resume", "close"])
        self.assertTrue(all(a["at"] <= b["at"] for a, b in zip(events, events[1:])))

    def test_event_modes_explicitly_report_session_or_real_error(self):
        import secrets
        probe = json.loads(subprocess.run([str(BIN / "observer.exe"), "--probe"],
                                          capture_output=True).stdout)
        for mode in ("etw", "mix"):
            with self.subTest(mode=mode):
                trial = subprocess.run([str(BIN / "observer.exe"), mode, secrets.token_hex(5)[:9]],
                                       input=b"X", capture_output=True)
                events = [json.loads(line) for line in trial.stdout.splitlines()]
                if probe["rc"]:
                    self.assertEqual(trial.returncode, 3)
                    self.assertEqual((events[0]["op"], events[0]["stage"], events[0]["rc"]),
                                     ("blocked", probe["stage"], probe["rc"]))
                else:
                    self.assertEqual(trial.returncode, 0)
                    self.assertEqual([event["op"] for event in events], ["open", "close"])
                    self.assertEqual(events[-1]["stop_rc"], 0)

    def test_doctor_checks_a_preexisting_service_and_retains_its_exit(self):
        run = subprocess.run([sys.executable, "-EBS", "run.py", "--doctor"],
                             cwd=HERE, capture_output=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertTrue(result["ready"] and result["clean"])
        self.assertIsNone(result["complete"])
        root = HERE / "evidence" / result["run"]
        target, = json.loads((root / "truth.json").read_bytes())
        self.assertEqual(target["challenge"], target["response"])
        self.assertEqual(target["code"], 0)
        self.assertLess(target["created_ft"], target["exited_ft"])
        self.assertFalse(Path(target["exe"]).exists())

    def test_pause_loses_a_whole_lifetime_and_recovery_never_makes_up_a_stop(self):
        run = subprocess.run([sys.executable, "-EBS", "run.py", "--mode", "watch25", "--case", "gap"],
                             cwd=HERE, capture_output=True)
        self.assertEqual(run.returncode, 0, (run.stderr, run.stdout))
        result = json.loads(run.stdout)
        self.assertTrue(result["ready"] and result["clean"])
        self.assertFalse(result["complete"])
        root = HERE / "evidence" / result["run"]
        actual = json.loads((root / "candidate.json").read_bytes())
        truth = json.loads((root / "truth.json").read_bytes())
        rows = {row["pid"]: row for row in actual["instances"]}
        ids = {t["scenario"]: t["pid"] for t in truth}
        self.assertEqual(len(actual["gaps"]), 1)
        self.assertNotIn(ids["inside_pause"], rows)
        self.assertIsNone(rows[ids["lost_in_pause"]]["exit_ft"])
        self.assertIsNone(rows[ids["outlives"]]["exit_ft"])
        self.assertEqual(rows[ids["born_in_pause"]]["origin"], "gap")
        self.assertEqual(rows[ids["after_resume"]]["exit_code"], 7)
        self.assertIsNotNone(rows[ids["preexisting"]]["exit_ft"])
        self.assertTrue(all(t["exited_ft"] for t in truth))

    def test_paired_load_has_four_actual_buckets_and_costs(self):
        trials = []
        for mode in ("baseline", "watch100"):
            run = subprocess.run([sys.executable, "-EBS", "run.py", "--mode", mode, "--case", "matrix",
                                    "--seed", "13"], cwd=HERE, capture_output=True)
            self.assertEqual(run.returncode, 0, (run.stdout, run.stderr))
            result = json.loads(run.stdout)
            root = HERE / "evidence" / result["run"]
            log = json.loads((root / "run.json").read_bytes())
            truth = json.loads((root / "truth.json").read_bytes())
            trials.append([(t["scenario"], t["sleep_ms"], t["requested_code"]) for t in truth])
            self.assertTrue(log["clean"] and log["ready"])
            self.assertGreater(log["cost"]["peak_bytes"], 0)
            self.assertGreater(log["cost"]["rss_bytes"], 0)
            self.assertGreater(log["cost"]["write_bytes"], 0)
            self.assertGreaterEqual(log["cost"]["cpu_ms"], 0)
            self.assertIs(log["cost"]["candidate"] is None, mode == "baseline")
            if mode != "baseline":
                report = json.loads((root / "score.json").read_bytes())
                self.assertEqual(report["total"]["wrong"], 0)
                for key in ("10-100", "100-1000", "1000-10000", "10000+"):
                    self.assertGreater(report["buckets"][key]["valid_truth"], 0)
        self.assertEqual(trials[0], trials[1])

    def test_observer_reports_own_bounded_measurement(self):
        pid, events = observe("watch100")
        cost = events[-1]
        self.assertGreater(cost["resident"], 0)
        self.assertGreaterEqual(cost["peak"], cost["resident"])
        self.assertGreater(cost["write_bytes"], 0)
        self.assertGreaterEqual(cost["cpu_ft"], 0)
        self.assertGreater(cost["rss_samples"], 1)

    def test_temporary_helper_uses_private_channel_and_exits_after_two_sessions(self):
        import secrets
        from bridge import Bridge
        from run import Observer, trial
        with Bridge(BIN / "observer.exe", consent=False) as bridge:
            results = [trial(route, "gap", bridge=bridge) for route in ("etw", "mix")]
        self.assertEqual(bridge.exit_code, 0)
        for result in results:
            self.assertTrue(result["clean"] and result["ready"], result)
            self.assertEqual(result["open"]["elevated"], 0)
            self.assertFalse(result.get("error"))
            if result.get("blocked"):
                self.assertEqual(result["open"]["rc"], 5)
            else:
                self.assertEqual(result["close"]["stop_rc"], 0)

    def test_cost_separates_group_from_observer_including_export(self):
        from run import trial, EVIDENCE
        result = trial("watch25", "matrix", seed=27)
        self.assertTrue(result["clean"] and not result.get("error"))
        cost = result["cost"]
        raw = (EVIDENCE / result["run"] / "stream.jsonl").read_bytes()
        self.assertEqual(cost["candidate"]["write_bytes"], len(raw))
        self.assertEqual(cost["cpu_ms"], cost["workload_cpu_ms"] + cost["candidate"]["cpu_ms"])
        self.assertEqual(cost["candidate"]["rss_bytes"], result["close"]["resident"])

    def test_batch_retains_denial_and_never_includes_it_in_throughput(self):
        run = subprocess.run([sys.executable, "-EBS", "batch.py", "--permissions"],
                             cwd=HERE, capture_output=True)
        self.assertEqual(run.returncode, 0, (run.stdout, run.stderr))
        public = json.loads(run.stdout.splitlines()[-1])
        data = json.loads((HERE / "evidence" / public["batch"] / "batch.json").read_bytes())
        self.assertEqual({t["mode"] for t in data["trials"]}, {"etw", "etw100", "mix"})
        for t in data["trials"]:
            self.assertTrue(t["clean"])
            if t["blocked"]:
                self.assertIsNone(t["complete"])
                self.assertEqual(t["rc"], 5)
                self.assertFalse((HERE / "evidence" / t["run"] / "score.json").exists())

    def test_overrun_is_measured_through_actual_exit_not_cut_off_at_deadline(self):
        run = subprocess.run([sys.executable, "-EBS", "run.py", "--mode", "watch25", "--case", "check"],
                             cwd=HERE, capture_output=True)
        self.assertEqual(run.returncode, 0, (run.stdout, run.stderr))
        root = HERE / "evidence" / json.loads(run.stdout)["run"]
        log = json.loads((root / "run.json").read_bytes())
        targets = json.loads((root / "truth.json").read_bytes())
        self.assertTrue(log["clean"])
        self.assertGreater(log["extension_ms"], 0)
        self.assertGreater(log["close"]["at"], max(t["exited_ft"] for t in targets))
        self.assertTrue(json.loads((root / "score.json").read_bytes())["complete"])

    def test_buffer_controls_are_real_trace_routes_with_explicit_permission(self):
        import secrets
        for mode in ("etwCommon", "etwCommon64"):
            trial = subprocess.run([str(BIN / "observer.exe"), mode, secrets.token_hex(5)[:9]],
                                   input=b"X", capture_output=True)
            self.assertIn(trial.returncode, (0, 3))
            rows = [json.loads(line) for line in trial.stdout.splitlines()]
            if trial.returncode == 3:
                self.assertEqual(rows[0]["op"], "blocked")
            else:
                self.assertGreater(rows[-1]["allocated"], 0)
                self.assertEqual(rows[-1]["check_rc"], 4201)
                self.assertIn("delivered", rows[-1])

    def test_light_snapshot_with_sequence_guard_confirms_same_fixture_and_code(self):
        if sys.getwindowsversion().build < 26100:
            self.skipTest("SystemBasicProcessInformation not targeted on this build")
        for mode in ("lite10", "lite25", "lite100"):
            actual, rows = observe(mode)
            ended, = [e for e in rows if e["op"] == "wait"]
            self.assertEqual((ended["pid"], ended["code"]), (actual, 7))
            self.assertEqual(rows[-1]["inaccessible"], 0)
            self.assertTrue(all(e["born"] == ended["born"] for e in rows if e["op"] == "sample"))

    def test_continuous_observation_preserves_every_timed_instance_in_one_window(self):
        run = subprocess.run([sys.executable, "-EBS", "run.py", "--mode", "lite25",
                              "--case", "continuity", "--limit", "4"],
                             cwd=HERE, capture_output=True)
        self.assertEqual(run.returncode, 0, (run.stdout, run.stderr))
        result = json.loads(run.stdout)
        root = HERE / "evidence" / result["run"]
        log = json.loads((root / "run.json").read_bytes())
        truth = json.loads((root / "truth.json").read_bytes())
        self.assertTrue(log["clean"])
        self.assertEqual(log["natural_reuse"], len({t["pid"] for t in truth}) < len(truth))
        self.assertTrue(log["natural_reuse"] or len(truth) == 5)
        self.assertTrue(all(a["exited_ft"] <= b["created_ft"] for a, b in zip(truth, truth[1:])))
        self.assertTrue(result["complete"])

    def test_immediate_eof_sample_uses_measured_duration_and_no_forced_exit(self):
        run = subprocess.run([sys.executable, "-EBS", "run.py", "--mode", "lite25",
                              "--case", "transient"], cwd=HERE, capture_output=True)
        self.assertEqual(run.returncode, 0, (run.stdout, run.stderr))
        root = HERE / "evidence" / json.loads(run.stdout)["run"]
        targets = json.loads((root / "truth.json").read_bytes())
        report = json.loads((root / "score.json").read_bytes())
        fleeting = [r for r in report["details"] if r["scenario"] == "transient"]
        self.assertEqual(len(fleeting), 24)
        self.assertTrue(all(t["sleep_ms"] == t["code"] == 0 for t in targets))
        self.assertTrue(all(r["lifetime_ms"] > 0 for r in fleeting))
        self.assertEqual(report["total"]["wrong"], 0)

    def test_timer_routes_provide_confirmed_exit_and_measurable_sample_intervals(self):
        from audit import sample_intervals
        for mode in ("timer10", "timer5"):
            with self.subTest(mode=mode):
                pid, events = observe(mode)
                end, = [e for e in events if e["op"] == "wait"]
                self.assertEqual((end["pid"], end["code"]), (pid, 7))
                self.assertGreater(len(sample_intervals(events)), 0)
                self.assertTrue(all(t > 0 for t in sample_intervals(events)))
                self.assertEqual(events[-1]["inaccessible"], 0)

    def test_recommended_timer_can_track_one_continuous_window(self):
        cmd = [sys.executable, "-EBS", "run.py", "--mode", "timer10", "--case", "continuity"]
        result = subprocess.run([*cmd, "--limit", "2"], cwd=HERE, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(result.stdout)
        self.assertTrue(summary["complete"] and summary["clean"])
        data = json.loads((HERE / "evidence" / summary["run"] / "truth.json").read_bytes())
        self.assertIn(len(data), (2, 3))
        self.assertTrue(all(a["exited_ft"] < b["created_ft"] for a, b in zip(data, data[1:])))

    def test_secondary_trace_profiles_reject_denials_and_expose_delivery_counters(self):
        import secrets
        for mode in ("etwProbe", "etwWide", "etwWide100", "mixWide", "kernel100"):
            with self.subTest(mode=mode):
                trial = subprocess.run([str(BIN / "observer.exe"), mode, secrets.token_hex(5)[:9]],
                                       input=b"X", capture_output=True)
                self.assertIn(trial.returncode, (0, 3))
                events = [json.loads(line) for line in trial.stdout.splitlines()]
                if trial.returncode == 3:
                    self.assertEqual(events[0]["op"], "blocked")
                    self.assertGreater(events[0]["rc"], 0)
                else:
                    self.assertEqual(events[-1]["check_rc"], 4201)
                    self.assertIn("callbacks", events[-1])
                    self.assertIn("provider_records", events[-1])
                    self.assertIn("markers", events[-1])
                    self.assertIn("marker_rc", events[-1])


    def test_kernel_hybrid_modes_use_the_real_session_and_the_limited_channel(self):
        import secrets
        from bridge import Bridge
        from run import Observer
        with Bridge(BIN / "observer.exe", consent=False) as helper:
            for mode in ("kernelMix10", "kernelMix25", "kernelMix100"):
                state = {}
                watcher = Observer(mode, secrets.token_hex(5)[:9], HERE, state, helper)
                opening = state["open"] = watcher.receive("open")
                self.assertEqual(opening["elevated"], 0)
                if opening["op"] == "blocked":
                    self.assertEqual(opening["rc"], 5)
                else:
                    import time
                    time.sleep(0.25)
                    watcher.send(b"X")
                    close = state["close"] = watcher.receive("close")
                    self.assertGreater(close["samples"], 0)
                    self.assertEqual(close["check_rc"], 4201)
                watcher.close()
                self.assertTrue(state["observer"]["released"])
        self.assertEqual(helper.exit_code, 0)

    def test_boundary_baseline_measures_the_same_short_lived_jobs_without_an_observer(self):
        from run import trial
        record = trial("baseline", "boundary", 12300)
        self.assertTrue(record["clean"] and not record.get("error"))
        directory = HERE / "evidence" / record["run"]
        self.assertFalse((directory / "stream.jsonl").exists())
        self.assertIsNone(record["cost"]["candidate"])
        self.assertEqual(len(json.loads((directory / "truth.json").read_bytes())), 49)

    def test_windowless_boundary_trial_retains_every_identity_regardless_of_capture(self):
        result = subprocess.run([sys.executable, "-EBS", "run.py", "--mode", "lite10",
                                 "--case", "boundary", "--seed", "10200"],
                                cwd=HERE, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        root = HERE / "evidence" / json.loads(result.stdout)["run"]
        log = json.loads((root / "run.json").read_bytes())
        truth = json.loads((root / "truth.json").read_bytes())
        self.assertTrue(log["clean"] and log["ready"])
        self.assertEqual(log["fixture"], "target-windowless.exe")
        self.assertIn(r"g1-02\.local\target-windowless.exe", log["sha256"])
        self.assertEqual(len(truth), 49)
        for name in ("immediate", "brief"):
            self.assertEqual(sum(row["scenario"] == name for row in truth), 24)
        self.assertTrue(all(row["response"] == row["challenge"] and row["code"] == 0 for row in truth))
        self.assertTrue(all(a["exited_ft"] <= b["created_ft"] for a, b in zip(truth, truth[1:])))
        self.assertEqual(json.loads((root / "score.json").read_bytes())["total"]["wrong"], 0)


if __name__ == "__main__":
    unittest.main()
