---
name: schoolcord-ui
description: Build or restyle SchoolCord screens in this repo (Django templates, assets/app.css, static/js). Covers the navy-and-mint app style, the phone header and docked bottom bar, the phone home for owner, principal, bursar and platform owner, the Record a payment screen, Fees by class, Me and All services, list and form patterns, and the sign-in page. Use for any template, layout, styling, login, dashboard or mobile-navigation change, and whenever docs/design-references or the design canvas is mentioned.
---

# SchoolCord UI

This repo is server-rendered Django with Tailwind CSS v4. There is no React, no bundler and no CDN. Keep it that way.

## 0. Read first

- The README section "Design tokens" and `docs/TECHNICAL.md` section 4 (frontend).
- **The spec is the "SCHOOLCORD Home" design canvas** (31 phone artboards, 390×844, light and dark): navy hero card, mint highlight, white rounded cards on a pale ground, Plus Jakarta Sans, a 64px header with a back arrow, and a bottom tab bar (docked to the edge in the app, though the canvas floats it). Its layout, components and wording are what SchoolCord looks like. Its names, figures and some of its features are illustrations. Real screens show real data, and anything the canvas draws that the app does not have stays out or shows as "soon" (section 6).
- `docs/design-references/schoolcord-redesign.html` and the two `.jpeg` references are **superseded** by the canvas for colour (it used blue and lime). They are still useful for the kinds of pattern: tile grids, date strips, progress cards, bottom sheets with a segmented control. Never copy their content.
- `assets/app.css`: the `@theme` block, the component classes, and the section headed "The navy-and-mint redesign". Use the tokens and classes that already exist. Do not invent new ones without a reason.

## 1. Non-negotiables

- **Edit `templates/` and `assets/app.css`, never `static/css/app.css` by hand.** Rebuild with `npm install` then `npm run build:css`. Commit the source and the rebuilt `static/css/app.css` together. The Railway Python build does not run the Tailwind build. Do not commit `package-lock.json` churn from a local `npm install`.
- **After any colour change, run `npm run check:contrast`.** It must pass in both themes. New colour pairs go into `scripts/check-contrast.mjs`.
- **Every screen works in light and dark.** Theme is set by `data-theme` on `<html>`. Use token classes and variables (`bg-surface`, `text-ink-900`, `var(--color-accent)`), not raw hex.
- **No external requests.** Fonts are self-hosted. No CDN scripts, no third-party icon sets. Icons are inline SVG: a 24px viewBox, `stroke-width` 1.8 to 2.2, round caps and joins. `templates/partials/_icon.html` draws a list of path strings; `_chevron.html` is the row chevron.
- **The server decides what shows.** Take links and visibility from `apps/core/navigation.py` (`nav_for`, `bottom_nav_for`) and capabilities from `apps/core/permissions.py`. In a template, link to a page only where the sidebar would: `{% url 'x' as x_url %}{% if x_url in nav_hrefs %}`. Never hard-code a role check in a template. A module the school has not enabled must not appear.
- **Unlayered CSS beats Tailwind utilities.** The redesign section of `app.css` sits outside `@layer`, so a `display` it sets overrides `lg:hidden` on the same element. Any phone-only part given a `display` there must also be hidden again at the end of that section in the `@media (min-width: 1024px)` block. That block already covers `.bottom-nav`, `.greeting` and `.header-icon-btn.lg\:hidden`.
- **Colour carries meaning.** Paid (green), partial (amber), unpaid (slate) and overdue (red) are fee states. Do not use them as decoration. Red is only ever an overdue or owing state.

## 2. Style: navy and mint

