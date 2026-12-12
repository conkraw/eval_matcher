# Pediatric Evaluation Matcher

Version 0.5.0

This Streamlit app prepares simple evaluation assignment lists for Ward A and Peds Emergency Medicine. Choose the rotation in the sidebar. Ward A includes evaluations between residents and faculty and resident peer evaluations. Peds EM includes resident evaluations of faculty and faculty evaluations of residents.

## Start the app

Use Python 3.11 or newer. Extract the entire ZIP, including the templates folder. From the extracted folder, run:

```bash
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

For Streamlit Community Cloud, put the extracted files in a repository and select `app.py` as the main file. Include the entire templates folder. Ward A uses `templates/simple_assignment_workbook.xlsx` and the optional `templates/assignment_workbook.xlsx`. Peds EM uses `templates/peds_em_assignment_workbook.xlsx`. Installation and publishing are not performed by this package.

## Peds EM workflow

Choose Peds EM in the sidebar, then work from left to right:

1. Upload the full resident rotation schedule and choose the block. A master schedule already loaded for Ward A is available here. The master identifies the local resident roster and each resident's Peds EM dates.
2. Upload the resident QGenda shifts. The app reads the Calendar By Staff assignments and links the names in Schedule Notes to the exact date, staff placeholder, and task. A note from another date is never reused to fill an unnamed shift.
3. Upload the faculty QGenda shifts. Task labels identify whether each file contains residents, faculty, or both. Either upload step can accept a combined export. Repeated assignments across files are counted once.
4. Review the assignments and download Excel. Include controls the exported rows. Filtering the display does not change selections. The standard workbook contains only the two evaluation lists, with three columns: rotation, evaluator, and person being evaluated.

The Peds EM and Ward A flows retain their own dates, shift inputs, review selections, and notes. The resident master and saved name mappings are shared. Changing the Peds EM rules does not clear Ward A inputs.

### Peds EM matching rules

The starting rule requires at least two separate resident shifts with the same faculty member, following Emma's instruction to match people who work together more than once. Each shared resident shift must have at least one minute of overlap. These thresholds are editable in Utilities. Two assignments that meet only at a handoff time have no overlap.

Resident shifts must start within the selected block and within that resident's Peds EM rotation in the annual schedule. A shift starting on the final day can continue into the next morning. Keep the following day's faculty coverage in the upload to match those hours. Faculty shifts are compared using their actual time intervals, including overnight duties and the intentionally overlapping evening roles.

The default resident task labels are Peds Res 6a-3p, 9a-6p, 2p-11p, 5p-2a, and 10p-7a. The default faculty labels are Peds Day 6a-2p, Peds Eve A 2p-10p, Peds Eve B 3p-11p, and Peds ON 10p-6a. Utilities can change these labels when QGenda changes. The times in the task labels determine shift hours.

Duplicate uploads and multiple faculty duty segments during the same resident shift do not create extra shared shifts. Overlap minutes are counted once for the pair. Every qualifying resident-attending pair produces one assignment in each enabled evaluation direction. No Peds EM resident-to-resident assignments are created.

Only residents identified by the master roster and its Peds EM dates are matched. Other trainees in the Emergency Medicine export are excluded from the local assignment list. Complete names and explicit saved aliases are accepted. Partial or conflicting names require review.

An unnamed local Peds OSR shift remains visible in Resident names to confirm. Choose the exact date and shift, then select a resident from the master schedule. The correction is saved for that shift only and can be removed. Do not create a global name mapping from Peds OSR to a person because the placeholder represents different residents across shifts.

Missing shifts or coverage remain visible for review while independently supported matches stay selected. Pairs that depend on ambiguous assignments start unchecked. The overlap details in the app and optional CSV show the supporting intervals, including pairs that fall below the shared-shift minimum.

### Peds EM source check

The supplied resident-only and combined faculty exports were inspected. Resident names appear in the footer Schedule Notes rather than native Excel comments. Three Block 6 local slots lack a resident note: November 27, 5p-2a, December 8, 2p-11p, and December 9, 2p-11p. These remain for manual identification. December 14 resident shifts belong to the following block, while December 14 faculty coverage may still support a December 13 overnight resident shift.

## Ward A workflow

1. Upload the full resident schedule and select the block. The supplied annual schedule is recognized, including continuation rows and partial-block rotations.
2. Upload the wards workbook. The app reads Blue Team, White Team, Night Team, and Night ED Admit worksheets from the same file. Saturday night cross-cover is recognized and can be included through Utilities. Other rotations and setup worksheets are not matched. You can also upload separate team files or add dated manual assignments.
3. Upload the matching hospitalist QGenda export for attending evaluations. The supplied Calendar By Staff layout is recognized. More than one file can be loaded if the period spans exports. When only resident-to-resident evaluations are enabled, the app can proceed directly from Teams to Review.
4. Review the assignments and download Excel. Include controls which rows are exported. Notes are kept with stable evaluator, person-to-evaluate, and direction identifiers. Filters change the display without changing which rows are selected. The Resident filter finds either resident in a resident-to-resident assignment.

Changing a source, date, matching rule, or app version recalculates the results and clears old review selections and notes. This prevents an earlier review from being applied to a different run.

## Initial Ward A rules

| Setting | Initial value |
| --- | --- |
| Resident rotation names | Ward A, Ward A Intern, Ward A Sr, Ward A Senior |
| Blue Team | Rounder 1 |
| White Team | Rounder 2 |
| Rounder 3 | Excluded |
| Minimum overlap for attending evaluations | One shared scheduled day |
| Minimum overlap for resident-to-resident evaluations | One shared scheduled day on the same team |
| Extra White Team assignment | Sabeen Habib |
| Evaluation directions | Resident evaluates faculty, faculty evaluates resident, and resident evaluates resident |
| Weekends | Included within dated assignments |
| Night resident rotation names | NH, NO, Nights, Night Float, Night ED Admit |
| Hospitalist night task | Night Call, including Night Call 9p-7a |
| Minimum night overlap | One shared scheduled night, with separate faculty and peer thresholds |
| Night peer groups | Same service: Gen Peds or Subspecialty, with Night ED Admit kept separate |
| Saturday night cross-cover | Recognized, with inclusion controlled in Utilities |

The exposure thresholds are provisional and can be changed independently. Emma's email does not specify a Ward A minimum. The Emergency Medicine requirement to work together more than once has not been applied to Ward A.

The additional White Team assignment comes from Emma's email. It is a policy-based assignment, so the shared-day count stays blank when that attending has no matching QGenda dates.

## Night call

Night call uses the dated Night Team and Night ED Admit assignments, the recognized night rotation intervals in the resident schedule, and the hospitalist Night Call duty in QGenda. A daytime Blue or White assignment does not create a night match. Night resident-to-faculty and faculty-to-resident evaluations use the same night exposure dates. The fixed White Team attending rule is not applied to nights.

The Night Team sheet separates Gen Peds and Subspecialty service. Senior service assignments and interns' dated service changes are read from the workbook. Resident-to-resident night matches initially stay within those service groups. Utilities can instead match everyone on the Night Team during overlapping dates. Night ED Admit remains a separate group. Night peers do not depend on attending coverage.

Each QGenda date identifies the night starting on that date. A 9p-7a duty is counted once, on its listed start date. The daytime weekend exclusion does not remove night assignments. Minimum shared-night thresholds are adjustable independently of the daytime thresholds.

Saturday cross-cover uses explicitly dated assignments when enabled. These can occur while the resident is on a different main rotation. Valid dated replacements prevent the regular night team from being counted in the replaced service and role. Inconsistent or missing cross-cover dates are flagged for review. The supplied Block 6 sheet labels November 29 as Saturday even though it is Sunday, so that date is retained for review and is not silently changed to November 28.

## What the daytime matcher checks

A scheduled attending match requires the same date to appear in the resident's Ward A interval, the resident's Blue or White team interval, the selected evaluation period, and the attending's mapped QGenda duty. Each calendar day counts once. Duplicate copies of a duty do not increase the overlap.

Resident-to-resident matches require both residents to have recognized Ward A rotation dates and dated assignments to the same team on the same days. Blue residents match with Blue residents, and White residents match with White residents. Each qualifying pair creates two assignments, one in each direction. Residents never evaluate themselves. Residents who serve on the same team in different parts of the block do not match unless their dates overlap. No PGY or supervisory-role restriction is applied.

Resident-to-resident matches do not use QGenda. Missing attending coverage cannot invalidate otherwise complete resident-to-resident matches. Missing or conflicting rotation/team dates for either resident still require review. Shared dates are counted once even when a pair changes teams together or source rows are duplicated.

The app handles split blocks and a change of team within a block. Conflicting teams, conflicting duties, missing dates, malformed source rows, and unresolved names stay visible for review. Rounder 1 is not confused with Rounder 10. Calendar padding is not treated as attending coverage.

The name matcher recognizes complete names in either First Last or Last, First format. Abbreviations and alternate spellings use saved name mappings. Similar full names remain distinct. A resident missing from a White Team file is not assumed to be on Blue Team.

Known resident-attending matches remain selected when other dates in the QGenda schedule are missing. The missing dates still appear in the review list and coverage report, so the complete assignment list may need additions. No attending is inferred for an uncovered date. This applies to daytime and night call.

Rows affected by unresolved names, conflicting assignments, malformed sources, or incomplete resident/team dates still start unchecked. They can be inspected, annotated, and included after review. Attending coverage and resident-to-resident coverage are assessed separately.

Clinic, weekend, and QGenda footer notes are retained for review. They do not automatically change daily attendance. This version measures scheduled overlap, not verified clinical contact. Explicit overlapping rotation intervals are withheld for review.

## Utilities

The sidebar Utilities section can change:

- Rotation names, team names, and QGenda task labels.
- Separate minimum shared scheduled days for attending and resident-to-resident evaluations, and the enabled evaluation directions.
- Additional fixed attending assignments.
- Night rotation names, hospitalist Night Call task labels, minimum nights, peer groups, and Saturday cross-cover inclusion.
- Peds EM resident and faculty task labels, rotation names, shared-shift and minute thresholds, and evaluation directions.
- Resident and attending name mappings.
- Column profiles for unfamiliar rectangular exports.
- Saved draft rules for future rotations.

A new rotation draft does not activate a matcher for that rotation. Ward A and Peds EM are implemented. Other drafts still need matching logic and validation.

An import profile records a worksheet, a header row, and the columns that represent each required field. It can recognize a column after its position changes if its header remains the same. A different calendar or card layout may need a new parser. PDF, image, and legacy XLS inputs are outside this version.

## Ward A Excel output

Download Excel produces a simple workbook with one row per selected assignment. It has four columns: Rotation, Team, the person completing the evaluation, and the person being evaluated. Rows are sorted by team and then by name.

| Worksheet | Purpose |
| --- | --- |
| Residents evaluate faculty | One row per resident-attending pair in this direction |
| Faculty evaluate residents | One row per pair in the reciprocal direction |
| Residents evaluate residents | One row for each resident evaluating another resident on the same team |

The simple workbook has filters and frozen headings. It does not include shared-day counts, matching reasons, source details, settings, or review worksheets. A short note identifies assignments still awaiting review in the app. Unchecked assignments stay out of the list.

The collapsed Detailed downloads section provides the full report and a detailed CSV when needed. The detailed workbook retains the original assignment columns plus Needs review, Match detail, Peer match detail, Coverage, and Run settings worksheets. Use those reports to trace a match or investigate a missing assignment. Review notes remain available in the app and detailed report.

The workbook and CSV are assignment lists for manual entry into New Innovations. They are not a verified New Innovations import format. A direct import can be added after the required New Innovations template and identifiers are supplied.

Excel is a snapshot of one run. Changes to source schedules or rules require a new run in the app. Editing the workbook does not update the app's settings.

## Settings and sessions

Utilities saves settings to `data/settings.json` by default. Set `WARD_A_DATA_DIR` to a persistent directory if your deployment provides one. Use Download settings to keep a backup and restore it through Utilities when needed.

Older settings are upgraded when loaded or restored. Existing rules and mappings are retained. Version 0.1 settings gain resident-to-resident controls, settings from before version 0.4 gain night-call controls, and settings from before version 0.5 gain Peds EM controls. Once those settings exist, the app preserves your selections and thresholds, including decisions to disable peer or night evaluations. Settings continue to use schema version 1.

Settings survive app restarts only when the host retains that directory. Streamlit Community Cloud storage can reset during deployment or host restarts, so a downloaded settings backup is the portable copy. This version does not connect to an external archive.

Uploaded schedules and review selections are held in the current browser session. Reloading the browser can require re-uploading them. The app does not send evaluations or write to New Innovations.

## First validation

The supplied annual schedule, combined Block 6 wards workbook, and Block 6 hospitalist export were parsed. Blue and White worksheets were selected automatically. The original White-only CSV and the hospitalist calendar from the adjacent block were also checked to verify the date mismatch behavior.

Targeted automated checks cover date boundaries, year rollover, names, aliases, duplicate rows, team conflicts, missing coverage, fixed assignments, evaluation directions, footer notes, and workbook output. Resident-to-resident checks cover same-team overlap, reciprocal assignments, self-exclusion, team changes, independent thresholds, and independence from attending coverage. Night checks cover service changes, dated cross-cover, malformed dates, Night Call task selection, separate overlap thresholds, and independence from the daytime weekend setting. Streamlit AppTest checks covered navigation, settings, review controls, download preparation, optional Saturday cross-cover, night team filters, and files containing only night assignments. Include selections and notes were checked across reruns, filters, and changed input dates.

For the next operational check, compare one completed block with Emma's prior assignment list. Decide the intended minimum exposure and how weekend coverage and partial clinic days should affect matches before using a whole block's output for routine assignment.

## Tests

The source package includes tests with fictional examples. To run them:

```bash
python -m pip install pytest
python -m pytest -q tests
```

## Next modules

Resident-to-rotation evaluations, daytime ED Admit, Ward B, and the other rotations in the original email are not implemented in version 0.5.0. The settings structure leaves room to add each rotation and its rules separately.
