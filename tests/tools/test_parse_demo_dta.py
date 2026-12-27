"""Binary fixtures are built from the documented little-endian field layout."""

import struct
import sys

import pytest

from tools import parse_demo_dta as dta


def header(version=9001, flags=0, size=0):
    data = struct.pack("<IIH", version, flags, 0)
    return data + struct.pack("<H", size) if version >= 9002 else data


def record(timestamp, size=54):
    return struct.pack("<Ihh6xh2xh", timestamp, 350, 302, 475, -53).ljust(size, b"\0")


@pytest.mark.parametrize(
    ("flag", "extra"), [(0, 0), (1, 26), (2, 18), (8, 28), (4096, 10), (4107, 82)]
)
def test_legacy_record_stride_and_signed_temperatures(flag, extra):
    data = (
        header(flags=flag) + record(10, 54 + extra) + record(20, 54 + extra) + bytes(8)
    )
    assert dta.parse_demo_dta(data) == [
        dta.Record(10, 35, 30.2, 47.5, -5.3),
        dta.Record(20, 35, 30.2, 47.5, -5.3),
    ]


def test_block_size_overrides_default_stride():
    data = header(9002, size=80) + record(1, 80) + record(2, 80)
    assert [r.timestamp for r in dta.parse_demo_dta(data)] == [1, 2]


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (b"", "header"),
        (header(9002)[:10], "Incomplete DTA block size"),
        (header(9002, size=10), "Invalid DTA block size"),
        (header(9003, size=134), "Unsupported DTA version 9003"),
        (header() + record(1)[:-1], "Truncated"),
        (header(9002, size=70) + record(1), "Truncated"),
    ],
)
def test_bad_files_do_not_produce_spurious_samples(payload, message):
    with pytest.raises(ValueError, match=message):
        dta.parse_demo_dta(payload)


def test_cli_export_and_errors(tmp_path, monkeypatch, capsys):
    source = tmp_path / "demo.dta"
    csv = tmp_path / "out.csv"
    monkeypatch.setattr(sys, "argv", ["parse_demo_dta", str(source), "--out", str(csv)])
    source.write_bytes(header() + record(100))
    dta.main()
    assert "Decoded 1 log entries" in capsys.readouterr().out
    assert csv.read_text().splitlines() == [
        "timestamp,supply_c,return_c,hotwater_c,outdoor_c",
        "100,35.0,30.2,47.5,-5.3",
    ]
    source.write_bytes(header())
    with pytest.raises(SystemExit, match="No records"):
        dta.main()
    source.write_bytes(b"bad")
    with pytest.raises(SystemExit, match="Incomplete DTA header"):
        dta.main()
