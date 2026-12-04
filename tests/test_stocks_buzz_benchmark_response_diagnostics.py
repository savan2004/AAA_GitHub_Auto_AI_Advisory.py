import json
from datetime import date
from unittest.mock import Mock

from stocks_buzz_benchmark import recover_index


def test_invalid_provider_json_logs_only_bounded_response_metadata():
    response = Mock()
    response.raise_for_status.return_value = None
    response.json.side_effect = json.JSONDecodeError("invalid", "<private-body>", 0)
    response.status_code = 200
    response.headers = {"Content-Type": "text/html; charset=utf-8"}
    response.content = b"<html>private provider response</html>"
    http = Mock()
    http.post.return_value = response

    import logging
    from unittest.mock import patch
    with patch("stocks_buzz_benchmark.LOG") as log:
        assert recover_index("NIFTY 50", date(2026, 12, 3), http=http,
                             archive_text="") is None

    messages = [call.args[0] % call.args[1:] for call in log.warning.call_args_list]
    joined = "\n".join(messages)
    assert "status=200" in joined
    assert "content_type=text/html; charset=utf-8" in joined
    assert "json_error=JSONDecodeError" in joined
    assert "private provider response" not in joined
