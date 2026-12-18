# SchoolCord: Claude Code prompts v6

Status: for approval. Nothing here is built.
v6 = v5 plus your four decisions (keep the school status field, tier set at go-live, place claimed at payment, approval becomes go-live), the "Need help?" change, and corrections from checking v5 against the code.
Mockup: https://claude.ai/artifact/3CVVxpBEdRLw1dgagyPpDu

## What changed from v5
1. School state: no new field. Add a `setup` value to the existing `School.status` (`apps/schools/models.py:101`). Existing schools keep their status, so none is locked out.
2. Tier: set once, at go-live, from the school's imported fees. The applicant's typed estimate is no longer used.
3. Places: a place is taken at payment, not at Start setup. The 14-day release rule is dropped.
4. Approval: `approve()` becomes the go-live step. It no longer creates the school.
5. Bank-alert matching changes to match schools in setup. This is a payment change and is allowed here (Prompt 1, step 8).
6. `founding_read_alerts` is scheduled in Prompt 1, not Prompt 3, because go-live depends on it.
7. "Quote" wording becomes "go-live price". The price lock is saved per school.
8. Need help: the round WhatsApp button at the top is replaced by "Need help?". For signed-in users, Help and support lives in each user's account settings.

## What changed from v2 (accuracy fixes, still true)
1. Retention: `purge_import_files --days 30` exists (apps/onboarding). It deletes the uploaded file and copied rows 30 days after an import is committed (or undone), and keeps imported records. It is not scheduled. The privacy page does not mention it (it says 90 days after a school leaves, backups within 30 days).
2. Support contact: the number is hard-coded as `SUPPORT_WHATSAPP_URL` in `apps/core/branding.py:67`. `PioneerSettings.whatsapp_number` is for proof of payment only. No one can set support hours today.
3. Places: `places_taken()` counts only APPROVED and ONBOARDED applications. A SLOT_PAID school does not take a place, so the last place can be sold twice. Fixed by step 2.
4. Row states: READY, MATCHED ("Already here"), REVIEW ("Needs a decision"), SKIP ("Left out"), PROBLEM ("Can't be imported"), DONE, FAILED. "School-confirmed only" and "Incomplete" are new.
5. Location: `PioneerApplication.location` is one text field used by the admin, the Telegram notice and `approval.py` (it becomes `School.town`, labelled "town and state"). `Branch` already has `city` and `state` fields.
6. Pricing tier: today it comes from students x average fee typed by the applicant. From v6 it comes from imported fees at go-live.

