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
| Named waiters | `state_waiters` (campaign.py) | the job ids (full `YYMMDD-HHMMSS-hex6`, or `HHMMSS-hex6`) and CI run ids (`CI run N`, `run N`) the State names, of any quest, task or campaign: live while queued or running |
| Own jobs | the job store, by `--quest`/`--task` tag | live waiters of a State that waits on jobs but names none |
| CI at the head | `ci_waiting`, `ci_stuck` (ci.py) | a run queued or running at the head, listed or not (`unlisted_ci`); one queued past `QUEUE_LIMIT` is the lead's |
| Landing gaps | `landing_gaps(..., final=True, ci=True)`, the list `status` prints under `to land:` | what keeps it from landing: the evidence text the to-do quotes |
| Round at head | `round_at_head` | State ready (or waiting on jobs) set at the head, and a job of the round submitted since |
| Activity | `activity` (campaign.py) | held, working, waiting, or the lead's, with why |
| Closes | the lead's `--close` of a to-do mail (its `settles.todo` token), and the quest's stamp recorded when that mail went out | an item the lead closed, until the quest moves |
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
waiter moves it), **lead** (an item), **closed** (the lead closed the mail that carried it).

| State \ event | named job or run still live | last named waiter ends | State re-dated, same waiters | branch or journal commit | lead closes the mail | mail look, wait return |
|---|---|---|---|---|---|---|
| held | stays held; no item | leaves held: exactly one item (land, review or resume) | stays held; arms nothing | stays held while a waiter is live | nothing to close | lists nothing for it |
| lead (item listed) | | | the item stays; its repeat bound counts on | the item is made again from the new state | closed, with the quest's stamp | due items fire once per `CAMPAIGN_TODO_REPEAT` |
| closed | | | | stamp changes: the item comes back if it still fires, as new | stays closed | omitted from every list, mail and wait; counted on the list's head line |
| working / waiting | | | | | | no item |

The stamp is the quest's branch heads (the quest's and its tasks', in its repository and the
home, where the journal is) and its status, as recorded when the mail carrying the item went out.
A closed item is the lead's answer; the tool never re-sends it while the quest stands still. A
quest not started has no branch to move, so its start and unpark items are never closed: closing
their mail declines nothing (park the quest instead).

## Evidence text

The to-do quotes `landing_gaps` and `status` prints the same call; both read the job store through
`key_links`. A failed `--build` step of a strict or exclusive job is named "its build failed: the
measurement never ran", not a failed measurement.
