# {id} review: architecture

Commit: <the quest head read, or repo:commit>
Verdict: <the design that ends the loop, in one line: delete X, revert round N, rule Y, or split Z>
Date: <YYYY-MM-DD>

A fresh agent on the strongest model writes this when a converge item opens again after a decision.
It reads the whole history: the quest file, every review round, the journal, the rulings and their
design checks. The lead's next `campaign converge` cites this file's commit.

## 1. The blocking rows

The last rounds' blocking rows, one line per round, counted by cause:

| Round | Introduced by the previous fix | Same class, new site | New | Proof gap | Already on main |
|---|---|---|---|---|---|

## 2. The invariant the current shape cannot hold

<One line, then the code that shows why each fix moves the break rather than ending it.>

## 3. The design that ends it

<Deletion first: what to delete or revert, and what that costs. A new mechanism only when no
existing one already holds the invariant. The tests that prove it.>

## 4. What lands now and what splits

<The increment that lands at the current code, and the quests the rest becomes.>

## 5. Process causes

<What in the campaign let the loop run: reviews before evidence, red CI, pre-existing rows, rulings
that added mechanism. One row each, with the change that stops it.>