| Token | Light | Dark | Use |
| --- | --- | --- | --- |
| `panel` | `#0f2547` | `#16335e` | Sidebar, desktop header band, the hero card, `.page-hero` |
| `accent` / `on-accent` | `#0f2547` / white | `#5ee0ae` / `#08111f` | Primary buttons, active bottom-bar pill, `.pill-btn`, selected `.pill-tab` |
| `mint` / `on-mint` | `#5ee0ae` / `#08111f` | same | The one highlight: active sidebar row, progress on navy, the header-band action on desktop |
| `mint-ink` | `#0b6e4b` | `#5ee0ae` | Mint text or glyphs on a light surface (never `mint` itself on white) |
| `mint-soft` | `#e6f6ef` | `#123a33` | Tiles behind mint glyphs, `.note-banner` |
| `ink-50` (ground) | `#f3f6fb` | `#08111f` | Page ground |
| `surface` | `#ffffff` | `#111e33` | Cards, inputs, the phone header, the bottom bar |
| `ink-900` / `ink-600` / `ink-200` | `#0f2547` / `#55657d` / `#e3e9f2` | `#eaf0fa` / `#a9b8d2` / `#1e2e4a` | Text, muted text, lines |

- `lime` / `on-lime` are aliases of mint, kept so older classes (`.btn-lime`, `.filter-chip-lime`, `.seg` checked) keep working. Write new code against `mint`.
- Type is **Plus Jakarta Sans** (`--font-sans`), weights 500 to 800. IBM Plex Mono is used for money and IDs (`.numeric`).
- Cards are white with a 1px `ink-200` line and no shadow, at 20 to 22px radius. Pills are 999px.

## 3. Shell

