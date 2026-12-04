"""DICOM tag comparison engine."""

from __future__ import annotations

import csv

from pydicom.uid import generate_uid

import pytest

from dcmtoolkit.tools import compare, fileops
from conftest import make_ct, save


def test_diff_detects_same_different_and_only():
    a = make_ct(PatientName="DOE^JANE")
    b = make_ct(PatientName="DOE^JOHN")
    a.StudyDescription = "CT HEAD"
    b.StudyDescription = "CT HEAD"       # same in both
    b.BodyPartExamined = "HEAD"          # only in B
    rows = {r.keyword: r for r in compare.diff_datasets(a, b) if r.keyword}
    assert rows["PatientName"].status == "different"
    assert rows["StudyDescription"].status == "same"
    assert rows["BodyPartExamined"].status == "only_b"


def test_load_side_series_summary(tmp_path):
    series = generate_uid()
    study = generate_uid()
    for i in range(3):
        save(make_ct(StudyInstanceUID=study, SeriesInstanceUID=series,
                     InstanceNumber=i + 1), tmp_path / f"{i}.dcm")
    ds, summ = compare.load_side([tmp_path], mode="series", label="A")
    assert summ.instances == 3 and summ.series == 1 and summ.studies == 1
    assert ds is not None


def test_enumerate_groups_series_in_one_folder(tmp_path):
    # Two series mixed in ONE folder -> two selectable groups.
    study = generate_uid()
    s1, s2 = generate_uid(), generate_uid()

    def ct(series, num, name):
        ds = make_ct(StudyInstanceUID=study, SeriesInstanceUID=series)
        ds.SeriesNumber = num
        save(ds, tmp_path / name)

    ct(s1, 1, "s1_0.dcm")
    ct(s1, 1, "s1_1.dcm")
    ct(s2, 2, "s2_0.dcm")
    groups = compare.enumerate_groups([tmp_path], "series")
    assert len(groups) == 2
    keys = {g.key for g in groups}
    assert keys == {s1, s2}
    by_key = {g.key: g for g in groups}
    assert by_key[s1].instances == 2 and by_key[s2].instances == 1
    assert any("Series 1" in g.label for g in groups)


def test_enumerate_groups_studies(tmp_path):
    st1, st2 = generate_uid(), generate_uid()
    save(make_ct(StudyInstanceUID=st1, SeriesInstanceUID=generate_uid()),
         tmp_path / "a.dcm")
    save(make_ct(StudyInstanceUID=st2, SeriesInstanceUID=generate_uid()),
         tmp_path / "b.dcm")
    groups = compare.enumerate_groups([tmp_path], "studies")
    assert {g.key for g in groups} == {st1, st2}


def test_load_side_flags_multiple_series(tmp_path):
    study = generate_uid()
    save(make_ct(StudyInstanceUID=study, SeriesInstanceUID=generate_uid()),
         tmp_path / "a.dcm")
    save(make_ct(StudyInstanceUID=study, SeriesInstanceUID=generate_uid()),
         tmp_path / "b.dcm")
    _, summ = compare.load_side([tmp_path], mode="series", label="A")
    assert summ.series == 2 and "representative" in summ.note


def test_csv_safe_neutralises_formula_injection():
    # Assessment F13/T26: tag values written to CSV must not be evaluated as
    # spreadsheet formulas. Risky leading characters get an apostrophe prefix.
    for payload in ("=cmd|' /c calc'!A1", "+1+2", "-2+3", "@SUM(A1)",
                    "\ttabbed", "\rcarriage"):
        assert compare.csv_safe(payload) == "'" + payload
    # Ordinary values (and empties) are returned unchanged.
    assert compare.csv_safe("DOE^JANE") == "DOE^JANE"
    assert compare.csv_safe("20200101") == "20200101"
    assert compare.csv_safe("") == ""
    assert compare.csv_safe(None) == ""
    assert compare.csv_safe(42) == "42"


