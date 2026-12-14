# Salon Owners module — test report, 14 Dec 2026

**What was tested:** every Salon Owners page and action:
- the list, filters and board;
- each owner's record: edit details, log a call, note, stage, hand off, tasks, evidence, financials, SWOT,
  checklist, listing approval, send form;
- the Pilot program and Vikas's free times;
- adding a new owner;
- the website health-check form that creates owners.

**How:**
- An automatic walk opened all 38 pages and submitted all 88–89 forms as a team member and as the founder.
  It found no crashes.
- 6 new scenario tests (`tests/test_owner_module.py`).
- A browser check on a phone-size screen.
- The live database was checked for problems real users are hitting.

## Problems found and fixed

| # | Problem | Who it hit | Fix |
|---|---|---|---|
| 1 | **Owners who submitted the website health-check form were marked "refused contact"**. The form saves itself before the "you may contact me" tick at the end is reached. Submit needs the tick, but it was never recorded. | Every owner from the website. Live: 4 owners who submitted (SL-01016, SL-01020, SL-00223, SL-00218). The investor form had the same problem. | The tick is now recorded on Submit, also when the form goes to an owner who is already in TeamOS. |
| 2 | **The team had no way to record "the owner agreed on the call"**. Without it, no form link or WhatsApp can ever go to that owner. | 35 imported owners whose sheet had no permission column, and anyone added without the tick | The call form gets a new tick: "They agreed we can send their form and updates about this enquiry on WhatsApp". It shows only when permission isn't given yet, on both owners and buyers. |
| 3 | **"Refused / withdrawn" was shown for owners who never refused** | Same 35 + website owners | Now says "Not given yet — tick 'They agreed…' when you log the call". "Refused" appears only for a real refusal ("Do not contact" or a STOP reply), and a real refusal can never be switched back on. |
| 4 | "Cannot send: no recorded consent" didn't say what to do | Team | The message now explains: tick "They agreed…" when you log the call. |

## Live data corrected

With your approval, contact permission was recorded on 14 Dec for the 4 owners in problem 1:
SL-01016, SL-01020, SL-00223 and SL-00218. Form links and WhatsApp can now go to them from TeamOS.

## What the live data says about how the module is used

| | |
|---|---|
| Active salon owners | 339, all with Shaheen |
| At stage "New" | 312 |
| No call logged in TeamOS | 315 |
| Calls / notes logged by Shaheen in TeamOS since 1 Dec | 0 |
| Last time in TeamOS | Shaheen 12 Dec · Harika 30 Nov |
| Overdue tasks on owners | 53 |
| Health-check forms filled by owners | 31; report review tasks open, some overdue |

**The biggest issue isn't a bug.** The team is calling from the sheets and WhatsApp, not logging in TeamOS.
So TeamOS shows owners as "not contacted" and can't send the right automatic follow-ups. Problems 2 and 3 above
made TeamOS less useful for those calls. Worth a word with Shaheen and Harika:
- log each call in TeamOS (it takes about 20 seconds on the phone);
- tick "They agreed…" when they agree.

## Checked and working

- List, search, filters and board on a phone; the record page's call, note, stage, hand-off, task, financials,
  SWOT, checklist and decision forms.
- Pilot program: the form saves while filling, the same record is kept on Submit, the review task is created and
  the team can complete the form.
- Clear messages for wrong input, e.g. "Use YYYY-MM" for the financial month and "Choose confidence" for SWOT.