## Rules for every prompt
- The interface does the talking. Short labels, icons and states, not paragraphs.
- Self-service and automated first. A person steps in only when the system cannot decide.
- "Need help?" in the top bar on public and parent pages. For signed-in users, Help and support in their account settings.
- Do not change pricing or payment logic unless a prompt says so.
- Do not guess, invent or silently change a school's data.
- Keep the look (cream #F6F1E7, navy #14284B, green #2E6B50, Fraunces, Inter). Read the schoolcord-ui skill first.
- Work on a branch. Show the diff. Wait for approval before merging.
- No countdown timers. Scarcity must be true.

## Prompt 1: Apply, start and go-live screens
1. State and city: two pickers. State (36 states plus FCT), then City, disabled until a state is chosen, with "Other" last. Full city list as one static data file (states, LGAs, towns), checked against official LGA names before release. Split `location` into `state` and `city`, keep the old text in a legacy field. Update the admin, the Telegram notice (`notify.py`), and school creation: fill `Branch.state` and `Branch.city`, and set `School.town` to "City, State".
2. Places: a founding place is taken when the school's go-live payment is matched (or confirmed by a person). It counts paid and live founding schools. Change `HOLDS_A_PLACE` and `places_taken()` to match. Check the count again inside the same transaction that takes the place. If the last place went in the meantime, the school goes on the waitlist and is refunded in full. Reuse the `places.py` wording. With none taken it reads "10 places", never "10 of 10 left". Show it beside "Start setup" and on the Go live screen before paying. No timers, no counter resets.
3. Cohort close date: add `cohort_closes_on` and `next_cohort_opens_on` to `PioneerSettings`. The go-live price is valid until the cohort closes, or 7 days from when the Go live screen was first shown if no date is set. When full or closed, show the waitlist and the next date.
4. Prices are public. Keep /pricing/ as the public tier table: the five tiers, per term, with the slot fee that comes off term one. Same table on the apply screen, no extra wording. Prices are read from `PricingTier`, never typed in twice. Do not change the tiers, `tier_for()` or any amount.
5. Start screen replaces the quote-then-reserve page. "Start setup" is free and creates the school account at once, with `School.status = setup`. No place is taken and no tier is shown yet.
6. Tier at go-live: the Go live screen works out the school's fees per term from its imported fee schedule and students, and passes that amount to the existing `tier_for()`. The tier is saved on the school at payment and does not change before the price lock ends (Prompt 3 rule after that). The applicant's typed estimate is no longer used for pricing.
7. Price lock: change `price_hold_months` (12) to `price_hold_terms` (3). Save the lock on each school at go-live (terms, cap %, date), so later setting changes don't rewrite what a school was promised. Migrate the field and update `models.py`, `admin.py`, `services.py:93,104`, `templates/founding/email/quote.html:28,30`, `tests_pricing.py` and `tests_quote.py`. Applications already quoted keep 12 months unless you approve otherwise. After three terms, increases are capped at the existing 15% a year.
8. Remove the "A direct line to the founder" perk (`apps/founding/services.py:90`). Support is described in step 11.
9. Obligations: one checkbox at Start setup, "I'll give feedback and a testimonial", linking to a one-screen agreement. Keep the wording short.
10. Pay to go live (approval becomes go-live):
    - Gate: a school with status `setup` can import, review and see its own numbers. It cannot collect from parents, send receipts or reminders, or appear in the parent portal. Update `School.is_active` and the checks in `apps/parents/services.py:66,77` so `setup` is excluded. Existing schools are not changed.
    - Go live screen: one line (tier, amount due now = slot fee, amount credited off term one), then the bank details.
    - Matching (payment change, allowed here): `matching.py` matches an alert to a school in setup whose go-live amount equals the alert amount, paid within the price's validity, with the sender name close to the name given. Keep the fingerprint, near-match and Telegram checks.
    - A clear match runs the go-live step with no person. It replaces `approve()`: take the place, save tier and price lock, set status `setup` → `active`, send the welcome-live notice. A near or uncertain match waits for one tap in Telegram or the admin ("Confirm go-live").
    - Schedule `founding_read_alerts` every 10 minutes as a Railway cron service in this prompt, with the IMAP variables set.
    - Refund in full if the school cannot be onboarded.
    - Migration: add `setup` to `SchoolStatus` (choices only, no data change).
11. Need help:
    - Top bar: remove the round WhatsApp button (`templates/sc/_chat.html`) and put a "Need help?" text button in its place. It is in the header on: `sc/_header.html`, `core/landing.html`, `founding/apply.html`, `founding/quote.html`, `founding/pricing.html`, `leads/add_school.html`, `parents/pay.html`, `parents/code.html`, `parents/find_school.html`.
    - Signed-in users: "Help and support" section in account settings (`accounts/settings.html`) for every role. Shows the support WhatsApp button.
    - The platform owner edits the support WhatsApp number in their own account settings. Everyone else sees it read-only. Default number: the current `SUPPORT_WHATSAPP_URL`.
    - No support days or hours: the button always opens WhatsApp. Signed-in, it attaches the school and the current step. Do not reuse the proof-of-payment number.
    - Parent pages (pay, code, find school): once the parent's school is known, "Need help?" goes to that school, using its contact phone (`School.contact_phone`), with the child and page attached. Before a school is known (find school, code not yet entered), or if the school has no contact phone, it goes to SchoolCord support.
12. Funnel events: add setup_started, import_done, go_live_viewed, deposit_paid and waitlist_joined to `EventKind` (choices-only migration; all fit `max_length=16`).

## Prompt 2: Self-service onboarding wizard
Build around the existing import engine (ImportBatch, review, decide, commit, undo, and the Families, Students, Links, Fees, Payments and Allocations sheets). Do not build a second system.
- Scope: current students and the current term, with opening balances. No history, results, attendance or medical records.
- Steps: Term and contact, Upload, Review, Go live. Upload first. Type-them-in as the alternative. Photo of register marked Later.
- Use the existing row states. Add "School-confirmed only" and "Incomplete" as flags (new). Duplicates and disputed values are held out and never merged automatically.
- Checks: allocations add up to each payment; family payments split into child rows under one payment.
- Review screen: stat tiles (Ready, No class, Maybe twice, Unmatched, Held out), one row per issue, one "I've checked this" box, then "Go live with N students". "No class", "Maybe twice" and "Unmatched" are not row states: count them from the messages on REVIEW and PROBLEM rows. Held rows stay out of the count.
- Go live here opens the Prompt 1 Go live screen. The tier comes from what was imported.
- Save a summary (counts, totals, who signed, when).
- Retention (decided): keep uploaded import files and their copied rows for three terms. Save the school's current term on the batch at commit. `purge_import_files` clears a batch once the school's current term is three terms on from that one (counted by `Term.sequence` and `academic_year`; `Term` has no dates), or 12 months after commit if the term never moves on. Replace `--days` with this rule, schedule it daily, and add one line to the privacy page: "Uploaded files are deleted three terms after import. What was imported stays." Drafts nobody came back to are still removed after 30 days.
- Human help only on triggers: disputed values, unresolved duplicates, allocations that will not reconcile, a school stuck on a step, or an out-of-scope request. Each one points to Need help with the school, step and batch attached. Out-of-scope work becomes a paid request.

## Prompt 3: Automation per role (after the first two)
Schedule the jobs that already exist. The repo's Procfile has only the web process, so none of them run. (`founding_read_alerts` moves to Prompt 1.)
- Daily morning: `run_reminders`, `send_enquiry_reminders`, `expire_enquiries`.
- Daily 18:00 Lagos: `send_daily_summary`.
- Daily: `purge_import_files`.
New:
- Bursar: suggest a match for each bank transfer (reference, amount, name). One tap to confirm. Send the parent a receipt on confirm. Build on `apps/payments/record.py` (`siblings_to_suggest`), not beside it.
- Principal: copy classes and fees into a new term in one step. Build on the existing "New term" form (`apps/fees/views.py:301`) and `apps/fees/enrolment.py`.
- School owner: a weekly summary (collected, owed, stuck).
- Platform owner: weekly founding digest (applications, setups started, go-live screens viewed, payments, refunds due).
- Billing after the price lock: tier from actual last-term collections, not the go-live estimate. Move up a tier only after two terms above a threshold. Never during a school's price lock, and never to an existing school without your approval.

## Prompt 4: Trust and data protection (before the cohort opens)
- A data processing agreement each school accepts at go-live (SchoolCord is the processor, the school is the controller).
- Parent-notice wording the school can give parents.
- Privacy page: say what is kept and for how long, including the import-file rule.
- Never hold school fees. State it.

## Founding terms: research versus today
| Item | Today | v6 | Status |
|---|---|---|---|
| Places | 10, taken at manual approval | 10, taken at go-live payment, true count, next-cohort date | Decided |
| Quote validity | 7 days rolling | Go-live price valid to cohort close | Prompt 1 |
| Price shown | Hidden until quote | Public table; own tier at go-live | Decided |
| Tier input | Applicant's estimate | Imported fees at go-live; collections after the lock | Decided |
| Price lock | 12 months, then max 15% a year | Three terms, then max 15% a year, saved per school | Decided |
| Direct line to founder | Unlimited | Need help, always open, in settings | Decided |
| Founding schools give back | Nothing asked | Feedback calls, testimonial, two referrals | Prompt 1 checkbox |
| Deposit | Paid before use | Paid at Go live, after the school has seen its own numbers | Decided |
| Approval | Manual, creates the school | Go-live step, automatic on a clear match | Decided |
| School state | Trialing by default | New `setup` value in the existing status field | Decided |

## Marketing actions (no code)
First: a measured case study from the first school (collection rate, days to reconcile, before and after), and a second, unrelated school. Then: WhatsApp-first follow-up, a referral credit (a free month, not cash), a talk at the Delta chapter of the private-school proprietors' association, and a fee-collection template for bursars. Cohort dates: Lagos second term starts 11 January 2027. Confirm Delta State dates before fixing a close date.

## Before the table goes live
Public prices make the tier cliffs visible (a school at 29.9M pays 60,000, at 30.1M pays 120,000). The tier now comes from imported fees, not a typed estimate, so it is harder to understate, but a school can still leave fees out of its import. Recommended: ship the two-terms-above-threshold rule from Prompt 3 before the first cohort's price locks end. Needs your approval, since it touches billing.

## Decided in v6
- School state: keep the existing `School.status`; add `setup`.
- Tier: set at go-live.
- Founding place: taken at payment.
- Approval: becomes the go-live step.
- Need help: replaces the WhatsApp button at the top; Help and support moves into every user's account settings.
- Parent pages: "Need help?" goes to the parent's school.
- Import files: kept for three terms.
- Support: no days or hours; always open.

- Prices: publish the public table now. Build the two-terms-above-the-line rule (Prompt 3) within the year, before the first founding schools' three-term price lock ends.
- One front door (18 Dec, replaces option B): "Join the Pioneers" leads straight to sign-up. There is no separate quote-and-approve path for new schools (see "Launch" below).

## Launch
- Railway's production service deploys from `main` automatically. Merging a prompt's branch puts it on theschoolcord.com within minutes, and the Procfile runs its migrations on start.
- So the new way does not depend on the merge date: add `self_service_open` to `PioneerSettings`, off by default. Merging changes nothing a school can see. You switch it on in the admin when ready, and off again if something goes wrong.
- Switch off: the Pioneers form works as it does today (quote, pay, approve), so nothing breaks before bank alerts are set up.
- Switch on: one front door. The landing button still reads "Join the Pioneers" but leads straight to sign-up, which says "Join the Pioneers" with the places left. The form's address sends visitors to sign-up too. The school gets its account at once, in setup, and pays to go live.
- Full, or the group closed: the button and the form become the waitlist, as before. Sign-up sends visitors there too.
- Schools already part-way through the old form (quoted, slot paid, approved) finish the old way: their quote links, slot payments and approval in the admin keep working. Paid ones keep their place.
- Production today: one service, no cron services, and no `FOUNDING_IMAP_*` variables, so bank alerts are not read yet. Set those before switching the new way on (Prompt 1, step 10).

## Open decisions
None.
