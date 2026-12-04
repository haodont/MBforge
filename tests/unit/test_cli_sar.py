"""The `mbforge -i PDF -o CSV` command contract."""

from __future__ import annotations

from pathlib import Path

import mbforge.__main__ as cli


def test_input_output_flags_dispatch_to_the_converter(
    monkeypatch,
) -> None:
    """`-i`/`-o` select conversion instead of starting the web server."""
    calls: dict[str, object] = {}

    def fake_convert(**kwargs: object) -> int:
        calls.update(kwargs)
        return 0

    monkeypatch.setattr(cli, "_run_pdf_to_csv", fake_convert)

    code = cli.main(
        [
            "-i",
            "paper.pdf",
            "-o",
            "paper-sar.csv",
            "--metric",
            "IC50",
            "--target",
            "MRGPRX2",
            "--timeout",
            "60",
        ]
    )

    assert code == 0
    assert calls == {
        "input_path": "paper.pdf",
        "output_path": "paper-sar.csv",
        "library_root": None,
        "metric": "IC50",
        "target": "MRGPRX2",
        "include_unmeasured": False,
        "timeout_seconds": 60,
        "force": False,
    }


def test_output_defaults_beside_the_input(
    monkeypatch,
) -> None:
    """Omitting `-o` writes `<stem>-sar.csv`, never the input PDF."""
    calls: dict[str, object] = {}

    def fake_convert(**kwargs: object) -> int:
        calls.update(kwargs)
        return 0

    monkeypatch.setattr(cli, "_run_pdf_to_csv", fake_convert)

    assert cli.main(["-i", "papers/example.pdf"]) == 0
    assert calls["output_path"] == str(Path("papers/example-sar.csv"))
