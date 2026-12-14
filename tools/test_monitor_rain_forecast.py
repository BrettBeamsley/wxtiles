from datetime import datetime, timedelta, timezone
import unittest

from tools.monitor_rain_forecast import ARTIFACT_ERRORS, PUBLICATION_ERROR, monitor


NOW = datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc)


def manifest(age=31):
    return {
        "analysisTime": (NOW - timedelta(minutes=age)).isoformat(),
        "generatedAt": (NOW - timedelta(minutes=30)).isoformat(),
    }


class FakeGitHub:
    def __init__(self, messages, completed=None, issues=()):
        self.messages = messages
        self.completed = completed or NOW
        self.issues = list(issues)
        self.created = []

    def pages(self, path, key=None):
        if "/actions/workflows/" in path:
            return iter([{"id": 1, "status": "in_progress", "html_url": "https://example.test/run/1"}])
        if "/actions/runs/" in path:
            return iter([{
                "id": 2, "name": "deploy", "conclusion": "failure",
                "completed_at": self.completed.isoformat(),
            }])
        if "/check-runs/" in path:
            return iter([{"message": message} for message in self.messages])
        if path.startswith("/issues?"):
            return iter(self.issues)
        raise AssertionError(path)

    def request(self, path, data=None):
        if path != "/issues" or data is None:
            raise AssertionError(path)
        self.created.append(data)
        return {"html_url": "https://example.test/issue/1"}


class RainForecastMonitorTests(unittest.TestCase):
    def test_only_both_failures_and_age_over_30_minutes_create_alert(self):
        for age, messages, expected in (
            (30, [ARTIFACT_ERRORS[0], PUBLICATION_ERROR], False),
            (31, [ARTIFACT_ERRORS[0]], False),
            (31, [PUBLICATION_ERROR], False),
            (31, [ARTIFACT_ERRORS[0], PUBLICATION_ERROR], True),
            (31, [ARTIFACT_ERRORS[1], PUBLICATION_ERROR], True),
        ):
            with self.subTest(age=age, messages=messages):
                github = FakeGitHub(messages)
                self.assertEqual(monitor(github, manifest(age), NOW), expected)
                self.assertEqual(len(github.created), int(expected))

    def test_failures_can_occur_in_different_runs(self):
        class SeparateRuns(FakeGitHub):
            def pages(self, path, key=None):
                if "/actions/workflows/" in path:
                    return iter([
                        {"id": 1, "status": "in_progress", "html_url": "https://example.test/run/1"},
                        {"id": 2, "status": "completed", "html_url": "https://example.test/run/2"},
                    ])
                if "/actions/runs/" in path:
                    number = 1 if "/runs/1/" in path else 2
                    return iter([{
                        "id": number, "name": "deploy", "conclusion": "failure",
                        "completed_at": NOW.isoformat(),
                    }])
                if "/check-runs/" in path:
                    message = ARTIFACT_ERRORS[0] if "/check-runs/1/" in path else PUBLICATION_ERROR
                    return iter([{"message": message}])
                return super().pages(path, key)

        github = SeparateRuns([])
        self.assertTrue(monitor(github, manifest(), NOW))
        self.assertIn("https://example.test/run/1", github.created[0]["body"])
        self.assertIn("https://example.test/run/2", github.created[0]["body"])

    def test_failures_before_last_publication_do_not_count(self):
        github = FakeGitHub([ARTIFACT_ERRORS[0], PUBLICATION_ERROR],
                            completed=NOW - timedelta(minutes=31))
        self.assertFalse(monitor(github, manifest(), NOW))
        self.assertEqual(github.created, [])

    def test_existing_closed_or_open_issue_prevents_repeat_until_new_publication(self):
        github = FakeGitHub([ARTIFACT_ERRORS[0], PUBLICATION_ERROR])
        self.assertTrue(monitor(github, manifest(), NOW))
        github.issues = [{"body": github.created[0]["body"], "html_url": "https://example.test/issue/1"}]
        self.assertFalse(monitor(github, manifest(), NOW))
        newer = manifest()
        newer["generatedAt"] = (NOW - timedelta(minutes=29)).isoformat()
        self.assertTrue(monitor(github, newer, NOW))
        self.assertEqual(len(github.created), 2)

    def test_future_or_invalid_timestamps_fail_explicitly(self):
        data = manifest()
        data["analysisTime"] = (NOW + timedelta(minutes=1)).isoformat()
        with self.assertRaisesRegex(ValueError, "future"):
            monitor(FakeGitHub([]), data, NOW)
        data["analysisTime"] = "2026-12-14T23:00:00"
        with self.assertRaisesRegex(ValueError, "timezone"):
            monitor(FakeGitHub([]), data, NOW)

    def test_api_errors_are_not_treated_as_healthy(self):
        class BrokenGitHub(FakeGitHub):
            def pages(self, path, key=None):
                raise RuntimeError("API unavailable")

        with self.assertRaisesRegex(RuntimeError, "API unavailable"):
            monitor(BrokenGitHub([]), manifest(), NOW)


if __name__ == "__main__":
    unittest.main()
