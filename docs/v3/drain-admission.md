# drain-admission A4: why built drains wait while their turn is open

## The cause

The worker's starved rule cuts every drain turn after its first drain, because it counts as starved
the light work that waits for a built drain's build slot. That light work waits for the drains, not
for the machine; cutting the turn on its behalf delays the drains it waits for, so it stays starved
and cuts the next turn too. Each turn admits one drain, then light work has a 20-minute stretch, then
the next turn waits for the light work that stretch started.

The rule, in `plan` (scripts/campaign_tool/worker.py at agent-campaign:41a91d5):

- `starved` is queued light work of priority 1 or more, not a drain's, queued longer than
  DRAIN_TURN (3600 s), whose `--after` jobs are done. It does not ask whether the job's slot holds it
  (`held`), which `wanting`, the fair-share set beside it, already excludes.
- A built drain keeps its build slot while it waits for its hold (`busy` is the slots of the running
  and the built jobs), so every light job queued in that slot is `held` until the drain runs.
- When `starved` is not empty, a drain turn is open, no drain runs, and a drain ended in this turn,
  the turn becomes a light stretch until that drain's end plus DRAIN_WAIT (1200 s).

The two rules come from different rounds: the starved rule (agent-campaign:785093e, 2026-11-10)
predates built drains keeping their slot (agent-campaign:c3de9d0, 2026-11-18); `wanting` learned
to leave held work out (agent-campaign:51faab2, 2026-11-24), `starved` did not.

The lead's first lead is refuted: `heavy` counts only running views, and `phases` turns a built
drain into a queued view of its hold, so a built drain never makes `heavy` true. On the snapshot
below `heavy` is false and the running views at a heavy level are none.

## The store evidence, 2026-12-07

A read-only snapshot of the job store at 02:38:25 (1796639905), run through the installed plan
(the dotfiles install of agent-campaign:41a91d5, identical to the quest's base):

- Six built strict drains wait for admission: 261206-223716-38662c, 261206-224332-470f32,
  261207-000013-0f6e12, 261207-011006-adaf81, 261207-014553-39a794, 261207-020828-ddb27e. A drain
  turn is open (opened 02:27:18, until 03:27:18, since 22:28:29). One light job runs:
  261207-021937-99f5c3, `python3 tests/run.py -j 4`, expected 3047 s, started 02:27:08.
- The plan starts nothing. With 99f5c3 left out it admits 261207-014553-39a794 (phase run). So at
  this instant the drains wait for one light hold, as quiet would make them wait anyway.
- 22 queued light jobs are starved, and all 22 are held by a built drain's slot: 1 behind 0f6e12
  (detent-journal-found-power-atomic), 4 behind 470f32 (detent-completion-darwin-aio-wake), 17
  behind adaf81 (detent-voter-read-freshness).

The cut, replayed: the store rebuilt as it stood at 02:07:20, four seconds after the drain
261207-014557-e9b65b ended (02:07:16.09), with the turn open since the stretch before it ended
(01:28:28, inferred: `.window` keeps only the current turn). The plan returns a light stretch until 1796639236.09, e9b65b's end plus 1200 s. The
live `.window` shows the next turn opened at 1796639238.06, the worker's next tick after it.

Every drain admitted from 22:50 to 02:38 ran alone in its batch (`batch.jobs` 1): b8b407 at 23:46,
9062ed at 00:37, c24b88 at 00:52, edce23 at 01:05, e9b65b at 02:04. Each next turn opened when the
stretch after the last drain ended: 38662c was claimed at 01:28:27.6, one second after edce23's end
plus 1200 s (01:28:26.3).

Within a turn the drains then wait for the light work the stretch started. The 01:28 turn admitted
its drain at 02:04: 261207-011204-b02aca (a 46-minute suite started at 01:12, in the stretch) ran
to 01:58, and the light work that filled the lull beside it, expected to end before it, ran past
its expectation (261207-013049-0894a8: expected 1420 s, ran 1692 s, to 02:04:10). The 02:27 turn
waits for 99f5c3, started ten seconds before the stretch ended: DRAIN_HOLD lets light work that
ends within four hours of a drain's due start before it.

## The sampler's numbers

Job 261202-104751-6d6565 sampled the host every minute for 12 h on 2026-12-02 (690 samples,
`a1/out/samples.csv`):

- A heavy job ran in 125 samples (18.1%), while a median 13 built drains waited; load median 8.4.
- In 386 of the 565 samples with no drain running, built drains waited; light work ran in 384 of
  them, with a median 42 light jobs queued.

That is the shape the cut makes: drains wait for light work started in a stretch, one drain runs,
and light work has the host again.

## The fix

`starved` counts only light work that waits for the machine, and counts its wait from when it could
first take it:

- It reads `waits_for_host`, the predicate `wanting` reads: not a drain's build, not held by its
  slot (a built drain's, a running job's), and not kept back because it would outlast a queued drain
  (a soak, whose wait a cut only lengthens).
- Its wait runs from `free_since`: the latest of its submit, the end of the last job in its slot, and
  the ends of its `--after` jobs. A light job its drain just freed waited for that drain, not for the
  turn; counted from its submit it would cut the turn after its drain, one drain per turn again.

The effect, in `tests/queue_sim.py --drains` (eight built drains of 4 minutes, two light jobs in
each one's slot, beside a stream of another campaign's light work): at agent-campaign:41a91d5 the
drains take one turn each, 28 minutes apart, 186 minutes from the first hold to the last end; with
the fix all eight run in 40 minutes, back to back except the batch's one light-first yield after the
sixth (5 minutes).

## The rule now

The drain-starve quest replaced the starved rule, its light stretch, `outlasts` and DRAIN_HOLD with
one order by readiness (`plan`'s docstring in scripts/campaign_tool/worker.py states it and its
bounds; tests/test_drain_starve.py tests them):

- A drain is ready at R, its submit or the end of its `--after` jobs, and due at D = R + DRAIN_WAIT,
  whatever drain ran since.
- Before D, light work ready before R (`free_since`) goes ahead of the drain whatever its length;
  light work ready after R starts only if expected to end by max(D, the running work's end).
- From D, no light job that has not started goes ahead of a due drain. A due drain waits at most for
  the work running at D to end, plus one batch cap's yield per BATCH_JOBS drains ahead of it: after
  BATCH_JOBS drains or BATCH_MINUTES back to back, the light work one tick starts goes first, each job
  expected to end within YIELD_SECONDS (2 h) of the running work's end.
- Light work waits at most one drain turn (DRAIN_TURN) once a drain is due: the batch cap ends each
  run of back-to-back drains, and the light work queued before them starts then.

The turn's fair share by campaign, DRAIN_WAIT and DRAIN_TURN are unchanged.
