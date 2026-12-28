import json
from types import SimpleNamespace
from unittest.mock import patch

import requests

from autopkg_wrapper.notifier import slack


class DummyRecipe:
    def __init__(self, name):
        self.name = name  # Changed to match refactored Recipe class
        self.verified = None
        self.error = False
        self.updated = False
        self.uploaded = False
        self.results = {"failed": []}

    @property
    def identifier(self):
        return self.name


class TestSlackNotifier:
    def test_no_token_no_post(self):
        r = DummyRecipe("Foo")
        with patch.object(slack.requests, "post") as post:
            slack.send_notification(r, None)
            post.assert_not_called()

    def test_trust_failure_posts(self):
        r = DummyRecipe("Foo")
        r.verified = False
        r.results["failed"] = [{"message": "bad trust"}]

        with patch.object(slack.requests, "post") as post:
            post.return_value = SimpleNamespace(status_code=200, text="ok")
            slack.send_notification(r, "https://hooks.slack")

        args, kwargs = post.call_args
        assert args[0] == "https://hooks.slack"
        payload = json.loads(kwargs["data"])
        attachment = payload["attachments"][0]
        assert "failed trust verification" in attachment["title"]
        assert attachment["text"] == "bad trust"

    def test_error_unknown_posts(self):
        r = DummyRecipe("Foo")
        r.verified = True
        r.error = True
        r.results["failed"] = []

        with patch.object(slack.requests, "post") as post:
            post.return_value = SimpleNamespace(status_code=200, text="ok")
            slack.send_notification(r, "https://hooks.slack")

        payload = json.loads(post.call_args.kwargs["data"])
        assert "Unknown error" in payload["attachments"][0]["text"]

    def test_error_no_releases_skips(self):
        r = DummyRecipe("Foo")
        r.verified = True
        r.error = True
        r.results["failed"] = [
            {"message": "No releases found for repo", "traceback": "tb"}
        ]

        with patch.object(slack.requests, "post") as post:
            slack.send_notification(r, "https://hooks.slack")
            post.assert_not_called()

    def test_error_shows_message_and_traceback(self):
        r = DummyRecipe("Foo")
        r.error = True
        r.results["failed"] = [{"message": "Failed.", "traceback": "line 1"}]

        with patch.object(slack.requests, "post") as post:
            post.return_value = SimpleNamespace(status_code=200, text="ok")
            slack.send_notification(r, "https://hooks.slack")

        attachment = json.loads(post.call_args.kwargs["data"])["attachments"][0]
        assert attachment["title"] == "Failed to import Foo"
        assert attachment["text"] == "Error: Failed.\nTraceback: line 1\n"

    def test_uploaded_posts(self):
        r = DummyRecipe("Foo")
        r.verified = True
        r.uploaded = True

        with patch.object(slack.requests, "post") as post:
            post.return_value = SimpleNamespace(status_code=200, text="ok")
            slack.send_notification(r, "https://hooks.slack")

        payload = json.loads(post.call_args.kwargs["data"])
        attachment = payload["attachments"][0]
        assert attachment["title"] == "Foo has been uploaded to Jamf"
        assert attachment["text"] == "It's time to test Foo!"
        assert attachment["color"] == "good"

    def test_nothing_uploaded_does_not_post(self):
        r = DummyRecipe("Foo")
        r.verified = True

        with patch.object(slack.requests, "post") as post:
            slack.send_notification(r, "https://hooks.slack")
            post.assert_not_called()


class TestSendNotifications:
    def _failing(self, *names):
        recipes = [DummyRecipe(name) for name in names]
        for recipe in recipes:
            recipe.error = True
        return recipes

    def test_one_refused_message_does_not_stop_the_rest(self):
        with patch.object(slack.requests, "post") as post:
            post.side_effect = [
                SimpleNamespace(status_code=500, text="oops"),
                SimpleNamespace(status_code=200, text="ok"),
            ]
            failed = slack.send_notifications(self._failing("A", "B"), "https://hook")
        assert post.call_count == 2
        assert failed == ["A"]

    def test_stops_when_slack_is_out_of_reach(self, caplog):
        for error in (
            requests.ConnectionError("https://hook/secret refused"),
            # Also a ValueError, and its message holds the address too
            requests.exceptions.MissingSchema("Invalid URL 'hook/secret'"),
        ):
            with patch.object(slack.requests, "post", side_effect=error) as post:
                failed = slack.send_notifications(
                    self._failing("A", "B"), "https://hook/secret"
                )
            assert post.call_count == 1
            assert failed == ["A", "B"]
        assert "secret" not in caplog.text
