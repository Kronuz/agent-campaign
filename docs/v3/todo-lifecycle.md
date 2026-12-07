# The lead's to-do: inputs, items and their lifecycle

`todo()` (`scripts/campaign_tool/todo.py`) makes the one list that `status`, `brief`, every
`wait --commits` return and the worker's mail print. This page names what it reads, what it
proposes, and when each item fires and stops. The rule: an item comes only from the quest's own
state as `status` reads it, through the same functions, in any process, however long it lives.

## Inputs

| Input | Read by | What it answers |
|---|---|---|
| Quest status | `state.json` | planned, active, review, blocked: which items apply at all |
| Journal State | `state_of(journal_text(...))`, the line `status` prints as `journal:` | what the contributor asks for: a round (ready for review, waiting on jobs/CI), the lead, the owner, or nothing yet (working, fixing) |
| Named waiters | `state_waiters` (campaign.py) | the job ids (full `YYMMDD-HHMMSS-hex6`, or `HHMMSS-hex6`) and CI run ids (`CI run N`, `run N`) the State names, of any quest, task or campaign: live while queued or running; a run gh cannot answer for is the lead's |
| Own jobs | the job store, by `--quest`/`--task` tag | live waiters of a State that waits on jobs but names none |
| CI at the head | `ci_waiting`, `ci_unanswered`, `ci_stuck` (ci.py) | a run queued or running at the head, listed or not (`unlisted_ci`); one queued past `QUEUE_LIMIT`, or one gh cannot answer for that the State names, is the lead's |
| Landing gaps | `landing_gaps(..., final=True, ci=True)`, the list `status` prints under `to land:` | what keeps it from landing: the evidence text the to-do quotes |
| Round at head | `round_at_head` | State ready (or waiting on jobs) set at the head, and a job of the round submitted since |
| Activity | `activity` (campaign.py) | held, working, waiting, or the lead's, with why |
| Closes | the lead's `--close` of a to-do mail (its `settles.todo` token), and the quest's stamp recorded when that mail went out | an item the lead closed, until the quest moves or a waiter ends |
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
| answer Q | the State waits on the lead | |
| park Q | the State waits on the owner and nothing runs | |
| resume Q / Q--T | the lead's: its named jobs ended, nothing moved it for `CAMPAIGN_IDLE`, CI stuck, or the hold keeps a ready State's round open | held |
| slots | at least half the light slots idle, nothing queued, nothing draining (`drains()`), hunt rows open | |

At most one of land, review, finish, answer, park, resume per quest: the first that fires, in
that order.

## Lifecycle of a quest's items

States, per quest or task: **held** (its State waits on jobs or CI and one it names, or with none
named one of its own, is live), **working** (a contributor at work), **waiting** (only a live
waiter moves it), **lead** (an item), **closed** (the lead closed the mail that carried it, and
the quest's stamp still equals the one recorded when that mail went out).

| State \ event | named job or run still live | last named waiter ends | State re-dated, same waiters | branch or journal commit | lead closes the mail | mail look, wait return |
|---|---|---|---|---|---|---|
| held | stays held; no item | leaves held: exactly one item (land, review or resume) | stays held; arms nothing | stays held while a waiter is live | nothing to close | lists nothing for it |
| lead (item listed) | | | the item stays; its repeat bound counts on | the item is made again from the new state | closed, with the quest's stamp | due items fire once per `CAMPAIGN_TODO_REPEAT` |
| closed | stays closed while the stamp holds; a waiter new since the mail (a rerun) changes the stamp, so the item comes back as new once it fires again | the stamp changes (each waiter's outcome is in it): the item comes back as new if it still fires | a journal commit: as the next column | the stamp changes: the item comes back as new if it still fires | nothing to close: a closed item rides in no mail | omitted from every list, mail and wait, and named on the list's head line; still counts toward `escalate_after` and the owner's pill; its record survives looks where the item is absent |
| working / waiting | | | | | | no item |

The stamp is where the quest stands, recorded when the mail carrying the item went out: its
status, its branch heads (the quest's and its tasks', in its repository and the home, where the
journal is), and what became of every waiter it has (`waiter_outcomes`): each job its and its
tasks' States name ("gone" once the store has none) and each job tagged for it, live or how it
ended; each CI run the States name (live, stuck, completed with its conclusion, gone, or unknown
when gh cannot say); and CI at its head (running, unknown, or its verdict). A close lasts while
the stamp holds: until the quest moves or a waiter ends. A closed record is kept across looks
where its item is absent (while its quest is in flight), so the stamp alone decides, whenever the
worker looks. The tool never re-sends a closed item while the quest stands still; a close silences
the mail, never the escalation. A quest not started has no branch to move, so its start and
unpark items are never closed: closing their mail declines nothing (park the quest instead).

Each cell of the closed row has its test in tests/test_todo_ci_waiter.py, class `CloseLifetime`:

| Closed row cell | Test |
|---|---|
| named job or run still live | `test_a_named_run_live_at_a_look_then_red_reopens`, `test_a_rerun_live_at_a_look_then_failed_reopens` |
| last named waiter ends | `test_a_closed_stuck_run_that_ends_red_reopens`, `test_a_closed_resume_whose_rerun_fails_reopens` |
| State re-dated, same waiters | `test_a_re_dated_state_reopens_a_closed_item` |
| branch or journal commit | `OneRule.test_a_closed_item_stays_closed_until_the_quest_moves` |
| lead closes the mail | `test_a_closed_item_is_named_and_still_escalates` (no later mail carries it) |
| mail look, wait return | `test_a_closed_record_outlives_a_look_where_its_item_is_absent`, `test_a_closed_item_is_named_and_still_escalates` |

A waiter gh cannot answer (a named CI run or the head's CI a State names, any failure but a 404)
is never counted as ended: like a run queued past `QUEUE_LIMIT`, it is the lead's at once
("CI run N: gh cannot say (E)", "CI at its head: gh cannot say (E)").

## Evidence text

The to-do quotes `landing_gaps` and `status` prints the same call; both read the job store through
`key_links`. A failed `--build` step of a strict or exclusive job is named "its build failed: the
measurement never ran", not a failed measurement.
