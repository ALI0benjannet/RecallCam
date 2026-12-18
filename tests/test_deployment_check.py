"""Storage probe cleanup and safe command failures without external services."""

from io import BytesIO
from unittest.mock import Mock

import pytest

from recallcam_shared import deployment_check as check


@pytest.mark.parametrize("body", [b"RecallCam deployment check", b"corrupt"])
def test_roundtrip_always_cleans_its_own_object(body):
    client = Mock()
    client.get_object.return_value = {"Body": BytesIO(body)}
    if body == b"corrupt":
        with pytest.raises(check.CheckFailed):
            check.storage_probe(client, "test-bucket")
    else:
        check.storage_probe(client, "test-bucket")
    written = client.put_object.call_args.kwargs
    assert written["Key"].startswith("deployment-checks/")
    client.delete_object.assert_called_once_with(Bucket="test-bucket", Key=written["Key"])
    assert client.get_object.return_value["Body"].closed


def test_failure_reports_check_name_without_exposing_exception(monkeypatch, capsys):
    def fail():
        raise RuntimeError("postgresql://admin:private-password@host/private")

    monkeypatch.setattr("sys.argv", ["deployment_check", "--timeout", "1"])
    monkeypatch.setattr(check, "checks", lambda *a, **kw: [("Database migration", fail)])
    ticks = iter((0, 2))
    monkeypatch.setattr(check.time, "monotonic", lambda: next(ticks))
    assert check.main() == 1
    output = capsys.readouterr().out
    assert "FAIL Database migration" in output
    assert "private" not in output
