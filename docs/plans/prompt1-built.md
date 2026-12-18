# Prompt 1: what was built

Branch: `claude/jolly-euler-gbi1fs`. Not merged. Screenshots are in `docs/plans/prompt1-screens/`.

## What a school sees
- **No help button on public or parent pages** (18 Dec): the WhatsApp circle is gone from the front page, pricing, sign-up and parent pages. Parents ask their school.
- **Help and support in account settings.** Every signed-in user sees Live chat (once you paste your Tawk.to direct chat link), WhatsApp and Email (hello@theschoolcord.com). Only you (the platform owner) can change them there.
- **State and city.** Two pickers: State, then City (the state's local governments from INEC's list of 774, with Other for a town typed in words). They're on the Pioneers form and the sign-up.
- **Prices.** One table on Pricing and on the Pioneers form: the five tiers, each with its slot fee that comes off term one.
- **Price lock.** 3 terms, then at most 15% a year. Quotes already given keep their 12 months.
- **The "direct line to the founder" perk is gone.**

## Start setup (live as soon as it is merged: no on/off switch)
- **No switch (your decision, 18 Dec):** merging puts it on theschoolcord.com within minutes.
- **One front door:** "Join the Pioneers" leads straight to the sign-up (the Pioneers form's address sends people there too). The sign-up says "Join the Pioneers" with the places left, and has the box "I'll give feedback and a testimonial" (linking to a one-screen agreement). The school is created in a new **Setting up** status, and its records import is switched on.
- **What a setup school can do:** import, review and see its numbers. It can't record payments, message parents or use the parent app. It shows a "Setting up · parents can't pay yet" banner with a Go live button.
- **Go live screen:** shows the tier, worked out from what the school imported (its classes' fees this term across its active students), and the amount due now (the slot fee, taken off term one). It also shows where to pay and how long the price is good for. That's to the group's close date, or 7 days if no date is set.
- **Payment:** when a bank alert for that amount clearly matches the school, it goes live with no person involved. It takes a founding place, saves its price lock and becomes active, and you get a Telegram message with "Not theirs" to undo it. An unsure match asks you on Telegram. The admin also has "Confirm go-live".
- **The old form:** only the waitlist now, once the group is full or closed. The old "Create a school account with a free trial" route is gone too: every new school starts in setup. Schools already part-way through it (quoted, slot paid, approved) finish that way. This replaces option B (18 Dec).

## Changed for both ways in
- **When a place is taken:** at payment, not at approval. This stops the last place being sold twice.
- **Paying when full:** the school goes on the waiting list (old way) or stays in setup (new way), and is marked for a full refund.

## Before you merge (merging makes it live)
1. **Pioneer settings:** fill in the bank name, account number and account name, plus the group close date and next opening date.
2. **Bank alerts:** set FOUNDING_IMAP_HOST, FOUNDING_IMAP_USER and FOUNDING_IMAP_PASSWORD on Railway (for Gmail, an app password).
3. **Railway cron service:** add one that runs `python manage.py founding_read_alerts --settings=config.settings.prod` every 10 minutes. Without it, payments are only matched if you paste the alert into the admin.
4. **Telegram:** check that TELEGRAM_BOT_TOKEN and the chat id are set, so you get the go-live messages.

## Not done in Prompt 1
- **City list:** has local governments only, not every town. The town lists I found were missing places like Warri and Lekki, so a school picks its LGA or types its town under Other.
- **Parent pages:** "Need help?" doesn't put the child's name into the WhatsApp message, to keep personal details out of links.

## Added 18 Dec: parents
- **Find your child:** on the school's page, the parent types the phone number the school has for them, the child's first name and picks the class. All three must agree. They see only the child's name and class ("Is this your child?"), then go to pay. No SMS code. The pay code still works below it.
- **Parent email:** optional on the pay screen, with a tick box "Send me receipts and updates from [school]". The school's owner downloads the parents who ticked it (Parent app → Parents' emails). Screenshots: `docs/plans/support-and-parents-screens/`.
