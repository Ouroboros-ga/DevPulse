"""Candidate history adapter. Only consumes the observer's public stream."""
import argparse
import json
from pathlib import Path


def intervals(events, end):
    paused = None
    gaps = []
    for event in events:
        op = event["op"]
        if op == "pause":
            if paused is not None:
                raise ValueError("already paused")
            paused = event["at"]
        elif op == "resume":
            if paused is None:
                raise ValueError("missing pause")
            gaps.append(dict(reason="pause", begin_ft=paused, end_ft=event["at"]))
            paused = None
        elif op == "loss":
            gaps.append(dict(reason="loss", begin_ft=event["since"], end_ft=event["at"],
                             count=event["count"]))
    if paused is not None:
        gaps.append(dict(reason="pause", begin_ft=paused, end_ft=end))
    return gaps


def history(events, since_ft=None, until_ft=None, pids=None):
    if not events or events[0]["op"] != "open" or events[-1]["op"] != "close":
        raise ValueError("incomplete observation")
    if any(e["op"] not in ("sample", "start", "stop", "wait", "pause", "resume", "loss", "kstart", "kstop")
           or not events[0]["at"] <= e["at"] <= events[-1]["at"] for e in events[1:-1]):
        raise ValueError("invalid event")
    start = max(events[0]["at"], since_ft or 0)
    end = events[-1]["at"] if until_ft is None else min(events[-1]["at"], until_ft)
    if end <= start:
        raise ValueError("no observation window")
    close = events[-1]
    ordered = sorted(events, key=lambda e: e["at"])
    # Integrity metadata describes the recording even when we query only a
    # slice. Instance evidence is strictly limited to delivery within that slice.
    gaps = intervals(ordered, close["at"])
    if any(close.get(k) for k in ("lost", "buffers_lost", "decode_errors")):
        # Final counters cannot localize the missing records more precisely.
        gaps.append(dict(reason="loss", begin_ft=start, end_ft=end, count=close.get("lost", 0),
                         buffers_lost=close.get("buffers_lost", 0),
                         decode_errors=close.get("decode_errors", 0)))
    selected = set(pids or ())

    def inside(t, reason=None):
        return any(g["begin_ft"] <= t < g["end_ft"] and reason in (None, g["reason"])
                   for g in gaps)

    unlinked = 0
    signals = []
    rows = {}
    for event in ordered:
        op = event["op"]
        if op in ("kstart", "kstop") and start <= event["at"] < end:
            if selected and event["pid"] not in selected:
                continue
            if inside(event["at"], "pause") or inside(event["stamp"], "pause"):
                continue
            # Classic process events have an event timestamp, not a verified
            # process creation time. Expose the delivery without joining on PID.
            signal = {k: event[k] for k in ("op", "at", "stamp", "pid")}
            if op == "kstop":
                signal["code"] = event["code"]
            signals.append(signal)
            unlinked += 1
            continue
        if op not in ("start", "stop", "sample", "wait") or not start <= event["at"] < end:
            continue
        pid, born, at = event["pid"], event["born"], event["at"]
        if selected and pid not in selected:
            continue
        if not pid or not born:
            unlinked += 1
            continue
        moment = born if op == "start" else event.get("end", at)
        if inside(at, "pause") or inside(moment, "pause"):
            continue
        row = rows.setdefault((pid, born), dict(
            pid=pid, created_ft=born, first_ft=None, last_ft=None, start_event=False,
            verdict="confirmed",
            exit_ft=None, exit_seen_ft=None, exit_code=None,
            origin="preexisting" if born < start else "gap" if inside(born) else "in_window"))
        if op in ("start", "sample"):
            row["first_ft"] = row["first_ft"] or at
            row["last_ft"] = at
            row["start_event"] |= op == "start"
        elif row["verdict"] == "unknown":
            continue
        elif row["exit_ft"] is None:
            row.update(exit_ft=event["end"], exit_seen_ft=at, exit_code=event["code"])
        elif (row["exit_ft"], row["exit_code"]) != (event["end"], event["code"]):
            row.update(verdict="unknown", exit_ft=None, exit_seen_ft=None, exit_code=None)
    clipped = [dict(g, begin_ft=max(start, g["begin_ft"]), end_ft=min(end, g["end_ft"]))
               for g in gaps if g["end_ft"] > start and g["begin_ft"] < end]
    response = dict(begin_ft=start, end_ft=end, instances=list(rows.values()), gaps=clipped,
                    unlinked=unlinked)
    if signals:
        response["signals"] = signals
    return response


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stream", type=Path)
    parser.add_argument("--pid", type=int, action="append")
    parser.add_argument("--since-ft", type=int)
    parser.add_argument("--until-ft", type=int)
    args = parser.parse_args()
    try:
        stream = [json.loads(line) for line in args.stream.read_bytes().splitlines()]
        print(json.dumps(history(stream, args.since_ft, args.until_ft, args.pid)))
    except (ValueError, KeyError, IndexError, TypeError, OSError):
        print(json.dumps(dict(error="invalid observation stream")))
        raise SystemExit(2)
