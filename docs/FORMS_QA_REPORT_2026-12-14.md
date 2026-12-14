# Forms test report — 14 Dec 2026

**What was tested:** the customer forms, end to end, at every stage from "new lead" to "answers on the record".
**How:** 25 automatic scenario tests (`tests/test_form_journeys.py`) and a real browser on a phone-size screen
(375 × 812). The live database was also checked to see how real customers have used the forms.

## Summary

| | |
|---|---|
| Scenarios tested | 25 automatic + 3 live browser checks |
| Problems found | 5 (1 serious, 2 medium, 2 small) |
| Problems fixed | 5 |
| Full test suite | see the deploy note at the end |

**The most important finding:** form links have been sent to 53 real people. Customers opened 5 of them, only 1
was saved, and **none were submitted**. The form only saved when the customer pressed a button. When they closed
WhatsApp's browser half-way, every answer they had typed was lost. The form now saves by itself.

## Problems found and fixed

| # | Problem | Who it hit | Fix |
|---|---|---|---|
| 1 | **Serious:** answers typed but not saved with a button were lost when the page closed | Every customer who stopped half-way | The form saves by itself: 3 seconds after typing, on each Next/Back, and when the page is closed or the phone is locked. The page says "Your answers are saved automatically as you type" (also in Telugu). |
| 2 | **Medium:** "Link not recognised" right after a reminder was sent (your screenshot) | Anyone tapping within ~2 minutes of the 8:30 am reminders | Fixed and deployed earlier today. The link is saved before the message goes out. |
| 3 | **Medium:** with one wrong entry (e.g. "four" in a number box), Save cleared that box and saved **nothing** | Customers who typed words in number boxes | Every good answer is saved, and the wrong box keeps what they typed with a note to correct it. |
| 4 | **Small:** the tick "you may share my requirements" was forgotten after Save for later | Buyers who saved, came back and submitted | The tick is remembered. |
| 5 | **Small:** if a new link failed to send on WhatsApp, the customer's old link had already been switched off | Rare (sending errors) | The old link keeps working. Fixed earlier today. |

## Scenarios checked

| Stage | Scenario | Result |
|---|---|---|
| New | New lead: link sent on WhatsApp by the system; opens with their name; marked "opened" | ✅ |
| New | Team copies the link to share themselves: nothing goes to the customer automatically; the link works | ✅ |
| Existing | Lead already has some details: the form shows them, so the customer corrects instead of retyping | ✅ |
| Partly filled | "Save for later" keeps the answers; the same link shows them again | ✅ |
| Partly filled | **Typed a few answers and closed the page without pressing anything** | ❌ → ✅ fixed (browser check: tapped answers and typed text all came back) |
| Partly filled | Autosave with one wrong answer keeps the good ones and keeps the old value of the wrong one | ✅ (new) |
| Partly filled | Wrong number + Save button: error shown, what they typed stays, the good answers are saved | ❌ → ✅ fixed |
| Partly filled | Share tick saved and still ticked on return | ❌ → ✅ fixed |
| Partly filled | Two tabs / two phones saving the same form: one draft, latest wins | ✅ |
| Reminder | Fresh link carries the half-filled answers; the old link says "replaced by a newer one" | ✅ |
| Reminder | The old page left open can't overwrite the new link's answers | ✅ (new) |
| Reminder | Link opened the moment the reminder arrives | ❌ → ✅ fixed (deployed earlier) |
| Reminder | Sending fails: the old link keeps working | ❌ → ✅ fixed (deployed earlier) |
| Closed | Expired link: "This link has expired" | ✅ |
| Closed | Cut-off or mistyped link: "Link not recognised" | ✅ |
| Submitted | Submit: thank-you page, one review task for the owner, link then says "received your answers" | ✅ |
| Submitted | Double tap / back button and Submit again: no second submission, no second task | ✅ |
| Submitted | Submit with nothing filled: asks for at least one answer | ✅ |
| Submitted | No more reminders or automatic links once filled | ✅ |
| Reviewed | Team accepts the answers: they go onto the buyer's record | ✅ |
| Files | Document uploaded with Save for later is kept and shown as "Received" | ✅ |
| Files | Seller: autosave, then submit with a shop-front photo | ✅ |
| Language | Telugu page; saving in Telugu | ✅ |
| Public forms | Seller and buyer forms on the website open; can't submit without the contact permission tick | ✅ |
| Other forms | Academy, job and recruitment forms, salon health check, investor (these already saved by themselves) | ✅ existing tests |

## Live data (as of 14 Dec, 9:30 am)

| | |
|---|---|
| Form links sent | 53 (34 replaced by newer reminder links, 2 expired) |
| Opened by customers | 5 |
| Partly filled and saved | 1 |
| Submitted | 0 |
| Failed jobs / lost links | 0 / 0 |

## What to watch next

- Over the next few days, the number of **started** and **submitted** forms should go up, since half-filled
  answers are no longer lost.
- Files (photos, documents) still upload only with the Save / Submit buttons, because uploading a large photo on
  every keystroke would be slow on mobile data. The form says "Photos come at the end".
