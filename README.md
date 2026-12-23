# DICOM Toolkit

A modern, unified replacement for the legacy `DCM*` executables — every old tool
is a tab inside **one** double-click application (`DICOMToolkit.exe`), built on
the maintained [pydicom](https://pydicom.github.io/) /
[pynetdicom](https://pydicom.github.io/pynetdicom/) libraries. It runs **fully
offline**: no data ever leaves the machine except the DICOM associations *you*
initiate to destinations *you* configure.

## What replaced what

| Legacy tool | Now in the app as |
|-------------|-------------------|
| `DCMCEcho.exe` | **C-Echo** tab |
| `DCMSend.exe` | **Send (C-Store)** tab |
| `DCMQueryMove.exe` / `DCMDropMove.exe` | **Query / Move** tab |
| `DCMModify.exe` | **Modify Header** tab |
| `DCMTagLister.exe` | **Tag Lister** tab |
| `DCMSplitMF.exe` | **Split Multiframe** tab |
| `DCMFolderDumper.exe` / `DumpExamData.exe` | **Folder Dump** tab |
| `DCMStoreService` | **Store Receiver** tab (in-app *or* a Windows service) |
| `JDICOM\ModalitySCU` | **Modality SCU** tab (Worklist + MPPS + exam) |
| `custom_code_*.cs` | Anonymize / morph / pixel-blank, all built in |

> `SmartHL7.Sender` is HL7, not DICOM. A minimal **HL7 Sender** tab (send-only,
> MLLP) now covers its common use — see below.

## Beyond the legacy tools

| Tab | What it does |
|-----|--------------|
| **Query / Move** | C-FIND a source, then C-MOVE the picked studies to a destination AE. Results show in a sortable table (Patient Name / ID, Accession, Description, Study Date, Study Time, Modality, Images — click a header to sort; Images numerically, dates/times chronologically), with a substring filter across all columns and Ctrl/Shift multi-select. Query by Patient ID / Accession / Name and a **Study Date** range — *On / From / Until / Range* with calendar pickers (month + year dropdowns, no typing YYYYMMDD). |
| **Echo All (health)** | Ping every saved destination; sortable table (click a column), OK/Fail filter, latency. |
| **Retrieve (C-Get)** | Pull studies to a local folder over one association — no need to register your AE/port on the remote (firewall-friendly). |
| **Storage Commit** | Ask an archive to confirm it stored specific objects (N-ACTION + N-EVENT-REPORT). |
| **Patient / Study / Series Info** | Edit demographics across a loaded study in labelled fields, with live DICOM VR validation. |
| **Enhanced → Classic** | Convert Enhanced CT/MR/PET multi-frame objects to classic single-frame DICOM (functional groups flattened). |
| **Preview** | Render an object's pixels to a thumbnail (grayscale/color, multi-frame) for a visual spot-check. **Open in OHIF viewer** shows everything loaded in the bundled [OHIF](https://ohif.org/) viewer (see below). |
| **Tag Compare** | Diff the DICOM tags of two images, two series, or two studies (representative instance per side): see different / A-only / B-only / same, filter to differences, by tag class, by validity status (valid / error / not-in-IOD / NA), by text, or **⚑ Flag PHI** (identity / quasi / review, same as Tag Lister), and export CSV. Either side may instead be a Tag Lister CSV export (a saved header). |
| **PHI Check** | Scan every tag in a study (sequences included) and flag where patient identity is present: **direct identifiers** (person names, patient/other IDs, accession, DOB), **quasi-identifiers** (instance UIDs, dates/times), and tags needing **review** (removed-as-precaution attributes, private tags, overlay/curve planes, free text). Grounded in the DICOM PS3.15 Basic Profile action tables — the same standard the De-identify tool applies — plus VR and private-tag heuristics. Header-only: it reports `BurnedInAnnotation=YES` as a pixel tripwire but cannot read burned-in text. Filter the view, mask values for screenshots, and export CSV. |
| **QA / Consistency** | Scan a folder for problems (see below). |
| **De-identify Files** | DICOM PS3.15 Basic Profile + the receiver's anonymize/morph/pixel-blank engine. |
| **Make DICOMDIR** | Build a standard-conformant DICOM media file-set (short `DICOM/` tree + a `DICOMDIR` index) from loose files/folders — a copy you can import as DICOM media into a VNA or workstation (e.g. a Merge VNA or Vitrea). Sources are left untouched; any transfer syntax passes through. PACS exports missing type-2 record elements (Study Time/ID, Series/Instance Number) are back-filled, and exotic SOP classes (SR/RT) fall back to generic records so nothing is dropped. Also reachable as **Create DICOMDIR…** in the Tag Lister once a folder is loaded. |
| **Print2PACS** | Send images, PDFs, video, or existing DICOM objects to PACS as a **new series on an existing study**. Drop items, look up the study by accession/patient ID (C-FIND), set the series details, and send (C-STORE). Images/PDF → Secondary Capture; video → encapsulated H.264 (bundled ffmpeg); a dropped DICOM is re-filed onto the study keeping its modality. Replaces the legacy *DCMPrint2PACS* without a virtual printer driver. |
| **Modality SCU** | Query the Modality Worklist, then perform an exam: MPPS In Progress → stamp & send images → MPPS Completed. |
| **HL7 Sender** | Send HL7 v2 (ADT / ORU / ORM) over MLLP to an endpoint saved in Settings (**+ HL7 / MLLP** group), and read the ACK. Paste one message or batch a folder of `.hl7` files; per-type templates; optional MSH timestamp + control-ID refresh on send. (Send-only; mimics SmartHL7.Sender.) |

Most tools accept **folders and `.zip` archives** (dropped or via the buttons) —
zips are auto-extracted to a temp folder and queued, no manual unzip. Large
transfers run in parallel with a progress bar + Cancel.

The left rail groups the tools by task (Network, Files, Modality, HL7, …);
**click a group header to collapse or expand it**, and the app remembers which
groups you left collapsed.

## Validation (QA / Consistency)

Load a folder or zip and scan. Alongside the built-in tag checks
(incongruent / abnormal / missing / duplicate / folder-mismatch), every scan
also reports the **transfer-syntax and SOP-class mix** of the dataset (filter:
*transfer*) — a receiver negotiates a *presentation context* (SOP class +
transfer syntax), so this is the first thing to check when a strict VNA rejects
objects a lenient PACS accepts. Three further opt-in checks cover the axes file
inspection alone can't:

- **IOD conformance** — does each object match the DICOM standard's required
  modules and Type-1/1C/2/2C attributes for its SOP class (via a copy of the
  standard bundled in the exe).
- **C-STORE send-ability** — round-trips each object through a built-in standard
  Storage SCP to catch transfer-syntax / SOP-class problems that would stop a
  real send (e.g. private/unknown SOP classes).
- **Render** — decodes the pixel data and exercises the display pipeline
  (modality + VOI LUT), flagging anything that won't decode. JPEG / JPEG2000 /
  JPEG-LS decode offline via bundled decoders.

Findings are colour-coded, filterable by category, and exportable to CSV.
Everything runs **offline** — no image data leaves the machine.

### Legend — finding categories and violation codes

QA finding **categories**:

| Category | Meaning |
|----------|---------|
| `incongruent` | Attributes that should match within a Patient/Study/Series but differ |
| `abnormal` | Value fails its VR (bad date/number, over-length) — or an unreadable file |
| `missing` | An absent Type-1 identity UID (SOP / Study / Series / SOPClass) |
| `duplicate` | Same `SOPInstanceUID` in more than one file |
| `mismatch` | A folder mixing multiple studies or series |
| `conformance` | IOD conformance violations (codes below) |
| `transfer` | Transfer-syntax / SOP-class mix, and C-STORE send-ability failures |
| `render` | Pixel data won't decode / display |

IOD **conformance** violation codes (against Type 1 / 1C / 2 / 2C / 3 rules):

| Code | Meaning |
|------|---------|
| `TagMissing` | A required attribute is absent |
| `TagEmpty` | A Type-1/1C attribute is present but empty (must have a value) |
| `TagUnexpected` | An attribute present that isn't defined for this IOD (optional/retired extras) — strict validators flag these; real systems usually accept them |
| `TagNotAllowed` | An attribute present that a condition says must be absent |
| `EnumValueNotAllowed` | A value isn't in the allowed enumerated set (e.g. `PatientSex` not M/F/O) |

The **Tag Lister** shows a per-tag status icon: **✓** valid · **✗** error (bad
value, empty-required, or not-allowed) · **⚠** present but not in the IOD
(`TagUnexpected`) · **·** not evaluated. Tick **Check IOD conformance** to drive
the icons from the codes above and list any missing required tags. Both the Tag
Lister and Tag Compare have multi-select **status filters** to show only rows of
a given validity (valid / error / not-in-IOD / NA). Tick **⚑ Flag PHI** (its own
row) to filter the listing to tags that carry patient identity and add a column
marking each — **●** direct identifier · **♦** quasi / linkage · **?** review —
with per-type checkboxes to narrow to just one kind. It uses the same
PS3.15-grounded rules as the PHI Check tool, so you can spot identity inline
without switching tabs.

**Sortable result tables.** Every results list in the app uses one table widget:
Query/Move and Retrieve matches, the Tag Lister and Tag Compare listings, PHI
Check findings, the Modality worklist, Worklist Morph's orders and source
studies, QA findings, Echo All health, Print2PACS study lookup, and the batch
"folders needing attention" list. Click a column header to sort (numbers and
latencies sort numerically, dates chronologically, the rest alphabetically;
click again to reverse), and rows are colour-coded where it helps (validity,
PHI category, diff status, reachability). The query-match tables add a substring
filter and Ctrl/Shift multi-select.

## OHIF viewer

The **Preview** tab's **Open in OHIF viewer** button opens everything you
loaded (every series and study in the file, folder or zip, not just the series
previewed) in [OHIF](https://ohif.org/), a full web DICOM viewer with
window/level, measurements, MPR and multi-series layouts. No PACS or DICOMweb
server is involved:

- The OHIF production build (MIT licence) is bundled in the exe.
- A small web server inside the app, bound to `127.0.0.1` only, serves OHIF and
  the files you loaded. Each file sits behind a random token, so only those
  files are reachable.
- The app builds an OHIF `dicomjson` manifest from the DICOM headers, so OHIF
  gets the study, series and instance metadata without a backend.
- The viewer opens in a chrome-less Edge (or Chrome) `--app` window using its
  own profile under the data folder, or in the default browser if neither is
  installed.

OHIF's AI-segmentation runtime and whole-slide microscopy mode are left out of
the bundle to keep the exe small.

If you ever get **"The OHIF viewer is not included in this build"** (an exe that
was packaged without the viewer), click **⬆ Repair components** in the top bar:
the app reinstalls the latest official build — which bundles the viewer and the
Print2PACS ffmpeg — over the GitHub self-update path, keeping your settings. The
same repair offer appears for any missing optional component, on any version.

## De-identification

The **De-identify Files** tool (same engine as the Store Receiver) offers a
one-click **DICOM PS3.15 Basic Confidentiality Profile**: it empties/removes the
confidentiality-profile attributes, removes private tags, replaces UIDs
consistently across the batch, and stamps the de-identification markers
(`PatientIdentityRemoved=YES`, `DeidentificationMethod`, code `113100`). It is
strict about site identifiers (institution name/address/department/station) by
default, with an optional **retain study dates** toggle for longitudinal use.
The legacy anonymize-by-file / morph / top-left pixel-blanking options remain.

It can also **shift dates** (DOB → 1900-01-01 with age preserved) and run as a
**pipeline** — tick *Then C-STORE output to:* to push the de-identified copies
straight to a PACS/VNA after processing. When a run finishes, **↺ De-identify
another** clears the queue and jumps back to step 1 for the next study, keeping
your options and output folder (no need to restart the app). See the
**[de-identification & anonymization how-to](docs/anonymization-guide.md)** for
profiles, tag selection, date shifting, morphing, and the pipeline.

> ⚠ The Basic Profile is an **attribute** profile — it does **not** remove
> burned-in pixel text. Use the Remove-Image options and/or the **Preview** /
> **QA → Render** checks to catch burned-in PHI.

### Anonymization profiles

Instead of typing pipe-delimited tag lists, pick a saved **profile** at the top
of the De-identify tool, or click **Manage profiles…** to build your own. A
profile bundles the Basic-Profile / retain-dates / remove-private toggles with a
table of per-tag rules, each with an action:

- **Remove** — delete the tag
- **Blank** — keep the tag but empty its value
- **Replace** — set the tag to a fixed value
- **Keep** — exempt the tag from the Basic Profile (do **not** anonymize it)

Add tags by typing the 8-hex tag (the keyword is shown automatically) or from
the **Common tags** menu. Profiles are saved in `anon_profiles.json` in the
git-ignored data folder — they stay on your machine and are never committed.

## Running

- **Users:** double-click `dist\DICOMToolkit.exe`. No Python install required.
- **Developers:**
  ```
  py -3 -m venv .venv
  .venv\Scripts\pip install -r requirements.txt
  .venv\Scripts\python main.py
  ```

## Sharing the exe internally

The whole app is the single `DICOMToolkit.exe` — nothing else needs to travel
with it. To share on an internal drive:

1. Copy **`DICOMToolkit.exe`** to the share (that one file is the whole app).
2. Tell recipients to **copy it to a local, writable folder** (e.g. their
   Desktop) before running — it creates its `DICOMToolkit-data\` beside itself.
3. On first launch Windows **SmartScreen** may warn (unsigned exe): *More info →
   Run anyway*. Some antivirus may need to allowlist a PyInstaller exe.
4. Each person adds their own destinations (Settings). To hand over a shared
   list, use **Settings → Export** and have them **Import** it — don't copy your
   raw `DICOMToolkit-data\` (it also holds your logs/reports).

## Configuration & data

Settings live in a portable `DICOMToolkit-data\` folder next to the exe (falls
back to `%APPDATA%\DICOMToolkit` if that location is read-only):

- `settings.json` — local AE title, appearance, window geometry, worker counts, TLS paths
- `destinations.json` — the address book (name, AE, host, port, **group**, optional **calling AE**)
- `receiver.json` — the Store Receiver config (shared with the Windows service)
- `logs\`, `reports\`, `exams\` — activity log, per-run reports, converted exams

> 🔒 **This folder is git-ignored and never committed.** It holds your site's
> real AE titles, hostnames, and ports — they stay on your machine only. The
> repository ships **no** real destinations.

### Destinations

Add them on the **Settings** tab (**+ PACS / Storage** or **+ Worklist / MPPS**,
**Import** CSV/JSON, or **Import legacy folder** of old `DCM*.csv`). Everything
on the Settings tab **saves automatically** — there's no Save button; a line at
the bottom confirms each change. Two refinements:

- **Group** — *PACS / Storage* (default), *Worklist / MPPS*, or *HL7 / MLLP*.
  Each tool's picker shows only the relevant group: storage tools show storage
  destinations, the Modality SCU's worklist picker shows worklist/MPPS servers,
  and the HL7 Sender shows HL7/MLLP endpoints (which need no AE title — just
  host:port). Destinations sort alphabetically.
- **Calling AE (optional)** — present a specific local AE title to *this*
  destination (e.g. a RIS that only answers a registered modality AE), without
  changing your app-wide My AE Title.
- **Test** — C-ECHO a row right where you're editing it, using the values you've
  typed (even before they're saved), so you can confirm a new destination
  answers without switching to the Echo All tab. (Not for HL7/MLLP endpoints.)

A template is provided at [`destinations.sample.csv`](destinations.sample.csv)
(uses the RFC 5737 documentation range, not real hosts).

## Store Receiver as a Windows service

```
DICOMToolkit.exe service install
DICOMToolkit.exe service start
DICOMToolkit.exe service stop
DICOMToolkit.exe service remove
DICOMToolkit.exe service run     # foreground, for testing
```

The service reads the same `receiver.json`, so what you test in-app is what the
service runs.

### Secure DICOM (TLS)

Each destination has a per-destination timeout and a TLS toggle; client TLS
material (CA trust file + optional client cert/key for mutual TLS) is configured
once under **Client TLS**. The Store Receiver can require TLS (and optionally
mutual TLS) on its listener. Certificate-chain verification against your CA is
enforced; hostname checking is off by design (PACS certs rarely match the IP).

## Offline & privacy

Everything runs on the machine. The DICOM standard used by the conformance
check (parsed to ~2.5 MB of JSON) and the compressed-pixel decoders
(JPEG/JPEG2000/JPEG-LS) are **bundled in the exe** — nothing is downloaded at
runtime, and no image data is ever transmitted except the DICOM associations you
start to destinations you configure. The OHIF viewer is bundled too and
talks only to the app's own `127.0.0.1` server.

## Reporting bugs

A **Report a Bug** button in the status bar opens a dialog for a description +
repro steps and builds a small `bug_report_<timestamp>.zip` in `reports\`
containing only **non-PHI** diagnostics (app version, OS, dependency versions,
and a **PHI-scrubbed** tail of the activity log — no images). It then opens a
pre-addressed email (subject *DICOM Toolkit bug report (vX.Y.Z)*) and reveals
the zip so the reporter can attach it.

The recipient address is **never stored in this public repo**. It is resolved
at runtime from, in order:

1. **Settings → Bug report email** (saved in your local, git-ignored
   `settings.json`);
2. the `DCMTOOLKIT_BUG_EMAIL` environment variable;
3. a build-time value injected from the **`BUG_REPORT_EMAIL`** GitHub Actions
   secret (set it under *Repo → Settings → Secrets and variables → Actions*).
   CI stamps it into the released exe; the secret is never visible in the repo.

If no address is configured, the zip is still created so it can be sent
manually. The reporter always reviews the email before sending.

## Building the exe

```
.venv\Scripts\python scripts\fetch_ohif.py
.venv\Scripts\pyinstaller DICOMToolkit.spec --noconfirm --clean
```

`fetch_ohif.py` downloads the pinned OHIF build (`@ohif/app` on npm,
SHA-512-checked) into `assets/ohif-viewer/`. That folder is not in git. The
release workflow runs the script before building. The exe still builds without
it; the OHIF button then explains how to add it.

Produces `dist\DICOMToolkit.exe` (single file; includes the bundled DICOM
standard + pixel decoders, ~40 MB, plus the OHIF viewer, ~50 MB uncompressed).

## Updates (self-update)

The built exe can update itself from GitHub Releases:

- On launch it quietly checks the latest release; if a newer version exists, an
  **⬆ Update to vX.Y.Z** button appears in the status bar. There's also a
  **Check for updates** button in Settings.
- Clicking it downloads the new exe (SHA‑256 verified) and swaps it in, then
  reopens on the new version. **Your `DICOMToolkit-data\` (settings,
  destinations, logs) is left untouched** — it lives beside the exe, not inside
  it.
- Only HTTPS **GET** requests to GitHub are made — nothing is ever uploaded.
  Offline or firewalled machines simply skip the check (no errors) and keep
  their version.

> The downloaded exe is unsigned, so Windows SmartScreen may prompt again.

### Releasing a new version (maintainer)

Releases are driven by the **commit message** — no buttons, no manual tags.
Put the marker in a commit's **subject line** (the first line) on `main` and CI
([`.github/workflows/release.yml`](.github/workflows/release.yml)) bumps the
version, builds the exe on a Windows runner, and publishes it as a Release that
every installed app then offers via self-update:

```
git commit -m "fix rescale slope flattening [release]"        # patch -> vX.Y.(Z+1)
git commit -m "add stack splitting [release minor]"           # minor -> vX.(Y+1).0
git commit -m "new config format, breaking [release major]"   # major -> v(X+1).0.0
git push
```

- **No `[release]` marker → nothing is built.** You stay in control: ordinary
  commits never reach users; only a commit you mark cuts a release.
- The version number is computed automatically from the last release tag and the
  bump you asked for (default `patch`), stamped into the build, SHA‑256'd, and
  attached (`DICOMToolkit.exe` + `.sha256`) with auto‑generated notes.
- A manually pushed `vX.Y.Z` tag still triggers a build too (fallback).

## Testing

```
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
```

The suite (`tests/`) covers the engines offline with synthetic data and
throwaway localhost SCPs — file/zip ops, Enhanced→Classic, the QA checks
(conformance / send-ability / render), de-identification, network round-trips
(echo / store / worklist / MPPS), and the model + import/export.

## Project layout

```
dcmtoolkit/
  paths.py, config.py, model.py, logging_setup.py, importer.py
  net/      scu.py (echo/send/find/move/get/commit), scp.py (receiver),
            mwl.py (worklist), mpps.py, selftest.py (C-STORE send-ability)
  store/    naming.py (folder formats), processing.py (anon/morph/PS3.15/pixel)
  tools/    fileops.py, dicomtags.py, qa.py, conformance.py, render.py,
            enhanced.py (Enhanced→Classic), modality.py (exam stamping),
            ohif.py (local OHIF viewer server + dicomjson manifest)
  gui/      app.py + panels_*.py
  service.py
assets/dicom-standard/   bundled DICOM standard JSON (conformance)
assets/ohif-viewer/      OHIF build (fetched by scripts/fetch_ohif.py, not in git)
tests/                   pytest suite
main.py                  entry point
DICOMToolkit.spec        PyInstaller build
```
