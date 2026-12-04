import json
import unittest
from datetime import date
from unittest.mock import Mock, patch

from stocks_buzz_benchmark import recover_index, _response_metadata


class ProviderResponseDiagnostics(unittest.TestCase):
    def test_invalid_provider_json_logs_only_bounded_response_metadata(self):
        response = Mock()
        response.json.side_effect = json.JSONDecodeError("invalid", "<private-body>", 0)
        response.status_code = 200
        response.headers = {"Content-Type": "text/html; charset=utf-8; token=secret-marker"}
        response.content = b"<html>private provider response</html>"
        http = Mock()
        http.post.return_value = response
        with patch("stocks_buzz_benchmark.LOG") as log:
            self.assertIsNone(recover_index("NIFTY 50", date(2026, 12, 4),
                                           http=http, archive_text=""))
        joined = "\n".join(call.args[0] % call.args[1:] for call in log.warning.call_args_list)
        self.assertIn("status=200 content_type=text/html body_bytes="+str(len(response.content))+" json_error=JSONDecodeError", joined)
        for secret in ("private provider response", "private-body", "secret-marker"):
            self.assertNotIn(secret, joined)

    def test_arbitrary_header_and_status_values_are_not_logged(self):
        response = Mock(status_code="secret-status",
                        headers={"Content-Type": "secret-header"}, content=b"abc")
        self.assertEqual(_response_metadata(response), (None, "unknown", 3))
