"""Scan a study's DICOM header tags and flag where identity (PHI) is present.

Grounded in the DICOM PS3.15 Basic Application Confidentiality Profile action
tables - the same standard the De-identify tool applies - and refined with VR,
private-tag and repeating-group heuristics:

* ``identity``  - a direct identifier: a Person Name (VR ``PN``) or an attribute
  the profile keeps a dummy value for (names, IDs, accession, birth date, ...).
* ``quasi``     - an indirect / linkage identifier: an instance UID the profile
  re-maps, or any date / time (a quasi-identifier).
* ``possible``  - review needed: an attribute the profile removes as a
  precaution, a private tag (unknown content), an overlay/curve plane (may carry
  burned-in text), or a free-text field that could hold incidental identity.
* ``clear``     - no identity expected (technical / pixel-description tags).

This is a DETECTOR to guide review, not a guarantee. It inspects header
attributes (recursing into sequences, so it catches identity hidden in e.g.
Request Attributes or Original Attributes sequences). It does NOT read text
burned into pixels - it reports ``BurnedInAnnotation=YES`` as a tripwire - and it
treats private tags as unknown rather than proven-safe.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from pydicom import dcmread
from pydicom.tag import Tag

from .fileops import expand_sources

IDENTITY = "identity"
QUASI = "quasi"
POSSIBLE = "possible"
CLEAR = "clear"

CATEGORIES = [IDENTITY, QUASI, POSSIBLE, CLEAR]
LABELS = {IDENTITY: "Direct identifier", QUASI: "Quasi / linkage",
          POSSIBLE: "Possible - review", CLEAR: "No identity expected"}
# One-cell monospace glyphs so every icon is the same width (U+25C6 ◆ is a
# non-Consolas fallback 1.5 cells wide - it looked oversized and misaligned the
# table; U+2666 ♦ is a real Consolas glyph, same width as ● / ? / ·).
ICONS = {IDENTITY: "●", QUASI: "♦", POSSIBLE: "?", CLEAR: "·"}
# Row colours (red / amber / blue / grey) shared by the PHI Check and Tag
# Lister tables so the categories read the same everywhere.
COLORS = {IDENTITY: "#d9695f", QUASI: "#d9a441", POSSIBLE: "#7b8ce0",
          CLEAR: "#8a8a8a"}
_RANK = {IDENTITY: 3, QUASI: 2, POSSIBLE: 1, CLEAR: 0}

_DATE_VRS = {"DA", "DT", "TM"}
_FREETEXT_VRS = {"LT", "ST", "UT"}
_PIXEL = Tag(0x7FE0, 0x0010)
_BURNED_IN = (0x0028, 0x0301)


def worst(a: str, b: str) -> str:
    """The more-severe of two categories."""
    return a if _RANK[a] >= _RANK[b] else b


@lru_cache(maxsize=1)
def _ps315_actions() -> dict:
    """``(group, element) -> category`` from the PS3.15 Basic Profile action
    tables (the same library the De-identify engine uses), so the checker's
    verdict tracks what de-identification would actually do. Maps the populated-
    identity actions (replace / empty) to ``identity``, the UID actions to
    ``quasi`` (linkage), and the removed-as-precaution actions to ``possible``.
    Repeating-group range rules (overlays / curves) are skipped here and covered
    by a heuristic in :func:`classify`. Returns ``{}`` if the library is absent.
    """
    try:
        from dicomanonymizer.simpledicomanonymizer import (
            initialize_actions, replace, empty, empty_or_replace,
            replace_UID, delete_or_empty_or_replace_UID)
    except Exception:  # noqa: BLE001 - detection degrades to heuristics only
        return {}
    identity_fns = {replace, empty, empty_or_replace}
    uid_fns = {replace_UID, delete_or_empty_or_replace_UID}
    out: dict = {}
    try:
        actions = initialize_actions()
    except Exception:  # noqa: BLE001
        return {}
    for tag, fn in actions.items():
        if not (isinstance(tag, tuple) and len(tag) == 2
                and all(isinstance(x, int) for x in tag)):
            continue   # range / wildcard rule -> handled heuristically
        if fn in identity_fns:
            out[tag] = IDENTITY
        elif fn in uid_fns:
            out[tag] = QUASI
        else:
            out[tag] = POSSIBLE
    return out


def classify(group: int, element: int, vr: str, keyword: str) -> tuple[str, str]:
    """Return ``(category, reason)`` for one attribute. Highest-severity rule
    wins. ``reason`` is a short, tag-agnostic explanation for the UI."""
    vr = (vr or "").upper()
    base = _ps315_actions().get((group, element))

    # A Person Name is a direct identifier wherever it appears, even if the
    # profile only deletes it (so it would not otherwise land in `identity`).
    if vr == "PN":
        return IDENTITY, "Person name (PN)"
    if base == IDENTITY:
        return IDENTITY, "PS3.15 Basic Profile: direct identifier"
    if base == QUASI:
        return QUASI, "PS3.15 Basic Profile: UID (linkage)"
    if vr in _DATE_VRS:
        return QUASI, "Date / time (quasi-identifier)"
    if base == POSSIBLE:
        return POSSIBLE, "PS3.15 Basic Profile: removed as a precaution"
    if group & 1:
        return POSSIBLE, "Private tag - unknown content"
    if 0x5000 <= group <= 0x50FF or 0x6000 <= group <= 0x60FF:
        return POSSIBLE, "Overlay / curve plane - may carry burned-in text"
    if vr in _FREETEXT_VRS:
        return POSSIBLE, "Free text - may contain incidental identity"
    return CLEAR, ""


@dataclass
class PhiFinding:
    tag: str            # "(gggg,eeee)"
    keyword: str
    vr: str
    category: str       # identity | quasi | possible | clear
    reason: str
    instances: int      # objects in which the tag carried a (non-empty) value
    distinct: int       # distinct non-empty values seen (capped)
    sample: str         # a representative value, clipped (may be PHI)
    nested: bool = False  # seen inside a sequence (e.g. Original Attributes)

    @property
    def has_value(self) -> bool:
        return self.instances > 0


@dataclass
class PhiReport:
    files_read: int = 0
    findings: list = field(default_factory=list)   # worst-first, then by tag
    burned_in: int = 0      # objects declaring BurnedInAnnotation=YES

    def counts(self) -> dict:
        """Count of tags flagged per category whose value is actually present."""
        c = {k: 0 for k in CATEGORIES}
        for f in self.findings:
            if f.category == CLEAR or f.has_value:
                c[f.category] += 1
        return c

    @property
    def phi_tags(self) -> int:
        """Flagged tags (identity/quasi/possible) that carry a value."""
        return sum(1 for f in self.findings
                   if f.category != CLEAR and f.has_value)


def _clip(v: str, n: int) -> str:
    v = str(v).replace("\r", " ").replace("\n", " ")
    return v if len(v) <= n else v[:n] + "..."


def _walk(ds, out: list, nested: bool = False) -> None:
    """Yield ``((g, e, keyword, vr), value, nested)`` for every value element,
    recursing into sequences so identity hidden in nested items is seen too.
    Group-length, item-delimiter and Pixel Data elements are skipped."""
    for elem in ds:
        t = elem.tag
        if t.group == 0xFFFE or t.element == 0x0000 or t == _PIXEL:
            continue
        if elem.VR == "SQ":
            try:
                items = list(elem.value or [])
            except Exception:  # noqa: BLE001
                items = []
            for item in items:
                _walk(item, out, nested=True)
            continue
        try:
            val = str(elem.value)
        except Exception:  # noqa: BLE001
            val = ""
        out.append(((t.group, t.element, elem.keyword or "", elem.VR or ""),
                    val, nested))


def _noop(*_a, **_k) -> None:
    pass


def scan_study(paths, *, max_value_len: int = 80, progress=_noop,
               should_cancel=lambda: False) -> PhiReport:
    """Scan every DICOM object under ``paths`` (files / folders / .zip) and
    aggregate, per tag, where identity is present across the study. ``progress``
    is called ``(done, total)`` per file; ``should_cancel`` stops early and
    returns what was gathered so far."""
    files = expand_sources([Path(p) for p in paths])
    total = len(files)
    agg: dict = {}
    burned = 0
    read = 0
    for i, f in enumerate(files):
        if should_cancel():
            break
        try:
            ds = dcmread(str(f), force=True, stop_before_pixels=True)
        except Exception:  # noqa: BLE001 - a bad/non-DICOM file is just skipped
            progress(i + 1, total)
            continue
        read += 1
        rows: list = []
        _walk(ds, rows)
        for (g, e, kw, vr), val, nested in rows:
            if (g, e) == _BURNED_IN and val.strip().upper() == "YES":
                burned += 1
            rec = agg.get((g, e))
            if rec is None:
                rec = agg[(g, e)] = {"kw": kw, "vr": vr, "vals": set(),
                                     "inst": 0, "sample": "", "nested": False}
            if nested:
                rec["nested"] = True
            if val.strip():
                rec["inst"] += 1
                if len(rec["vals"]) < 50:
                    rec["vals"].add(val)
                if not rec["sample"]:
                    rec["sample"] = _clip(val, max_value_len)
        progress(i + 1, total)

    findings: list = []
    for (g, e), rec in agg.items():
        cat, reason = classify(g, e, rec["vr"], rec["kw"])
        findings.append(PhiFinding(
            tag=f"({g:04X},{e:04X})", keyword=rec["kw"], vr=rec["vr"],
            category=cat, reason=reason, instances=rec["inst"],
            distinct=len(rec["vals"]), sample=rec["sample"],
            nested=rec["nested"]))
    findings.sort(key=lambda x: (-_RANK[x.category], not x.has_value, x.tag))
    return PhiReport(files_read=read, findings=findings, burned_in=burned)
