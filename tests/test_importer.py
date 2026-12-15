"""Destination import: skip non-DICOM (e.g. DICOMweb) entries from siblings."""

from __future__ import annotations

import json

from dcmtoolkit import config, importer
from dcmtoolkit.model import is_supported_destination


def test_is_supported_destination():
    assert is_supported_destination(
        {"name": "PACS", "aetitle": "TESTPACS", "host": "192.0.2.10", "port": 104})
    assert is_supported_destination({"name": "x"})          # no kind -> DICOM
    assert not is_supported_destination(
        {"kind": "dicomweb", "url": "https://archive.example.org/dicomweb"})
    assert not is_supported_destination({"kind": "DICOMweb"})  # case-insensitive
    assert is_supported_destination("odd")                   # non-dict passes


def test_import_json_skips_dicomweb_with_warning(tmp_path):
    data = [
        {"name": "PACS Prod", "aetitle": "TESTPACS", "host": "192.0.2.10",
         "port": 104},
        {"name": "Web Archive", "kind": "dicomweb", "auth": "bearer",
         "username": "svc", "url": "https://archive.example.org/dicomweb"},
    ]
    p = tmp_path / "deid_destinations.json"
    p.write_text(json.dumps(data), encoding="utf-8")

    res = importer.import_json_file(p)

    assert {n.aetitle for n in res.nodes} == {"TESTPACS"}
    assert all(n.aetitle for n in res.nodes)          # no blank-AE node imported
    assert any("DICOMweb" in w for w in res.warnings)


def test_load_destinations_skips_dicomweb(tmp_path, monkeypatch):
    monkeypatch.setenv("DCMTOOLKIT_DATA", str(tmp_path))
    data = [
        {"name": "PACS Prod", "aetitle": "TESTPACS", "host": "192.0.2.10",
         "port": 104},
        {"name": "Web Archive", "kind": "dicomweb",
         "url": "https://archive.example.org/dicomweb"},
    ]
    (tmp_path / "destinations.json").write_text(json.dumps(data), encoding="utf-8")

    nodes = config.load_destinations()

    assert [n.aetitle for n in nodes] == ["TESTPACS"]
