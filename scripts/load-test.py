#!/usr/bin/env python3
"""Load test a Sections deployment as one course's students, through the API.

Each virtual student loads the course page (refresh_state, which every page
load fetches) every few seconds. With --enroll, they also join a section and
leave it again, which is what happens when self-enrollment opens. That moves
students between sections, so use --enroll only on data that will be replaced,
such as production's trial copy before cutover.

Needs an API key for the course (Admin page, API Keys), in SECTIONS_API_KEY.
The key runs each request as a student of the course, by email (docs/api.md).
Every request is also recorded as a use of the key, a small extra write.

Example, from the repository root:

    SECTIONS_API_KEY=... python3 scripts/load-test.py \\
        --url https://sections-272077945922.us-west1.run.app --course 1556877 \\
        --users 100 --duration 120 --enroll
"""
import argparse
import csv
import io
import os
import random
import statistics
import sys
import threading
import time
from collections import defaultdict

import requests


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", required=True, help="the deployment, e.g. https://sections-….run.app")
    parser.add_argument("--course", required=True, help="the course's Canvas ID")
    parser.add_argument("--users", type=int, default=50, help="virtual students at once (default 50)")
    parser.add_argument("--duration", type=int, default=60, help="seconds, after ramping up (default 60)")
    parser.add_argument("--ramp", type=int, default=20, help="seconds to start every user over (default 20)")
    parser.add_argument("--think", type=float, default=2.0,
                        help="average seconds a student waits between requests (default 2)")
    parser.add_argument("--enroll", action="store_true",
                        help="also join and leave sections (changes enrollments: trial data only)")
    parser.add_argument("--hot-sections", type=int, default=3,
                        help="with --enroll, how many sections everyone tries to join (default 3)")
    return parser.parse_args()


class Results:
    """Latency and outcome of every request, by API function."""

    def __init__(self):
        self.lock = threading.Lock()
        self.latency = defaultdict(list)
        self.outcomes = defaultdict(lambda: defaultdict(int))
        self.errors = defaultdict(int)

    def add(self, function, seconds, outcome, error=None):
        with self.lock:
            self.latency[function].append(seconds)
            self.outcomes[function][outcome] += 1
            if error:
                self.errors[f"{function}: {error}"[:200]] += 1


def call(session, base, key, function, email=None, args=None, results=None):
    """Calls an API function as `email` (or the key's owner); returns its data or None."""
    body = {"args": args or {}}
    if email:
        body["email"] = email
    started = time.perf_counter()
    try:
        response = session.post(base + function, json=body, timeout=60,
                                headers={"Authorization": f"Bearer {key}"})
        seconds = time.perf_counter() - started
        if response.status_code != 200:
            outcome, error, data = "error", f"HTTP {response.status_code}", None
        else:
            reply = response.json()
            if reply.get("success"):
                outcome, error, data = "ok", None, reply["data"]
            else:
                # The function refused (say, a full section): a normal answer, not a failure.
                outcome, error, data = "refused", None, None
    except (requests.RequestException, ValueError) as exc:
        seconds = time.perf_counter() - started
        outcome, error, data = "error", type(exc).__name__, None
    if results:
        results.add(function, seconds, outcome, error)
    elif outcome == "error":
        sys.exit(f"{function} failed during setup: {error}. Check --url, --course and the key.")
    return data


def student(base, key, emails, hot, args, deadline, results):
    session = requests.Session()
    while time.time() < deadline:
        email = random.choice(emails)
        call(session, base, key, "refresh_state", email, results=results)
        if args.enroll and hot:
            section = random.choice(hot)
            call(session, base, key, "join_section", email, {"target_section_id": section}, results)
            call(session, base, key, "leave_section", email, {"target_section_id": section}, results)
        # Think time varies, so students don't all arrive in lockstep.
        time.sleep(random.uniform(0, 2 * args.think))


def percentile(values, fraction):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))]


def report(results, elapsed):
    total = sum(len(v) for v in results.latency.values())
    print(f"\n{total} requests in {elapsed:.0f}s: {total / elapsed:.1f} per second\n")
    print(f"{'function':16} {'count':>6} {'ok':>6} {'refused':>7} {'errors':>6}"
          f" {'p50 ms':>7} {'p95 ms':>7} {'p99 ms':>7} {'max ms':>7}")
    for function, values in sorted(results.latency.items()):
        o = results.outcomes[function]
        ms = [v * 1000 for v in values]
        print(f"{function:16} {len(values):6} {o['ok']:6} {o['refused']:7} {o['error']:6}"
              f" {statistics.median(ms):7.0f} {percentile(ms, .95):7.0f}"
              f" {percentile(ms, .99):7.0f} {max(ms):7.0f}")
    if results.errors:
        print("\nErrors:")
        for error, count in sorted(results.errors.items(), key=lambda item: -item[1]):
            print(f"  {count:5}  {error}")


def main():
    args = parse_args()
    key = os.environ.get("SECTIONS_API_KEY") or sys.exit("Set SECTIONS_API_KEY to an API key for the course.")
    base = f"{args.url.rstrip('/')}/offerings/{args.course}/api/sudo/"
    session = requests.Session()

    # Setup, as the key's owner: the course's students and its sections.
    exported = call(session, base, key, "export_students")
    rows = csv.DictReader(io.StringIO(exported["custom"]["students"]))
    emails = [row["Email"] for row in rows]
    if not emails:
        sys.exit("The course has no students to act as.")
    state = call(session, base, key, "refresh_state")
    joinable = [s for s in state.get("sections", []) if s.get("canSelfEnroll")]
    hot = [s["id"] for s in random.sample(joinable, min(args.hot_sections, len(joinable)))]
    print(f"{len(emails)} students, {len(joinable)} self-enroll sections"
          + (f"; joining {hot}" if args.enroll else ""))
    if args.enroll and not hot:
        print("No section allows self-enrollment, so --enroll only loads pages.")

    results = Results()
    started = time.time()
    deadline = started + args.ramp + args.duration
    threads = []
    for i in range(args.users):
        thread = threading.Thread(target=student, daemon=True,
                                  args=(base, key, emails, hot, args, deadline, results))
        thread.start()
        threads.append(thread)
        time.sleep(args.ramp / args.users)
    print(f"{args.users} students started; running until {time.strftime('%H:%M:%S', time.localtime(deadline))}")
    for thread in threads:
        thread.join()
    report(results, time.time() - started)


if __name__ == "__main__":
    main()
