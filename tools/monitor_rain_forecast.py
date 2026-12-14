#!/usr/bin/env python3
"""Alert once when both Pages deployment failures leave the rain forecast stale."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from urllib.parse import urlencode
from urllib.request import Request, urlopen


MANIFEST_URL = "https://brettbeamsley.github.io/wxtiles/main/nowcast/manifest.json"
ARTIFACT_ERRORS = (
    'No artifacts named "github-pages" were found',
    "Uploaded Pages artifact did not become visible.",
)
PUBLICATION_ERROR = "Pages reported success but the generated forecast is not publicly available."


def parse_time(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError(f"Timestamp has no timezone: {value}")
    return result.astimezone(timezone.utc)


class GitHub:
    def __init__(self, base_url, repository, token):
        self.base_url = f"{base_url}/repos/{repository}"
        self.token = token

    def request(self, path, data=None):
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "User-Agent": "wxtiles-rain-forecast-monitor",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        body = None if data is None else json.dumps(data).encode("utf-8")
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = Request(self.base_url + path, data=body, headers=headers)
        with urlopen(request, timeout=30) as response:
            return json.load(response)

    def pages(self, path, key=None):
        separator = "&" if "?" in path else "?"
        page = 1
        while True:
            result = self.request(f"{path}{separator}per_page=100&page={page}")
            if key and result["total_count"] > 1000:
                raise RuntimeError(f"Too many results to inspect reliably: {path}")
            items = result[key] if key else result
            yield from items
            if len(items) < 100:
                return
            page += 1


def failures_since(github, since):
    search_start = (since - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    query = urlencode({"branch": "main", "created": f">={search_start}"})
    found = {}
    for run in github.pages(f"/actions/workflows/deploy-pages.yml/runs?{query}", "workflow_runs"):
        if run["status"] in ("queued", "pending", "waiting"):
            continue
        for job in github.pages(f"/actions/runs/{run['id']}/jobs?filter=all", "jobs"):
            if (job["name"] != "deploy" or job["conclusion"] != "failure" or
                    not job["completed_at"] or parse_time(job["completed_at"]) < since):
                continue
            annotations = github.pages(f"/check-runs/{job['id']}/annotations")
            for annotation in annotations:
                message = annotation["message"]
                if any(error in message for error in ARTIFACT_ERRORS):
                    found["artifact"] = run["html_url"]
                if PUBLICATION_ERROR in message:
                    found["publication"] = run["html_url"]
            if len(found) == 2:
                return found
    return found


def monitor(github, manifest, now):
    analysis = parse_time(manifest["analysisTime"])
    generated = parse_time(manifest["generatedAt"])
    if analysis > now or generated > now:
        raise ValueError("Published forecast timestamps are in the future")
    age = now - analysis
    if age <= timedelta(minutes=30):
        print(f"Forecast is current: radar age {age}.")
        return False

    failures = failures_since(github, generated)
    if set(failures) != {"artifact", "publication"}:
        print(f"Forecast is stale; observed failure types since publication: {sorted(failures)}.")
        return False

    incident_id = hashlib.sha256(manifest["generatedAt"].encode("utf-8")).hexdigest()
    marker = f"<!-- rain-forecast-incident:{incident_id} -->"
    query = urlencode({"state": "all", "since": generated.strftime("%Y-%m-%dT%H:%M:%SZ")})
    for issue in github.pages(f"/issues?{query}"):
        if marker in (issue.get("body") or ""):
            print(f"Incident already reported: {issue['html_url']}")
            return False

    issue = github.request("/issues", {
        "title": f"Rain forecast stale after two deployment failures ({analysis:%Y-%m-%d %H:%M} UTC)",
        "body": (
            f"{marker}\n"
            f"The published radar input is older than 30 minutes: {manifest['analysisTime']}.\n"
            f"The forecast was generated at {manifest['generatedAt']}.\n\n"
            "Since that publication, both deployment issues were recorded:\n"
            f"- [Pages artifact unavailable]({failures['artifact']})\n"
            f"- [Published forecast did not match the deployment]({failures['publication']})\n\n"
            f"[Published forecast manifest]({MANIFEST_URL})\n"
            "This issue is created once for this published forecast."
        ),
    })
    print(f"::error::Rain forecast alert created: {issue['html_url']}")
    return True


def main():
    request = Request(MANIFEST_URL, headers={"Cache-Control": "no-cache", "User-Agent": "wxtiles-rain-forecast-monitor"})
    with urlopen(request, timeout=30) as response:
        manifest = json.load(response)
    github = GitHub(os.environ["GITHUB_API_URL"], os.environ["GITHUB_REPOSITORY"], os.environ["GH_TOKEN"])
    if monitor(github, manifest, datetime.now(timezone.utc)):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