def test_write_csv_escapes_every_cell(tmp_path):
    # T26: the engine CSV writer is the single export path and must neutralise
    # formula injection in ANY column, including a crafted keyword, not just the
    # tag values a GUI caller happens to escape.
    rows = [
        compare.DiffRow(tag="(0010,0010)", keyword="=EVIL()", cls="phi",
                        a="=cmd|'/c calc'!A1", b="DOE^JANE", status="different"),
    ]
    out = tmp_path / "cmp.csv"
    compare.write_csv(rows, out)

    parsed = list(csv.reader(out.open(encoding="utf-8")))
    assert parsed[0] == ["status", "class", "tag", "keyword", "A", "B"]
    body = parsed[1]
    # the crafted keyword and the risky A value are both prefixed; B is untouched
    assert body[3] == "'=EVIL()"
    assert body[4] == "'=cmd|'/c calc'!A1"
    assert body[5] == "DOE^JANE"
    # no field in the file begins with a raw formula trigger
    for cell in body:
        assert not cell[:1] in ("=", "+", "-", "@")


# --- Tag Lister snapshot: export a header, load it back as a compare side -----

def test_tags_snapshot_roundtrips_into_compare(tmp_path):
    # A Tag Lister CSV export of a file, loaded back as a snapshot, must diff
    # identical against that same file (so "export then compare" is faithful).
    src = tmp_path / "a.dcm"
    save(make_ct(PatientName="DOE^JANE", StudyDescription="CT HEAD"), src)
    out = tmp_path / "a_tags.csv"
    compare.write_tags_csv(fileops.list_tags(src, max_value_len=None), out)

    snap, summ = compare.read_tags_snapshot(out)
    assert summ.note == "Tag Lister snapshot" and summ.instances == 1
    assert snap[(0x0010, 0x0010)][0] == "PatientName"
    assert snap[(0x0010, 0x0010)][1] == "DOE^JANE"

    live = compare.dataset_tags(compare.read_one(src))
    rows = compare.diff_maps(snap, live)
    assert rows and all(r.status == "same" for r in rows)


def test_tags_snapshot_detects_a_changed_value(tmp_path):
    a = tmp_path / "a.dcm"
    save(make_ct(PatientName="DOE^JANE"), a)
    out = tmp_path / "a_tags.csv"
    compare.write_tags_csv(fileops.list_tags(a, max_value_len=None), out)
    snap, _ = compare.read_tags_snapshot(out)

    other = compare.dataset_tags(make_ct(PatientName="DOE^JOHN"))
    rows = {r.keyword: r for r in compare.diff_maps(snap, other) if r.keyword}
    assert rows["PatientName"].status == "different"


def test_tags_snapshot_strips_formula_guard(tmp_path):
    # A value that begins with a formula trigger is guarded on write (apostrophe)
    # and must come back byte-for-byte on read, so it still compares equal.
    rows = [fileops.TagRow(tag="(0008,103E)", keyword="SeriesDescription",
                           vr="LO", value="=SUM(A1)")]
    out = tmp_path / "s.csv"
    compare.write_tags_csv(rows, out)
    assert out.read_text(encoding="utf-8").splitlines()[1].count("'=SUM") == 1

    snap, _ = compare.read_tags_snapshot(out)
    assert snap[(0x0008, 0x103E)][1] == "=SUM(A1)"


def test_read_tags_snapshot_rejects_non_export(tmp_path):
    bad = tmp_path / "notes.csv"
    bad.write_text("foo,bar\n1,2\n", encoding="utf-8")
    with pytest.raises(ValueError):
        compare.read_tags_snapshot(bad)


def test_read_tags_snapshot_ignores_sequence_item_rows(tmp_path):
    # Only exact top-level (gggg,eeee) rows are kept; indented sequence-item
    # rows (as Tag Lister writes them) are skipped.
    rows = [
        fileops.TagRow(tag="(0040,0275)", keyword="RequestAttributesSequence",
                       vr="SQ", value="<sequence, 1 item(s)>"),
        fileops.TagRow(tag="  item0 (0040,0009)", keyword="ScheduledProcedureStepID",
                       vr="SH", value="STEP1"),
        fileops.TagRow(tag="(0010,0020)", keyword="PatientID", vr="LO",
                       value="MRN1"),
    ]
    out = tmp_path / "s.csv"
    compare.write_tags_csv(rows, out)
    snap, _ = compare.read_tags_snapshot(out)
    assert set(snap) == {(0x0040, 0x0275), (0x0010, 0x0020)}
