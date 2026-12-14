# Buyers & investors module — test report, 14 Dec 2026

**What was tested:**
- the list, search and board;
- each buyer's record: log a call, note, stage, hand off, tasks, requirements and localities, funding check,
  confirm criteria;
- sending the Franchise & Partnership Models;
- the investor website form.

**How:**
- An automatic walk opened all 32 pages and submitted all 89 forms, as Harika and as the founder. It found no
  crashes.
- New scenario tests in `tests/test_buyer_module.py` and `tests/test_owner_module.py`.
- The live data was checked.

## Problems found and fixed

| # | Problem | Fix |
|---|---|---|
| 1 | **Typed call notes were lost** when a call couldn't be saved (e.g. "Connected" on the only task with no next step). On a phone this means typing it all again. | The outcome, notes, next step and date now come back on the page, ready to finish. This applies to owners too. |
| 2 | **"Task is already closed" and the whole call was lost** if the task picked on the call form had been closed meanwhile (another tab, or a colleague) | The call is saved anyway. |
| 3 | **Franchise & Partnership Models could still be sent to someone who replied STOP**. Only "Do not contact" was checked. | Blocked, with a clear message. |
| 4 | Investor website form never recorded the "you may contact me" tick | Fixed with the owners module (recorded on Submit). |
| 5 | 454 imported buyers showed "Refused / withdrawn" though they never refused; the team had no way to record "agreed on the call" | Fixed with the owners module: they now show "Not given yet", and the call form has a "They agreed…" tick. |

## Live data

| | |
|---|---|
| Active buyers / investors | 755 (754 Harika, 1 Vikas) |
| At stage "New" | 733 |
| No call logged in TeamOS | 733 |
| Calls logged in TeamOS in December | 0. The 605 December notes are all automatic sheet imports. |
| Overdue tasks | 58 |
| Records with no next action | 0 |

The same picture as owners: the team calls from sheets and WhatsApp, not TeamOS, so every buyer looks
"not contacted". The fixes above remove the friction on the call form, but the team needs to start logging calls.
BY-00222 started the investor form but didn't submit, so nothing was changed for that buyer.
