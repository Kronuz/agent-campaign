# {id} review: {lens}

Commit: <the full commit reviewed, or repo:commit>
Verdict: <APPROVE | APPROVE pending J1 J2 | CHANGES | REJECT>
Date: <YYYY-MM-DD>

APPROVE: lands as is, at this commit's code, with no blocking finding. CHANGES: lands once each
blocking finding's fix and its test pass the suite at the fixed commit; with only nits, an APPROVE.
REJECT: the approach is wrong; the quest is re-planned. APPROVE pending J1 J2: an APPROVE once the
named jobs pass (a fails-without job by failing); the tool settles it, CHANGES naming a job that does
not pass, and reads it pending until then. A job still running is never a gap, nor a CHANGES. A
re-check after an APPROVE covers the diff since that APPROVE's commit; a new class outside the diff is
a new quest or a hunt row, not a CHANGES.

## Evidence I relied on

<Job ids whose results I accepted, and why they are enough.>

## What I checked myself

<Probe jobs; scripts under `.scratch/{campaign}/review-{id}-{lens}/`, to rerun on a fix.>

## Findings

| ID | Blocking | Kind | Introduced | Finding | Evidence | Fix | Class | Regression |
|---|---|---|---|---|---|---|---|---|

Blocking: yes or no. Kind: defect (wrong behavior), gap (unproven claim or missing test), nit. A
failing probe is blocking until root-caused to a finding whose fix has a fails-without test. A
finding that would remove or narrow user-visible behavior offers options, including keeping it,
and is never blocking. Introduced: `this branch` or `main`, required on a blocking row; a `main` row
blocks nothing and is listed as a hunt candidate, a hunt row for the lead. Class: the invariant the
finding belongs to, in a few words; a blocking finding whose Class an earlier round on this lens had
opens the converge item at once. Regression: the round whose fix introduced it, "" when it was always
there.

## Not run

<What I did not check, so nobody assumes I did. A suspicion here is the next round's required probe:
the to-do names it.>
