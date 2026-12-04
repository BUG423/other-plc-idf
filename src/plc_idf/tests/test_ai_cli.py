"""AI-facing command failures remain a single machine-readable result."""
import json

from plc_idf import cli


def test_ctrl_c_is_structured_and_nonzero(tmp_path, monkeypatch, capsys, clean_env):
    config = tmp_path / "tool.toml"
    config.write_text("")

    class InterruptedBackend:
        def install(self):
            raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_open_backend", lambda args: InterruptedBackend())
    assert cli.main(["doctor", "--target", "open-linux", "--config", str(config), "--json"]) == 130
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["ok"] is False and report["diagnostics"][0]["code"] == "E_INTERRUPTED"
    assert "Traceback" not in captured.err
