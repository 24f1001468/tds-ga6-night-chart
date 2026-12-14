"""Helpers for the GA6 "The chart without a CSV" agent (runs in GitHub Actions).

Sign-in values come only from the GA6_EMAIL and GA6_QUIZSIGN environment variables (repository
secrets). Nothing here prints them, and the commit step refuses files that contain them.

  python agent/ga6.py mask              print ::add-mask:: lines for encoded forms of the sign-in
  python agent/ga6.py watch [minutes]   poll the status every 20 s; set step output active=true when open
  python agent/ga6.py chart-url         print the chart URL (only ever captured into a variable)
  python agent/ga6.py submit "message"  check report.json, commit + push, submit the permalink, print score
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = "https://exam.sanand.workers.dev"
QID = "q-night-chart-server"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
IST = timezone(timedelta(hours=5, minutes=30))
GA6_END = datetime(2026, 12, 20, 23, 59, tzinfo=IST)
FILES = ["report.json", "extract.txt", "README.md"]


def creds():
    return os.environ["GA6_EMAIL"].strip(), os.environ["GA6_QUIZSIGN"].strip()


def chart_url():
    email, sign = creds()
    return f"{BASE}/questionData?" + urllib.parse.urlencode(
        {"email": email, "quizSign": sign, "questionId": QID})


def secret_forms():
    email, sign = creds()
    forms = {email, sign, urllib.parse.quote(email, safe=""), urllib.parse.quote(sign, safe=""),
             urllib.parse.quote_plus(email), urllib.parse.quote_plus(sign)}
    return [f for f in forms if len(f) >= 6]


def request(path, body=None):
    data = None if body is None else json.dumps(body).encode()
    headers = {"User-Agent": UA, "Cache-Control": "no-store"}
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def status():
    email, sign = creds()
    q = urllib.parse.urlencode({"email": email, "quizSign": sign, "questionId": QID})
    return request("/night-chart-status?" + q)


def set_output(key, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")


def cmd_mask():
    for form in secret_forms() + [chart_url()]:
        print(f"::add-mask::{form}")


def cmd_watch(minutes=50.0, interval=20):
    stop = time.time() + minutes * 60
    auth_fails = 0
    set_output("active", "false")
    while time.time() < stop:
        now = datetime.now(IST)
        if now > GA6_END:
            print("GA6 has closed.")
            return 0
        try:
            s = status()
            auth_fails = 0
            score = s.get("score") or 0
            print(f"{now:%m-%d %H:%M:%S} IST active={s.get('active')} best_score={score} "
                  f"closed_charts={len(s.get('history') or [])}", flush=True)
            if score >= 1:
                print("Full marks already recorded. Nothing to do.")
                return 0
            if s.get("active"):
                set_output("active", "true")
                set_output("deadline", str(s.get("deadline")))
                print(f"CHART OPEN. Deadline: {s.get('deadline')}", flush=True)
                return 0
        except urllib.error.HTTPError as e:
            print(f"{now:%m-%d %H:%M:%S} IST HTTP {e.code}", flush=True)
            if e.code in (401, 403):
                auth_fails += 1
                if auth_fails >= 3:
                    print("::error::GA6 rejected the sign-in or blocked the request (HTTP %d)." % e.code)
                    return 1
        except Exception as e:  # network blip: keep going
            print(f"{now:%m-%d %H:%M:%S} IST error {type(e).__name__}", flush=True)
        time.sleep(interval)
    return 0


def check_report():
    with open("report.json", encoding="utf-8") as f:
        report = json.load(f)
    assert isinstance(report, dict), "report.json must be a JSON object"
    assert isinstance(report.get("assignment"), str) and report["assignment"].strip(), \
        "assignment must be a non-empty string"
    values = report.get("values")
    assert isinstance(values, dict) and values, "values must be a non-empty object"
    for k, v in values.items():
        assert re.fullmatch(r"D\d+", k), f"bad date code {k!r}"
        assert isinstance(v, int) and not isinstance(v, bool), f"{k} must be a whole-dollar integer"
    return report


def check_no_secrets():
    banned = secret_forms() + ["quizSign", "questionData", "@ds.study.iitm.ac.in"]
    for name in FILES:
        if not os.path.exists(name):
            raise SystemExit(f"missing {name}")
        text = open(name, encoding="utf-8", errors="replace").read()
        for b in banned:
            if b in text:
                raise SystemExit(f"REFUSED: {name} contains a sign-in value or link marker; remove it")


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def cmd_submit(message="Update report.json"):
    report = check_report()
    check_no_secrets()
    git("add", *FILES)
    if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode != 0:
        git("-c", "user.name=ga6-night-chart-agent",
            "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
            "commit", "-m", message)
        for attempt in range(3):
            try:
                git("pull", "--rebase", "--quiet")
                git("push", "--quiet")
                break
            except subprocess.CalledProcessError:
                if attempt == 2:
                    raise
                time.sleep(3)
    sha = git("rev-parse", "HEAD")
    url = f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/blob/{sha}/report.json"
    time.sleep(3)
    email, sign = creds()
    try:
        result = request("/night-chart-submit", {"email": email, "quizSign": sign, "url": url})
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]
        for form in secret_forms():
            body = body.replace(form, "***")
        result = {"error": f"HTTP {e.code}", "body": body}
    line = {"time": datetime.now(IST).strftime("%H:%M:%S IST"), "permalink": url,
            "dates": len(report["values"]), **result}
    print(json.dumps(line))
    log = os.path.join(os.environ.get("RUNNER_TEMP", "."), "submissions.log")
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")
    return 0


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "mask":
        return cmd_mask()
    if cmd == "watch":
        return cmd_watch(float(sys.argv[2]) if len(sys.argv) > 2 else 50.0)
    if cmd == "chart-url":
        print(chart_url())
        return 0
    if cmd == "submit":
        return cmd_submit(sys.argv[2] if len(sys.argv) > 2 else "Update report.json")
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