- **Phone header** (below `lg`, in `templates/base.html`): a 64px white bar holding, in order, the back arrow (`{% block header_back %}`, linking to `{% block back_href %}` which defaults to `home_href`), the title, the bell, and a single sun/moon button (the theme switch shows only the theme you would switch to). There is no side menu or drawer on a phone (the owner's decision): every feature lives as a section inside one of the three tab bar pages below. From `lg` up the header is the navy band beside the sidebar.
- **Platform** (`data-platform="android"|"ios"|"other"` on `<html>`, set from the User-Agent by `apps/core/device.py`'s `device_platform` context processor, `?platform=` override only under `DEBUG` -- note `manage.py test` forces `DEBUG=False`, so the override needs a real `runserver`, not the test runner): drives CSS-only chrome differences in `assets/app.css` ("Platform chrome: Android vs iPhone"), never gates a feature, a page, or any data. Android keeps the shell's base look (docked square bar, filled pill, icon-grid tiles); only iOS gets overrides (floating rounded capsule bar, rounder cards, list-row tiles). Desktop and `other` (including an iPad in desktop mode) are unaffected. This is scoped to phone widths only, like every other phone-only rule in `app.css`.
  - **Collection progress, two ways**: the Home hero card (`core/_phone_home.html`) renders both a bar (`.sc-bar`, under the amount) and a ring (`.sc-ring-row`, beside it) from the same `collected_percent`; CSS shows the bar on Android/other and the ring on iOS, never both.
  - **Record a payment, two entries**: Android's is the full-width pill inline in the scroll (`.record-actions-row`); iOS's is a small "+" by the header instead (`partials/_ios_record_fab.html`, included in `page_actions` on the owner/branch/bursar dashboards, right after the desktop "Record a payment" button it's a second link to -- same URL, same `record_payments` capability gate, no second view).
- **Home screens** override `header_back` with nothing and `header_greeting` with `core/_greeting.html`, add `has-greeting` to `shell_class`, and set `title_class` to `max-lg:sr-only`.
- **Bottom bar — three tabs, no fourth tab, no side menu** (the owner's decision, 26 Dec; `templates/partials/_bottom_nav.html`, `lg:hidden`): docked to the bottom edge, full width (iOS: a floating rounded capsule) like a native tab bar, with safe-area padding. The phone header is sticky with `z-index: 30` so content always scrolls under it, never over it. The current item is a filled `accent` pill (Android) or capsule (iOS). Entries come from `navigation.tab_context(role, sections, path)["bottom_nav"]` (`bottom_nav_for` is kept as a thin wrapper around it for test-API compatibility):
  - **Home** (`core:dashboard_*`): school overview, collection progress, today's payments, school settings, account, help, anything general — plus a "More" tile section (`partials/_tab_tiles.html`, fed by `tab_tiles.home`) holding every other Home-bucket sidebar page, Me included (Me is no longer its own bar button — it's a tile reached from Home's "More").
  - **Students** (`students:student_list`): student list/records, classes, who's owing, anything about a student, plus a "More" tile section (`tab_tiles.students`).
  - **Payments** (`payments:index`): record payment, payment history, receipts, matching, fees, Reports and Plans & billing, anything about money, plus a "More" tile section (`tab_tiles.payments`).
  - Every sidebar section buckets into exactly one tab (`navigation.SECTION_TAB`, with per-item overrides in `navigation.ITEM_TAB_OVERRIDE` for things like Reports and Students/Families that don't follow their section's default). A role only gets the tab buttons it has anything in — a teacher, with only Home-bucket pages available, gets Home alone; the platform owner's pages bucket in the same way (Platform section → Home, Students/Payments pages across schools → their usual tabs), with no special-casing needed.
  - Detail screens and forms open from their section's tab and keep that tab's bar button lit (`_tab_bar_item`'s "deepest match" logic, unchanged from the old bar).
  - There is no "+" in the bar. Record Payment is the action on the home hero card.
- `.form-cta` pages (`no-bottom-nav` in `shell_class`) hide the bar and pin a full-width `btn-full` pill button at the bottom.

## 4. Phone home: owner, principal, bursar, platform owner

These are `dashboard_school.html`, `dashboard_branch.html` and `dashboard_bursar.html`, each including `core/_phone_home.html` (`lg:hidden`). Desktop keeps the band, the status tiles and Quick access. In order:

1. **Greeting**: an initial avatar, "Hi, {first name}" and a role chip. There are no profile photos yet.
2. **Hero card** (`.hero-card`): "Collected this term" with an eye that hides the amounts, plus an outlined "Record Payment" pill linking to `payments:record`. Below that: the collected figure, "Outstanding", a mint progress bar, and "{n}% collected · {n} receipts to check". A darker footer, "Last transactions", shows two recent payments and a "See all" link.
   - The eye is `data-amount-toggle` in `ui.js`. It toggles `amounts-hidden` on the nearest `[data-amounts]`, which swaps each `.amount-real` for its `.amount-mask`, and is remembered per device. Amounts show by default.
3. **No navigation tiles in the hero area** (the owner's decision, 18 Dec): the action card and the round service grid are gone from the home. The three-tab bar and each tab's "More" section (`partials/_tab_tiles.html`) reach every page — Home's own "More" section is appended near the end of `core/_phone_home.html` and reaches Me.
4. **Task cards, Record a payment and Who still owes** (the 16 Dec review), right under the term card: "{n} payments to check" and "{n} parent reports waiting" with their amounts (`core.views.home_tasks`, linking to `payments:pending?from=school|parents`); the Record a payment button (Charge on POS only once it exists); then "Who still owes" (`who_owes`): a search, Owing / Paid / All with counts, the first ten biggest first and "See all N" to the filtered student list. No pay codes on the home. The owner gets "Waiting to be checked" (under Record a payment) and "Recent activity" from the audit log (`owner_overview`); "This week" was removed, and the task cards only if they recorded a payment in the last 90 days. The old "Today's to-dos" card is gone.

The context comes from `core.views.phone_home(request, status)`. A school still setting up sees the setup card first (records step: "Bring your records in", to `onboarding:index`) and no "No current term" box. Keep `quick_access()` and `QUICK_ACCESS` working for desktop: tests call them.

The platform owner gets the greeting and the restyled cards, but no hero card.

## 5. Screens and patterns

- **Record a payment** (`payments:record`, `templates/payments/record.html`, `static/js/record.js`): the one record screen, for one child or several (it replaced the hub, the quick form and Record family payment; their old addresses redirect).
  - Step 1: "Who is it for?" (search, a `.record-child` card per child with Remove, sibling suggestions only from the family, "+ Another child in the same payment"), the amount (`data-money`), "Share it" `.pill-tabs.share-modes` once there are two children, Cash / Transfer / POS chips with none preselected, the reference (hidden for cash), and More details (date, what for, note, slip) folded.
  - Step 2 is rendered by the server: what will be saved, any duplicate, then "Yes, it's in the bank. Record it" (cash: "Yes, I received it") or "Save for checking later".
  - The rules are in `apps/payments/record.py`; the script only previews them.
- **Fees by class** (`reports:by_class`): a `.page-hero`, a `.pill-tabs` sort (lowest first, or class order) and `.list-card` rows with a `.bar-track`. Tone is paid from 80%, partial from 65%, overdue below that. Figures come from `reporting.collection_by_class`, which shares its grouping with the collections report.
- **Me** (`core:me`) and the **Menu** (`core:services`, once "All services"), in `apps/core/account_views.py`, are built from the resolved sidebar only.
  - Me's School group: School settings (name, logo, contacts), School account, Campuses only when there are two or more, Session, terms & fees (a bursar gets Fee structures instead), Staff & roles. Account: Account settings (with the plan), Two-step sign-in.
  - The Menu groups pages by purpose (`MENU_GROUPS`): Money, People, School, Reports, Parents, Settings; any other sidebar page follows under its sidebar section. No Dashboard tile, no page twice.
- **Record a payment is always mint** (`.btn-record`): every link to `payments:record` uses it, in light and dark, on white or navy. Don't give it `btn-primary`.
- **School settings** is one column: details, logo, Save, and "Add a campus". Bank details live only on School account (a bank dropdown). **Staff** shows name, role, status and one Invite staff button; job title and campus are on each person's page.
- **Reusable pieces:** `.list-card` + `.list-row` (with `.row-title` and `.row-meta`), `.method-row`, `.tile-icon`, `.section-label`, `.pill-btn`, `.pill-tabs` / `.pill-tab[aria-current]`, `.page-hero`, `.profile-head`, `.note-banner`, `.filter-chip`, `.seg`, `.money-field`, `.btn-full`.
- **Older patterns that still apply:** `.card`, `.btn` / `.btn-primary` / `.btn-secondary` / `.btn-ghost`, `.field-label` / `.field-input` / `.field-error`, `.status-pill`, `.table-cards` (tables become cards below `sm`), `data-filter-sheet` for phone filter panels, and `datepicker.js` for dates.
- **Create sheet** (a bottom sheet with a segmented control): show only the records the account may create. Today that is Record a payment. Add a segment only when its flow exists.

### Phone flows (follow the prototype's structure, not only its look)

Phones follow the canvas's screen-to-screen flow; desktop keeps the full tables.
- **Students** (`students:student_list`, plain roster only): the hub in `students/_hub.html`, kept to finding a student (the owner's decision).
  - It holds only the term banner, "Find a student" (a name, then Next, to `students:find?q=`), then Add a student, Bulk import and Promote a class. No class picker (the owner's decision, 18 Dec), no Fee collection row, no Needs attention, no tabs. Snap your notebook and Do it for us live on the Bulk import page.
  - Any filter, `page` or `?all=1` shows the table on phones too.
  - The data comes from `apps/students/overview.py` (`student_overview`), one `fees.load()`. The query count must stay flat.
- **Find a student** (`students:find`): `?q=` is the search (names, admission number, parent name). Without `q` it shows the same class list, for older links.
- **Student profile:** `students/_profile_phone.html` (identity, navy balance card with Record Payment, quick actions, parent card, payment history). The desktop identity, parent, payment and fee-position cards are `max-lg:hidden`. Fee history (`#fee-history`), Remind me and Manage are shared. Back goes to the Students screen.
- **Families:** `families/_cards_phone.html`, one `<details>` card per family with what it owes, from `families.balances.owed_by_family` (one batch per page).
- **Family profile** (`families:detail`): `families/_profile_phone.html`, laid out like the student profile: identity, navy card with what the children owe and Record family payment, tiles (Payments, Children, Add child, Edit), parent card, children rows (Remove for `manage_families`) and a payment history that merges family payments with each child's own (`FamilyDetailView` `history`). Desktop cards are `max-lg:hidden`; Add a child is shared.
- **No Outstanding page** (the owner's decision): who owes is on the Students class list. `/payments/outstanding/` redirects there, and Families took its tile in the phone home's action card.
- **Notifications:** each item has a tinted tile by kind; on phones the list is cards, unread on `mint-soft`.
- **Correcting a payment** (`payments:payment_update`, Pending receipts and Edit): the older form with the datalist picker and the balance panel.
- **Promote a class** (`students:promote`, `manage_students`): pick a class, check the suggested next class (or Graduated), untick anyone repeating, confirm. The rules are in `apps/students/promotion.py`; don't bypass them:
  - It runs only when the campus's **1st Term is current**. Class-per-term records follow a student's class for the current term only, so promoting earlier would re-price the term that is ending.
  - Each child moves at most once per term (`PromotionMove` is unique per student and term).
  - The destination must be at the same campus. The whole promotion is all-or-nothing and audit-logged.
  - Graduating marks students Graduated and removes their new-term enrolment. Anyone with a payment or adjustment in that term is refused.
  - Unpaid fees carry over automatically as arrears.
  - Undo (`students:promote_undo`) works while the term is current and nobody in the promotion has changed since.
- **Sharing one payment between children** happens on the record screen: In proportion (default), Oldest debt first, Equally or Custom.
  - The rules are in `allocation.plan_split` and `split_children`. A child's "owed" there excludes money already pending, which matches `allocate`.
  - The payment and its shares are saved in one transaction.
  - The page's script previews the split with the same rules; the server decides.
- **Payments** (`payments:index`):
  - Filters: class, status, and term. Term defaults to "This term" (each campus's current term); "All terms" and single terms are also offered.
  - The summary shows Collected / Awaiting / Outstanding, plus an Analysis link.
  - Phones show rows; desktop shows the table.
  - Each row is a `PaymentTransaction` (`payments/rows.py` `TransactionRow`): one child's payment ("Name · Class", Receipt RCP-…, opens the payment) or a whole family's ("Family · N children", TXN-…, opens `shared_detail`), with "₦X not yet shared" when some is unshared. Unshared family money is listed and counted unless a class or "for" filter or an earlier term is chosen.
  - No status chips (All / Pending check / Voided) and no Family payment links on this page — the owner's decision.
  - Download (`payments:ledger_pdf`) builds the ledger from the same filtered list.
- **Reports:**
  - The top of the page is a written **Briefing** (`reporting._briefing`: today's payments, the term so far, the class furthest behind, what waits to be checked), then Collected / Outstanding, Collected by month, How parents paid, and the downloads. Their figures come from `Report.extras`. No Fee collection by class row (Fees by class is in the bar).
  - The full report sits in a `<details>` below: open at a desk, folded on a phone.
  - The PDFs offered: `reports:pdf` and `ledger_pdf`, built with `pdf.render(Report)` (`debtors_pdf` and `classes_pdf` still exist by URL). The filename uses the report key.
- **Notifications are on for everyone, with no settings page** (the owner's decision):
  - A new notice drops down as a banner from the top of the app (`liveBanner` in `js/ui.js`, `.live-banner` in app.css). Tap it to open, × or swipe up to dismiss, or leave it and it goes after 6 s. It needs no permission. It is found by the 10-second `notifications:live` poll or by a service-worker nudge.
  - Phone tray push: `js/push.js` loads on every signed-in page when VAPID keys are set (`<meta name="schoolcord-push">`).
    - If the browser has already allowed SchoolCord, the device is signed up quietly.
    - If it hasn't been asked, an `.alerts-sheet` offers "Allow alerts" once the tour or any dialog is closed. "Not now" hides it for 3 days. Browsers require that one tap.
    - On an iPhone outside the Home Screen app, the sheet explains how to add it.
  - The service worker skips the tray copy while the app is in front, except on Apple devices.
  - `notifications:settings` redirects to the list. Saved mutes are ignored. Don't add per-kind tick boxes or a device switch back.
- **No parent-reminder buttons** on these screens (the owner's decision). The personal "Remind me" stays.

## 6. What exists and what does not

**Built** (link where the role gets them): Parent app (module `parents`, on by default, listed to parents once the bank account is verified: the parents' own screens at `/parents/` in `templates/parents/`, one phone-width column with no staff shell, from the "SCHOOLCORD Parent App" canvas; the school's side at `parent_app:index` (share links, WhatsApp, `parent_app:poster`) and `parent_app:pay_codes`; see docs/TECHNICAL.md), Students, Payments, Record a payment, Pending receipts, Daily payments, Family payments, Fees by class, Fee structures, Terms, Classes, Subjects, Staff, Families, Reports, Branches, School settings, Account settings, School account (where parents pay), Two-step sign-in, Notifications (the bell, the list and its settings), Fee reminders (`messaging:fee_reminder`, messaging module), Me, Menu. Admissions (module `admissions`) and Parent messaging (module `messaging`) are off by default.

**Drawn in the canvas but not built.** Leave these out, or show them as "soon" with no link and no made-up numbers:
- Bank-alert confirmation and matching. This needs automatic reconciliation and payments flowing through SchoolCord; the owner dropped it for now.
- Bank-statement bulk import, payment plans (instalments), WAEC result-checker PINs, the fee recovery calculator, and plan upgrade from the phone.
- The bank-account card on the Record Payment screen, WhatsApp support, SMS/WhatsApp share channels (except the parent receipt's "Share on WhatsApp" link), SMS sign-up codes, a 6-digit PIN sign-in with keypad, and fingerprint sign-in.
- Attendance, grades, exams, assignments, library, gallery, events, notices, a calendar, and profile photos.

**Nav entry with no app:** Plans & Billing (`billing:index`) for the platform owner shows as disabled. Leave it until billing exists.

## 7. Sign-in and sign-up

Log in (`registration/login.html`), sign-up (`core/signup.html` + `core/_panel_signup.html`), Add your school and the landing page all use the sc-* page (`sc/base.html`): the pale phone column (centred on a dark desk from 700px up), a round white back button, the round white logo mark, mint pill buttons (`sc-pill sc-pill-mint`) and navy underlined links (`sc-link`). Public pages have no theme switch (16 Dec review, fix 13): they follow the device. The password-reset screens still use `_auth_base.html`.

- **Sign-in** (`registration/login.html`): "Welcome back", then "Email or username", "Password" with a "Forgot password?" link, a full-width "Sign in" pill, and "New school? Register your school". It stays email/username plus password. There is no SMS code, no PIN, no keypad and no fingerprint: the owner chose to keep passwords.
- **Sign-up** (`core/_panel_signup.html`) is one form and one POST, split into fieldsets that `initSignupSteps` in `ui.js` shows one at a time, with a stepper and "Step N of 4":
  1. Register your school: email and the required `accept_terms`.
  2. About your school:
     - school name, your name, phone (WhatsApp, saved as the school's contact phone), and town and state;
     - "sections you run" chips, which create the class ladder at the first campus through `apps.academics.curriculum.create_classes(..., streams=False)`;
     - a student-count band;
     - how you collect fees today (required) and your biggest problem with fees (optional), kept on the school's `GoLive`.
     The name on the bank account the pass is paid from is asked on the Go live screen, not here.
  3. Create a password.
  4. Where parents pay: `core:payment_account`, after the account exists.

  Without script, every step shows stacked. A failed POST reopens on the first step with an error (`signup_start_step`). There is no role picker: only a proprietor creates a school, and the footnote tells a bursar to ask for an invite.
- **Where parents pay** (`core:payment_account`):
  - It saves bank, a 10-digit account number and the account name. With `KORAPAY_SECRET_KEY` set, the name is looked up with the bank as the school types (`data-bank-lookup`, `core:bank_resolve`) and checked again on save (`BankCheckMixin`); a confirmed account is verified at once. Without the key it is saved as typed and the platform owner verifies it (the "Where parents pay" card on the platform school page).
  - `?welcome=1` draws the stepper and a Skip link, and sets `data-tour-hold` so the guided tour waits for the next page.
  - It is reached later from Me › School account. The same fields are in School settings and on the platform school page.
  - Town shows under the school name on receipts.
- Scope sign-up selectors to `[data-signup-form]`. The form's widgets keep StyledFormMixin's classes; `.sc-form` in app.css draws them as sc inputs.
- Tests to keep green: `apps/core/tests_auth.py`, `tests_signup_steps.py`, `tests_responsive.py` (the sign-in page renders no bottom bar), and the e2e `SignupStepperTests`.

## 8. Desktop

Keep the sidebar (navy, with a mint active row) and the current content width. The header is the navy band, and its one primary action is mint. Use the same tokens and card patterns. Never carry phone-only parts to desktop (see the unlayered-CSS rule in section 1).

## 9. Accessibility and behaviour

- Touch targets are at least 44px. Use `min-h-touch`, `h-touch`, `w-touch` or `p-touch`, or the 2.75rem sizes in the redesign classes.
- Icon-only buttons need an `aria-label`. Decorative SVG gets `aria-hidden="true"`. A bar's width is the true ratio, and the percentage is always written beside it.
- Focus rings are visible in both themes. Respect `prefers-reduced-motion`.
- Use the existing `ui.js` hooks (toasts, loading states, sheets, theme, amount toggle). Do not add a JavaScript framework.
- Fixed bars and sheets need safe-area padding.

## 10. Verify before you say it is done

1. `npm run build:css` and `npm run check:contrast`.
2. `DB_ENGINE=sqlite python manage.py test apps.core apps.payments apps.reports`, plus the app you touched. Use Python 3.11 (`runtime.txt`); 3.13 cannot build `http-ece`. The parallel runner hides tracebacks, so run serially to see a failure. CI runs `coverage run --source=apps --omit='*/migrations/*,*/tests*' manage.py test apps` and requires 90%.
3. `python manage.py test e2e` (Playwright). It checks `.bottom-nav`, that Home's "More" tile leads to Me and then the Menu, the header colours, the font and page overflow at 375px.
4. Look at it. Run `DB_ENGINE=sqlite python manage.py runserver`, then check the home screens, the hub, Fees by class, Me, the Menu and the screens you changed at 390×844 and 1280×800, in light and dark. Take screenshots and compare them with the canvas artboards.
5. A new signed-in URL prefix goes into `seo.PRIVATE_PATHS`, or `tests_seo` fails.
6. Report what changed, include the screenshots, and say what you did not check.

## 11. Do not

- Add a role, a parent or student login, or a module without an explicit request. A module needs an entry in `apps/core/modules.py`, and a role needs `apps/core/roles.py` plus capabilities.
- Copy the canvas's sample content: names ("Hi, Favour", "Chidera A."), school names, amounts, bank details, counts. Use real data or an empty state.
- Build a canvas feature from section 6's not-built list as a side effect of a restyle, or link to it.
- Put mint text on a white surface, or use red for anything but an owing or overdue state.
- Commit straight to `main`. Railway deploys pushes to `main` to production. Work on a branch and open a pull request.
