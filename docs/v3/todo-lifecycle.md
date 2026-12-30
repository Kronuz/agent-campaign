# The lead's to-do: inputs, items and their lifecycle

`todo()` (`scripts/campaign_tool/todo.py`) makes the one list that `status`, `brief`, every
`wait --commits` return and the worker's mail print. This page names what it reads, what it
proposes, and when each item fires and stops. The rule: an item comes only from the quest's own
state as `status` reads it, through the same functions, in any process, however long it lives.

## Inputs

| Input | Read by | What it answers |
|---|---|---|
| Quest status | `state.json` | planned, active, review, blocked: which items apply at all |
| Journal State | `state_of(journal_text(...))`, the line `status` prints as `journal:` | what the contributor asks for: a round (evidence round, waiting on jobs/CI, ready for review), the lead, the owner, or nothing yet (working, fixing) |
| Named waiters | `waiters` (campaign.py) | the job ids (full `YYMMDD-HHMMSS-hex6`, or `HHMMSS-hex6`) and CI run ids (`CI run N`, `run N`) the State names, of any quest, task or campaign, and CI at the head when it names CI with no run id: live while queued or running. A named job stands for its key: its reruns (jobs with its `key`) are its later attempts |
| Own jobs | the job store, by `--quest`/`--task` tag | waiters only of a State that waits on jobs or CI and names none, beside CI at the head |
| CI at the head | `ci_waiting`, `head_ci`, `ci_stuck` (ci.py) | a run queued or running at the head, listed or not (`unlisted_ci`); one queued past `QUEUE_LIMIT` is the lead's |
| gh's last answers | `kept_answer` (ci.py), `jobs/.gh/waiter-*` | per waiter question (a named run, CI at a head), host-wide: gh's last answer, and since when gh cannot say, cleared by any answer |
| Landing gaps | `landing_gaps(..., final=True, ci=True)`, the list `status` prints under `to land:` | what keeps it from landing: the evidence text the to-do quotes |
| Round at head | `round_at_head` | State ready (or waiting on jobs) set at the head, and a job of the round submitted since |
| Activity | `activity` (campaign.py) | held, working, waiting, or the lead's, with why |
| Closes | the lead's `--close` of a to-do mail (its `settles.todo` token), and the quest's stamp recorded when that mail went out | an item the lead closed, until the quest moves or a waiter its State names ends |
| Light slots | the job store, `drains()` (worker.py) | idle slots beside open hunt rows |

The job store's key listing (`key_links`, jobs.py) is read once per frozen read, not once per
process: the worker and a long `wait --commits` see every job submitted since they started.

## Items

| Item | Fires when | Never while |
|---|---|---|
| start Q | planned, needs met, file set free | |
| unpark Q | blocked, its `until` met | |
| merge Q--T | the task's own jobs passed at its head | the task is held |
| land Q | no landing gap (what `status` prints as "ready to land") | held |
| review Q | active, has lenses, the round exists at the head (`round_at_head`) | held (State names live waiters); a hold (`iterating`) open |
| finish Q | the lead's (`activity`), State ready, the hold closed; says `missing[0]` | held |
| answer Q | the State waits on the lead | an open message to Q is newer than the journal's last commit (`lead_answer`) |
| park Q | the State waits on the owner and nothing runs | |
| resume Q / Q--T | the lead's: its named jobs ended, nothing moved it for `CAMPAIGN_IDLE`, CI stuck, the lead's answer to Q unread past `CAMPAIGN_IDLE`, or the hold keeps a ready State's round open | held |
| slots | at least half the light slots idle, nothing queued, nothing draining (`drains()`), hunt rows open | |

At most one of land, review, finish, answer, park, resume per quest: the first that fires, in
that order.

## Lifecycle of a quest's items

