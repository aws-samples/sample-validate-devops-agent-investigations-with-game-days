import base64
import datetime as dt
import hashlib
import hmac
import json
import re
import unittest

from tests import _paths  # noqa: F401
from gameday import webhook

NOW = dt.datetime(2026, 11, 14, 10, 0, 5, tzinfo=dt.timezone.utc)


class WebhookTest(unittest.TestCase):
    def test_signature_matches_documented_scheme(self):
        body = webhook.serialize({"a": 1})
        headers = webhook.sign(body, "s3cret", now=NOW)
        self.assertEqual(headers["x-amzn-event-timestamp"], "2026-11-14T10:00:05.000Z")
        expected = base64.b64encode(hmac.new(b"s3cret", f"2026-11-14T10:00:05.000Z:{body}".encode(),
                                             hashlib.sha256).digest()).decode()
        self.assertEqual(headers["x-amzn-event-signature"], expected)

    def test_incident_id_is_safe_and_per_run(self):
        a = webhook.incident_id("gameday-s05-orders-api-latency-r1", run_id="ab12cd34ef56")
        b = webhook.incident_id("gameday-s05-reporting-worker-cpu-r1", run_id="ab12cd34ef56")
        self.assertNotEqual(a, b)  # S5's two alarms must create two incidents
        self.assertRegex(webhook.incident_id("weird name:with/chars", epoch=1), r"^[a-zA-Z0-9_.-]+$")
        self.assertLessEqual(len(webhook.incident_id("x" * 300, run_id="r")), 128)

    def test_payload_shape(self):
        p = webhook.build_payload("gameday-s01-orders-api-latency-r1", "Threshold crossed", "2026-11-14T10:00:00Z",
                                  "us-east-1", "111122223333", run_id="r1")
        for key in ("eventType", "incidentId", "action", "priority", "title", "description", "timestamp", "service", "data"):
            self.assertIn(key, p)
        self.assertEqual(p["eventType"], "incident")
        self.assertEqual(p["action"], "created")
        self.assertNotIn("fault", json.dumps(p).lower())  # nothing in the payload hints at fault injection


if __name__ == "__main__":
    unittest.main()
