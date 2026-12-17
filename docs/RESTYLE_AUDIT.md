# Direction A restyle: audit (before editing)

Taken on 17 Dec 2026, before any Direction A change.

## Templates: 252 files

| Area | Folder(s) | Pages | Partials | Plain-text |
| --- | --- | ---: | ---: | ---: |
| Base layouts | `base.html`, `sc/base.html`, `registration/_auth_base.html`, `admissions/public_base.html`, `_error_page.html` | 5 | | |
| Shared partials (sidebar, header, bottom bar, icons, logo, footer) | `partials/`, `sc/` | 1 | 28 | |
| Public pages (splash, about, privacy, signup, Add your school, Pioneers, pricing) | `core/` (public part), `leads/`, `founding/`, `sc/` | ~12 | ~8 | |
| Sign-in and password reset | `registration/` | 9 | 3 | 1 |
| School dashboards and logged-in screens | `core/` (dashboards, me, services, settings), `academics/`, `accounts/`, `fees/`, `students/`, `families/`, `payments/`, `reports/`, `messaging/`, `notifications/`, `onboarding/`, `schools/`, `admissions/` (school side) | ~100 | ~40 | |
| Parent payment pages | `parents/` | 7 | | |
| Admissions public pages and their emails | `admissions/` | ~8 | 4 | 4 |
| Django admin and staff | `admin/` | 4 | | |
| Error pages | `403*.html`, `404.html`, `500.html`, `_error_page.html` | 6 | | |
| Emails | `email/`, `admissions/email/`, `founding/email/`, `registration/password_reset_email*` | ~14 | 2 | ~12 |
| Receipts and PDFs | `payments/_receipt_print.html`, `apps/reports/pdf.py` (ReportLab) | 1 + 4 PDFs | | |
| SEO text | `seo/` | | | 2 |

## CSS, JS and images

- **CSS**: `assets/app.css` (5,753 lines, Tailwind v4 source) builds `static/css/app.css`. `static/css/password-controls.css` (160 lines). `static/css/vendor/driver.css` (the tour library).
- **JS**: `static/js/` `ui.js`, `sc.js`, `landing.js`, `record.js`, `money.js`, `datepicker.js`, `password.js`, `push.js`, `tour.js`, `family-builder.js`, plus vendor `driver.js`.
- **Images**: `static/img/` `schoolcord-logo.svg`, `schoolcord-logo.png`, `schoolcord-mark.svg`, `apple-touch-icon.png`, `icon-192.png`, `icon-512.png`, `icon-maskable-512.png`, `hero-classroom.jpg`. `static/offline.html`.
- **Fonts**: self-hosted in `static/fonts/` (Plus Jakarta Sans in use; Public Sans, IBM Plex Mono, Playfair, Bricolage, Figtree and JetBrains Mono are also on disk).

## Where things are defined today

| What | Where |
| --- | --- |
| Colours | `assets/app.css` `@theme` (brand, ink, fee states, accent, panel, mint), `:root[data-theme="dark"]` overrides, the sc-* page variables (`--sc-navy`, `--sc-mint`, ...) near the end. Hard-coded hex also in email shells (`email/_base.html`, `admissions/email/_base.html`, each email), `_error_page.html`, `admin/base_site.html`, `apps/reports/pdf.py`, `static/js/landing.js`, `password-controls.css`, `apps/core/pwa.py` (theme colour), `apps/schools/admin.py`. |
| Fonts | `@font-face` + `--font-sans` / `--font-mono` in `assets/app.css`; email shells name system stacks. |
| Buttons | `.btn`, `.btn-primary`, `.btn-secondary`, `.btn-ghost`, `.btn-danger`, `.btn-lime`, `.pill-btn`, `.btn-full` (app); `.sc-pill-*` (public sc-* pages); `email/_button.html`. |
| Form fields | `.field-label`, `.field-input`, `.field-error` (app, via `StyledFormMixin` in `apps/core/forms.py`); `.sc-input` / `.sc-form .field-input` (public pages). |
| Logo | `static/img/schoolcord-*.svg/png`, `partials/_brand_mark.html`, `sc/_logo.html`, `email/_base.html`, PWA icons in `apps/core/pwa.py`, `base.html` favicon links, `parents/staff/poster.html`. |