States, per quest or task: **held** (its State waits on jobs or CI and a waiter it names is live,
or, with none named, one of its own jobs or CI at its head), **working** (a contributor at work),
**waiting** (only a live waiter moves it), **lead** (an item), **closed** (the lead closed the mail
that carried it, and the quest's stamp still equals the one recorded when that mail went out).

| State \ event | named job or run still live | last named waiter ends | State re-dated, same waiters | branch or journal commit | lead closes the mail | mail look, wait return | gh cannot answer a waiter | a job the State does not name ends |
|---|---|---|---|---|---|---|---|---|
| held | stays held; no item | leaves held: exactly one item (land, review or resume) | stays held; arms nothing | stays held while a waiter is live | nothing to close | lists nothing for it | stays held: a final answer stays final; one live or never given stays live until `QUEUE_LIMIT` since gh first could not say, then the lead's | stays held: it is no waiter |
| lead (item listed) | | | the item stays; its repeat bound counts on | the item is made again from the new state | closed, with the quest's stamp | due items fire once per `CAMPAIGN_TODO_REPEAT` | the item stays: the waiter keeps its last answer | the item stays |
| closed | stays closed while the stamp holds; a rerun (a named job's key, a run's attempt) changes the stamp, so the item comes back as new once it fires again | the stamp changes (each waiter's outcome is in it, a run's with its attempt): the item comes back as new if it still fires | a journal commit: as the next column | the stamp changes: the item comes back as new if it still fires | nothing to close: a closed item rides in no mail | omitted from every list, mail and wait, and named on the list's head line; still counts toward `escalate_after` and the owner's pill; its record survives looks where the item is absent | stays closed: the stamp keeps the waiter's last answer, never "unknown" | stays closed: the stamp holds only the State's waiters |
| working / waiting | | | | | | no item | stays working: an unanswered waiter makes only a State that waits the lead's, after the working checks | |

The stamp is where the quest stands, recorded when the mail carrying the item went out: its
status, its branch heads (the quest's and its tasks', in its repository and the home, where the
journal is), and what became of each waiter its and its tasks' States have (`waiter_outcomes`,
through `waiters`, the hold's own list): each job a State names and its reruns, live or how it
ended ("gone" once the store has none); each CI run it names, live or how it completed with its
attempt; CI at the head when it names CI with no run id, running or each gate's verdict with its
runs' attempts; and, for a State that waits on jobs or CI and names none, its own jobs and CI at
the head. A close lasts while the stamp holds: until the quest moves or a waiter its State names
ends. A closed record is kept across looks where its item is absent (while its quest is in
flight), so the stamp alone decides, whenever the worker looks. The tool never re-sends a closed
item while the quest stands still; a close silences the mail, never the escalation. A quest not
started has no branch to move, so its start and unpark items are never closed: closing their mail
declines nothing (park the quest instead).

A waiter gh cannot answer (any failure but a 404) is read through `kept_answer`: gh's last answer
when it was final, so a gh error neither ends nor revives a waiter and never changes a stamp; a
live or never-given one stays live until `QUEUE_LIMIT` has passed since gh first could not say
(recorded in `jobs/.gh/waiter-*`, cleared by any answer), then it is the lead's ("CI run N: gh
cannot say (E) since T", "CI at its head: gh cannot say (E) since T"), as a run queued past
`QUEUE_LIMIT` is, and only for a State that waits on jobs or CI; the working checks come first.

Each cell of the closed row, and each gh cell, has its test in tests/test_todo_ci_waiter.py, class
`CloseLifetime`:

| Cell | Test |
|---|---|
| closed: named job or run still live | `test_a_named_run_live_at_a_look_then_red_reopens`, `test_a_rerun_live_at_a_look_then_failed_reopens` |
| closed: last named waiter ends | `test_a_closed_stuck_run_that_ends_red_reopens`, `test_a_closed_resume_whose_rerun_fails_reopens`, `test_a_named_run_rerun_in_place_that_fails_again_reopens`, `test_a_head_ci_rerun_in_place_that_fails_again_reopens` |
| closed: State re-dated, same waiters | `test_a_re_dated_state_reopens_a_closed_item` |
| closed: branch or journal commit | `OneRule.test_a_closed_item_stays_closed_until_the_quest_moves` |
| closed: lead closes the mail | `test_a_closed_item_is_named_and_still_escalates` (no later mail carries it) |
| closed: mail look, wait return | `test_a_closed_record_outlives_a_look_where_its_item_is_absent`, `test_a_closed_item_is_named_and_still_escalates` |
| closed: gh cannot answer a waiter | `test_a_head_ci_blip_keeps_a_close`, `test_a_blip_of_a_named_run_keeps_a_close`, `test_a_blip_of_the_heads_ci_keeps_a_close`, `test_a_head_ci_blip_a_day_on_keeps_a_close`, `test_a_named_run_blip_a_day_on_keeps_a_close`, `test_an_ended_run_stays_ended_a_day_on` |
| closed: a job the State does not name ends | `test_an_unnamed_probe_job_keeps_a_close` |
| held: a named job's rerun live | `test_a_named_jobs_rerun_holds_it` |
| held: gh cannot answer, under the bound | `test_one_blip_of_a_named_run_sends_no_mail`, `test_one_blip_of_the_heads_ci_sends_no_mail` |
| held: gh cannot answer, past the bound | `test_a_named_run_gh_cannot_answer_is_the_leads`, `test_the_heads_ci_gh_cannot_answer_is_the_leads` |
| working: gh cannot answer | `test_a_blip_never_overrides_working`, `test_a_named_run_in_a_working_state` |

## Evidence text

The to-do quotes `landing_gaps` and `status` prints the same call; both read the job store through
`key_links`. A failed `--build` step of a strict or exclusive job is named "its build failed: the
measurement never ran", not a failed measurement.
