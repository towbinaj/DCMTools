"""PHI detection engine: classification + whole-study scan."""

from __future__ import annotations

from pydicom.dataset import Dataset
from pydicom.uid import generate_uid

from dcmtoolkit.tools import phi
from conftest import make_ct, save


# -- classify ----------------------------------------------------------------

def test_classify_person_name_is_identity():
    assert phi.classify(0x0010, 0x0010, "PN", "PatientName")[0] == phi.IDENTITY
    # A PN anywhere counts, even a physician name the profile only deletes.
    assert phi.classify(0x0008, 0x0090, "PN",
                        "ReferringPhysicianName")[0] == phi.IDENTITY


def test_classify_uses_ps315_basic_profile():
    assert phi.classify(0x0010, 0x0020, "LO", "PatientID")[0] == phi.IDENTITY
    assert phi.classify(0x0008, 0x0050, "SH",
                        "AccessionNumber")[0] == phi.IDENTITY
    # UID actions are linkage (quasi), not direct identity.
    assert phi.classify(0x0020, 0x000D, "UI",
                        "StudyInstanceUID")[0] == phi.QUASI


def test_classify_date_heuristic_is_quasi():
    # A date/time VR not otherwise in the identity set -> quasi-identifier.
    assert phi.classify(0x0014, 0x0102, "DA",
                        "SecondaryReviewDate")[0] == phi.QUASI


def test_classify_private_and_overlay_and_freetext_are_possible():
    assert phi.classify(0x0009, 0x0010, "LO", "")[0] == phi.POSSIBLE
    assert phi.classify(0x6000, 0x3000, "OW",
                        "OverlayData")[0] == phi.POSSIBLE
    assert phi.classify(0x0020, 0x4000, "LT",
                        "ImageComments")[0] == phi.POSSIBLE


def test_classify_technical_tag_is_clear():
    assert phi.classify(0x0028, 0x0010, "US", "Rows")[0] == phi.CLEAR


# -- scan_study --------------------------------------------------------------

def test_scan_study_flags_identifiers_and_counts(tmp_path):
    save(make_ct(PatientName="DOE^JANE", PatientID="MRN1"), tmp_path / "a.dcm")
    report = phi.scan_study([tmp_path])
    assert report.files_read == 1
    by_tag = {f.tag: f for f in report.findings}
    assert by_tag["(0010,0010)"].category == phi.IDENTITY
    assert by_tag["(0010,0010)"].sample == "DOE^JANE"
    assert by_tag["(0010,0020)"].category == phi.IDENTITY
    assert by_tag["(0020,000D)"].category == phi.QUASI
    # Rows is present but carries no identity.
    assert by_tag["(0028,0010)"].category == phi.CLEAR
    assert report.phi_tags >= 3


def test_scan_study_finds_identity_inside_a_sequence(tmp_path):
    # PHI hidden in a nested sequence (e.g. an Original Attributes sequence)
    # must still be caught, and marked as nested.
    ds = make_ct()
    item = Dataset()
    item.PatientBirthName = "HIDDEN^NAME"   # a PN not present at top level
    ds.OriginalAttributesSequence = [item]
    save(ds, tmp_path / "a.dcm")
    report = phi.scan_study([tmp_path])
    pn = next(f for f in report.findings if f.keyword == "PatientBirthName")
    assert pn.category == phi.IDENTITY and pn.nested and pn.sample == "HIDDEN^NAME"


def test_scan_study_reports_burned_in_tripwire(tmp_path):
    ds = make_ct()
    ds.BurnedInAnnotation = "YES"
    save(ds, tmp_path / "a.dcm")
    report = phi.scan_study([tmp_path])
    assert report.burned_in == 1


def test_scan_study_aggregates_across_a_study(tmp_path):
    study = generate_uid()
    save(make_ct(StudyInstanceUID=study, PatientName="DOE^JANE"),
         tmp_path / "a.dcm")
    save(make_ct(StudyInstanceUID=study, PatientName="DOE^JOHN"),
         tmp_path / "b.dcm")
    report = phi.scan_study([tmp_path])
    assert report.files_read == 2
    pn = next(f for f in report.findings if f.tag == "(0010,0010)")
    assert pn.instances == 2 and pn.distinct == 2


def test_scan_study_marks_empty_identity_tag_as_no_value(tmp_path):
    ds = make_ct()
    ds.PatientName = ""      # present but blank -> flagged, no value
    save(ds, tmp_path / "a.dcm")
    report = phi.scan_study([tmp_path])
    pn = next(f for f in report.findings if f.tag == "(0010,0010)")
    assert pn.category == phi.IDENTITY and not pn.has_value
