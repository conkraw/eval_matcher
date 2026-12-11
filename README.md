# Ward A Evaluation Matcher

Version 0.1.0

This Streamlit app prepares a line-by-line evaluation assignment worksheet from resident rotations, dated team assignments, and hospitalist schedules. The first version implements Ward A.

## Start the app

Use Python 3.11 or newer. Extract the entire ZIP, including the templates folder. From the extracted folder, run:

```bash
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

For Streamlit Community Cloud, put the extracted files in a repository and select `app.py` as the main file. The Excel template must stay at `templates/assignment_workbook.xlsx`. Installation and publishing are not performed by this package.

## The matching workflow

1. Upload the full resident schedule and select the block. The supplied annual schedule is recognized, including continuation rows and partial-block rotations.
2. Upload the wards workbook. When it contains Blue Team and White Team worksheets, those are selected automatically. Other rotations, nights, and setup worksheets are listed as skipped. You can also upload separate team files or add dated manual assignments.
3. Upload the matching hospitalist QGenda export. The supplied Calendar By Staff layout is recognized. More than one file can be loaded if the period spans exports.
4. Review the assignments and download Excel. Include controls which rows are exported. Notes are kept with stable resident-attending-direction identifiers. Filters change the display without changing which rows are selected.

Changing a source, date, or matching rule recalculates the results and clears old review selections and notes. This prevents an earlier review from being applied to a different run.

## Initial Ward A rules

| Setting | Initial value |
| --- | --- |
| Resident rotation names | Ward A, Ward A Intern, Ward A Sr, Ward A Senior |
| Blue Team | Rounder 1 |
| White Team | Rounder 2 |
| Rounder 3 | Excluded |
| Minimum overlap | One shared scheduled day |
| Extra White Team assignment | Sabeen Habib |
| Evaluation directions | Resident evaluates faculty and faculty evaluates resident |
| Weekends | Included within dated assignments |

The minimum-day setting is provisional. Emma's email does not specify a Ward A minimum. The Emergency Medicine requirement to work together more than once has not been applied to Ward A.

The additional White Team assignment comes from Emma's email. It is a policy-based assignment, so the shared-day count stays blank when that attending has no matching QGenda dates.

## What the matcher checks

A scheduled match requires the same date to appear in the resident's Ward A interval, the resident's Blue or White team interval, the selected evaluation period, and the attending's mapped QGenda duty. Each calendar day counts once. Duplicate copies of a duty do not increase the overlap.

The app handles split blocks and a change of team within a block. Conflicting teams, conflicting duties, missing dates, malformed source rows, and unresolved names stay visible for review. Rounder 1 is not confused with Rounder 10. Calendar padding is not treated as attending coverage.

The name matcher recognizes complete names in either First Last or Last, First format. Abbreviations and alternate spellings use saved name mappings. Similar full names remain distinct. A resident missing from a White Team file is not assumed to be on Blue Team.

Rows for a resident with incomplete required coverage start unchecked. They can be inspected, annotated, and included after review. A scheduled pair on known dates may still need review because the resident's full assignment list could be incomplete.

Clinic, weekend, and QGenda footer notes are retained for review. They do not automatically change daily attendance. This version measures scheduled overlap, not verified clinical contact. Explicit overlapping rotation intervals are withheld for review.

## Utilities

The sidebar Utilities section can change:

- Rotation names, team names, and QGenda task labels.
- Minimum shared scheduled days and evaluation directions.
- Additional fixed attending assignments.
- Resident and attending name mappings.
- Column profiles for unfamiliar rectangular exports.
- Saved draft rules for future rotations.

A new rotation draft does not activate a matcher for that rotation. Its matching logic still needs to be implemented and checked.

An import profile records a worksheet, a header row, and the columns that represent each required field. It can recognize a column after its position changes if its header remains the same. A different calendar or card layout may need a new parser. PDF, image, and legacy XLS inputs are outside this version.

## Excel output

| Worksheet | Purpose |
| --- | --- |
| Residents evaluate faculty | One row per resident-attending pair in this direction |
| Faculty evaluate residents | One row per pair in the reciprocal direction |
| Needs review | Missing information, conflicts, and unselected candidate assignments |
| Match detail | Supporting dates, task labels, and source row references |
| Coverage | Expected resident dates and missing team or attending coverage |
| Run settings | Files, matching rules, source notes, and the settings used for the run |

The main worksheets contain Rotation, Team, Resident or Attending, Person to evaluate, Shared scheduled days, Match reason, Status, Entered, and Notes. They have filters and frozen headings. Entered and Notes are available for Emma's entry workflow.

The workbook and CSV are assignment lists for manual entry into New Innovations. They are not a verified New Innovations import format. A direct import can be added after the required New Innovations template and identifiers are supplied.

Excel is a snapshot of one run. Changes to source schedules or rules require a new run in the app. Editing the workbook does not update the app's settings.

## Settings and sessions

Utilities saves settings to `data/settings.json` by default. Set `WARD_A_DATA_DIR` to a persistent directory if your deployment provides one. Use Download settings to keep a backup and restore it through Utilities when needed.

Settings survive app restarts only when the host retains that directory. Streamlit Community Cloud storage can reset during deployment or host restarts, so a downloaded settings backup is the portable copy. This version does not connect to an external archive.

Uploaded schedules and review selections are held in the current browser session. Reloading the browser can require re-uploading them. The app does not send evaluations or write to New Innovations.

## First validation

The supplied annual schedule, combined Block 6 wards workbook, and Block 6 hospitalist export were parsed. Blue and White worksheets were selected automatically. The original White-only CSV and the hospitalist calendar from the adjacent block were also checked to verify the date mismatch behavior.

Targeted automated checks cover date boundaries, year rollover, names, aliases, duplicate rows, team conflicts, missing coverage, fixed assignments, evaluation directions, footer notes, and workbook output. Streamlit AppTest checks covered navigation, settings, review controls, and download preparation. Include selections and notes were checked across reruns, filters, and changed input dates.

For the next operational check, compare one completed block with Emma's prior assignment list. Decide the intended minimum exposure and how weekend coverage and partial clinic days should affect matches before using a whole block's output for routine assignment.

## Tests

The source package includes tests with fictional examples. To run them:

```bash
python -m pip install pytest
python -m pytest -q tests
```

## Next modules

Resident-to-resident evaluations, resident-to-rotation evaluations, night coverage, ED Admit, Ward B, and the other rotations in the original email are not implemented in version 0.1.0. The settings structure leaves room to add each rotation and its rules separately.
