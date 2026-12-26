"""Does the app actually work in a browser, at desk and at phone size?

The Django suite never runs the JavaScript or lays out a page, which is how page
overflow on phones went unnoticed. These sign in as each role, open the screens that
role lives on, and take a payment. They are deliberately few: a smoke test that
takes twenty minutes stops being run.

    pip install -r requirements-dev.txt
    playwright install chromium
    python manage.py test e2e

No browser download? ``E2E_BROWSER_CHANNEL=msedge`` or ``chrome`` uses an installed one.

Not part of ``manage.py test apps``, so the main suite does not need a browser.
"""

from __future__ import annotations

import os
import unittest
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase

from apps.academics.models import Class, Level
from apps.core.roles import Role
from apps.fees.models import FeeComponent, FeeStructure, Term, TermSequence
from apps.payments.models import Payment
from django.test import override_settings

from apps.families.models import Family
from apps.families.services import link
from apps.payments.models import PaymentTransaction
from apps.schools.models import Branch, School, SchoolModule, SchoolStatus
from apps.students.models import Sex, Student

# Playwright's sync API runs an event loop on this thread, which Django would
# otherwise take to mean its database calls are being made from async code.
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

try:
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None
    PlaywrightTimeout = Exception

PASSWORD = "e2e-only-not-a-real-password-41"
DESKTOP = {"width": 1440, "height": 900}
PHONE = {"width": 375, "height": 812}

#: Who lands where, and the screens each of them uses most.
ROLES = {
    "platform": ("/platform/", ["/platform/schools/", "/staff/"]),
    "owner": ("/school/", ["/students/", "/payments/", "/reports/", "/fees/"]),
    "principal": ("/branch/", ["/students/", "/payments/", "/reports/"]),
    "bursar": ("/finance/", ["/payments/", "/payments/record/",
                             "/payments/family/", "/families/"]),
}


#: Open to every role, and the screens most likely to be wide.
EVERY_ROLE_ALSO_OPENS = ["/students/", "/payments/", "/payments/record/",
                         "/payments/pending/", "/fees/",
                         "/academics/classes/", "/academics/subjects/",
                         "/accounts/settings/"]


@unittest.skipIf(sync_playwright is None, "Playwright is not installed.")
class BrowserTestCase(StaticLiveServerTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        channel = os.environ.get("E2E_BROWSER_CHANNEL") or None
        cls.browser = cls.playwright.chromium.launch(channel=channel)

    @staticmethod
    def wait_for_service_worker(page):
        """Wait until the service worker controls the page.

        A page that loaded before the worker was active is taken over by its
        clients.claim(); on a slow CI runner that can lag well behind `ready`.
        Staff reach the next screen on a later page load, which the worker
        always controls, so a reload here is that later load, not a way round it.
        """
        page.evaluate("navigator.serviceWorker.ready.then(() => true)")
        try:
            page.wait_for_function("navigator.serviceWorker.controller !== null", timeout=5000)
        except PlaywrightTimeout:
            page.reload()
            page.wait_for_function("navigator.serviceWorker.controller !== null")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        User = get_user_model()
        school = School.all_objects.create(
            name="Bright Future Academy", status=SchoolStatus.ACTIVE
        )
        # With the paid modules on: they add buttons to the page headers, and that is
        # the layout real schools have to fit on a phone.
        for key in ("messaging", "admissions", "families"):
            SchoolModule.all_objects.create(school=school, key=key, enabled=True)
        branch = Branch.all_objects.create(school=school, name="Main Campus")
        klass = Class.all_objects.create(
            branch=branch, name="JSS 1", stream="A",
            level=Level.JUNIOR_SECONDARY, year_in_level=1,
        )
        term = Term.all_objects.create(
            branch=branch, name="First Term 2026/2027", academic_year="2026/2027",
            sequence=TermSequence.FIRST, is_current=True,
        )
        structure = FeeStructure.all_objects.create(school_class=klass, term=term)
        FeeComponent.all_objects.create(
            fee_structure=structure, name="School Fees", amount=Decimal("50000")
        )
        self.students = [
            Student.all_objects.create(
                branch=branch, school_class=klass,
                admission_number=f"BF/2026/{number:03d}",
                first_name="Oluwadamilola", last_name=f"Adeyemi{number}",
                sex=Sex.FEMALE, parent_name="Mrs Ngozi Adeyemi",
                parent_phone="08034129876",
            )
            for number in range(1, 13)
        ]
        Payment.all_objects.create(
            branch=branch, student=self.students[0], term=term, amount=Decimal("20000"),
            reference="TELLER-0001",
        )
        self.users = {
            "platform": User.objects.create_user(
                "e2e.platform", password=PASSWORD, role=Role.PLATFORM_OWNER
            ),
            "owner": User.objects.create_user(
                "e2e.owner", password=PASSWORD, role=Role.SCHOOL_OWNER, school=school
            ),
            "principal": User.objects.create_user(
                "e2e.principal", password=PASSWORD, role=Role.PRINCIPAL,
                school=school, branch=branch,
            ),
            "bursar": User.objects.create_user(
                "e2e.bursar", password=PASSWORD, role=Role.BURSAR,
                school=school, branch=branch,
            ),
        }

    def page_for(self, viewport):
        context = self.browser.new_context(viewport=viewport)
        self.addCleanup(context.close)
        page = context.new_page()
        page.script_errors = []
        page.on("pageerror", lambda error: page.script_errors.append(str(error)))
        return page

    def go(self, page, path):
        return page.goto(self.live_server_url + path, wait_until="domcontentloaded")

    def sign_in(self, page, role):
        user = self.users[role]
        # The tour would otherwise open over the first screen.
        page.add_init_script(
            f"try {{ localStorage.setItem('schoolcord-tour-seen:{user.pk}', 'yes'); }} catch (e) {{}}"
        )
        self.go(page, "/accounts/login/")
        page.fill('input[name="username"]', user.username)
        page.fill('input[name="password"]', PASSWORD)
        page.click('button[type="submit"]:has-text("Log in")')
        page.wait_for_url(f"**{ROLES[role][0]}")


class FamilyPaymentTests(BrowserTestCase):
    def family(self):
        school = self.users["bursar"].school
        family = Family.all_objects.create(school=school, name="The Adeyemis")
        for student in self.students[1:3]:
            link(family, student)
        return family

    def test_a_bursar_records_and_shares_in_one_step_on_a_phone(self):
        family = self.family()
        page = self.page_for(PHONE)
        self.sign_in(page, "bursar")

        # Arriving from the family picks both children, who owe 50,000 each.
        self.go(page, f"/payments/record/?family={family.pk}")
        self.assertEqual(page.locator("[data-child-card]").count(), 2)
        page.locator('input[name="amount"]').press_sequentially("70000", delay=10)
        self.assertEqual(page.input_value('input[name="amount"]'), "70,000")
        # In proportion is the default: 35,000 each.
        shares = page.locator("[data-share-amount]")
        self.assertEqual(shares.all_inner_texts(), ["\u20a635,000", "\u20a635,000"])
        page.click('label.pill-tab-radio:has-text("Oldest debt first")')
        self.assertEqual(
            sorted(shares.all_inner_texts()), ["\u20a620,000", "\u20a650,000"]
        )
        page.click('label.choice-chip:has-text("Transfer")')
        page.fill('input[name="reference"]', "FT7788")
        page.click('button[data-continue]:has-text("\u20a670,000 for 2 children")')
        page.wait_for_selector("[data-record-confirm]")
        page.click('button[value="confirm"]')
        page.wait_for_url("**/recorded/")

        txn = PaymentTransaction.all_objects.get(family=family)
        self.assertEqual(txn.unallocated, Decimal("0"))
        self.assertEqual(
            sorted(p.amount for p in txn.shares()), [Decimal("20000"), Decimal("50000")]
        )
        self.assertEqual(
            page.evaluate(
                "document.documentElement.scrollWidth - document.documentElement.clientWidth"
            ),
            0,
        )
        self.assertEqual(page.script_errors, [])


@override_settings(PWA_ENABLED=True)
class InstalledAppTests(BrowserTestCase):
    def ready(self, page):
        """Wait until the service worker controls the page, then load through it."""
        self.wait_for_service_worker(page)

    def test_a_private_page_is_never_stored_and_offline_shows_nothing_of_it(self):
        page = self.page_for(PHONE)
        self.sign_in(page, "bursar")
        self.ready(page)
        self.go(page, "/payments/")
        self.go(page, f"/students/{self.students[0].pk}/")

        stored = page.evaluate(
            """async () => {
                const urls = [];
                for (const name of await caches.keys()) {
                    for (const request of await (await caches.open(name)).keys()) {
                        urls.push(new URL(request.url).pathname);
                    }
                }
                return urls;
            }"""
        )
        self.assertTrue(stored)
        # Static files, and the offline workspace's page, which holds no data of its own.
        self.assertEqual([url for url in stored if not url.startswith("/static/")], ["/office/"])

        page.context.set_offline(True)
        self.addCleanup(page.context.set_offline, False)
        page.goto(self.live_server_url + "/payments/", wait_until="domcontentloaded")
        # Staff get the offline workspace's gate: no PIN set yet, so nothing opens.
        page.wait_for_selector(".office-gate-title")
        self.assertIn("offline", page.locator("h1").inner_text().lower())
        self.assertNotIn("TELLER-0001", page.content())
        self.assertNotIn("Adeyemi", page.content())

    def test_the_install_offer_can_be_dismissed_for_good(self):
        page = self.page_for(PHONE)
        self.sign_in(page, "bursar")
        offer = page.locator("[data-install-prompt]")
        self.assertFalse(offer.is_visible())

        page.evaluate("window.dispatchEvent(new Event('beforeinstallprompt'))")
        self.assertTrue(offer.is_visible())

        page.click("[data-install-dismiss]")
        self.assertFalse(offer.is_visible())

        self.go(page, "/students/")
        page.evaluate("window.dispatchEvent(new Event('beforeinstallprompt'))")
        self.assertFalse(page.locator("[data-install-prompt]").is_visible())


class HeaderTests(BrowserTestCase):
    def test_the_phone_header_is_a_light_bar_with_readable_ink_in_both_themes(self):
        """On a phone the header is the redesign's white bar: ink on surface."""
        page = self.page_for(PHONE)
        self.sign_in(page, "bursar")
        self.go(page, "/students/")
        for theme in ("light", "dark"):
            page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
            colours = page.evaluate(
                "() => { const h = document.querySelector('.app-header');"
                " return [getComputedStyle(h.querySelector('h1')).color,"
                " getComputedStyle(h).backgroundColor]; }"
            )
            self.assertNotEqual(colours[0], colours[1], theme)

    def test_the_title_is_cream_on_the_navy_band_at_a_desk(self):
        page = self.page_for(DESKTOP)
        self.sign_in(page, "bursar")
        for theme in ("light", "dark"):
            page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
            colour = page.evaluate(
                "getComputedStyle(document.querySelector('.app-header h1')).color"
            )
            self.assertEqual(colour, "rgb(251, 250, 246)", theme)  # cream on navy


class EveryRoleTests(BrowserTestCase):
    def check_role(self, role, viewport):
        page = self.page_for(viewport)
        self.sign_in(page, role)
        home, screens = ROLES[role]
        for path in [home, *screens]:
            with self.subTest(role=role, path=path):
                response = self.go(page, path)
                self.assertLess(response.status, 400)
                self.assertTrue(page.locator("main").is_visible())
        self.assertEqual(page.script_errors, [])

    def test_platform_at_a_desk(self):
        self.check_role("platform", DESKTOP)

    def test_platform_on_a_phone(self):
        self.check_role("platform", PHONE)

    def test_owner_at_a_desk(self):
        self.check_role("owner", DESKTOP)

    def test_owner_on_a_phone(self):
        self.check_role("owner", PHONE)

    def test_principal_at_a_desk(self):
        self.check_role("principal", DESKTOP)

    def test_principal_on_a_phone(self):
        self.check_role("principal", PHONE)

    def test_bursar_at_a_desk(self):
        self.check_role("bursar", DESKTOP)

    def test_bursar_on_a_phone(self):
        self.check_role("bursar", PHONE)


class TakingAPaymentTests(BrowserTestCase):
    def take_a_payment(self, viewport):
        page = self.page_for(viewport)
        self.sign_in(page, "bursar")
        self.go(page, "/payments/record/")

        child = self.students[1]
        page.locator("[data-record-search]").press_sequentially(child.last_name, delay=20)
        page.locator("[data-results] button.list-row", has_text=child.last_name).first.click()
        page.wait_for_selector("[data-child-card]")
        page.fill('input[name="amount"]', "15000")
        # No method is chosen for you; cash needs no reference.
        page.click('label.choice-chip:has-text("Cash")')
        self.assertFalse(page.locator('input[name="reference"]').is_visible())
        page.click("button[data-continue]")
        # The server's confirm step says what will be recorded.
        page.wait_for_selector("[data-record-confirm]")
        self.assertIn("15,000", page.content())
        page.click('button[value="confirm"]:has-text("Yes, I received it")')
        page.wait_for_url("**/recorded/")

        payment = Payment.all_objects.get(student=child)
        self.assertEqual(payment.amount, Decimal("15000"))
        self.assertIn(payment.receipt_number, page.content())
        self.assertEqual(page.script_errors, [])

    def test_at_a_desk(self):
        self.take_a_payment(DESKTOP)

    def test_on_a_phone(self):
        self.take_a_payment(PHONE)


class PhoneLayoutTests(BrowserTestCase):
    """What a phone-sized page must not do, on every screen each role uses."""

    def setUp(self):
        super().setUp()
        self.page = self.page_for(PHONE)

    def open(self, role, path):
        self.sign_in(self.page, role)
        self.go(self.page, path)
        return self.page

    def overflow(self) -> int:
        return self.page.evaluate(
            "document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )

    def check_every_screen(self, role):
        self.sign_in(self.page, role)
        home, screens = ROLES[role]
        for path in [home, *screens, *EVERY_ROLE_ALSO_OPENS]:
            with self.subTest(role=role, path=path):
                self.assertLess(self.go(self.page, path).status, 400)
                self.assertLessEqual(self.overflow(), 0)
                # The title used to be squeezed away to nothing by the buttons. The
                # overviews hide theirs on a phone on purpose: the greeting and the
                # figures lead there.
                title = self.page.locator("header h1")
                if "max-lg:sr-only" not in (title.get_attribute("class") or ""):
                    self.assertGreater(title.bounding_box()["width"], 100)

    def test_nothing_overflows_for_the_platform(self):
        self.check_every_screen("platform")

    def test_nothing_overflows_for_the_owner(self):
        self.check_every_screen("owner")

    def test_nothing_overflows_for_the_principal(self):
        self.check_every_screen("principal")

    def test_nothing_overflows_for_the_bursar(self):
        self.check_every_screen("bursar")

    def test_a_table_becomes_labelled_cards(self):
        # Payments is a list of rows on a phone now; Daily payments is still a table.
        page = self.open("bursar", "/payments/daily/")

        # Kept for screen readers, in a one-pixel box, rather than removed.
        self.assertLessEqual(page.locator("#main thead").bounding_box()["height"], 1)
        cell = page.locator('#main td[data-label="Status"]').first
        self.assertTrue(cell.is_visible())
        self.assertEqual(
            page.evaluate(
                "getComputedStyle(document.querySelector('#main tbody tr')).display"
            ),
            "grid",
        )

    def row_height(self) -> float:
        return self.page.evaluate(
            """() => {
                const rows = [...document.querySelectorAll('#main tbody tr')];
                return rows.reduce((total, row) => total + row.getBoundingClientRect().height, 0)
                    / rows.length;
            }"""
        )

    def test_long_lists_stay_short_enough_to_work_through(self):
        self.sign_in(self.page, "bursar")
        for path, most in (("/payments/daily/", 220), ("/payments/", 160), ("/students/", 190)):
            with self.subTest(path=path):
                self.go(self.page, path)
                self.assertLessEqual(self.row_height(), most)

    def test_what_a_list_hides_on_a_phone_is_still_there_at_a_desk(self):
        page = self.page_for(DESKTOP)
        self.sign_in(page, "bursar")
        self.go(page, "/payments/")
        self.assertTrue(page.locator('th:has-text("Method")').is_visible())
        self.assertEqual(
            page.evaluate("getComputedStyle(document.querySelector('#main tbody tr')).display"),
            "table-row",
        )

    def test_links_in_a_list_are_big_enough_to_press(self):
        self.sign_in(self.page, "bursar")
        for path in ("/payments/daily/", "/payments/", "/students/"):
            with self.subTest(path=path):
                self.go(self.page, path)
                smallest = self.page.evaluate(
                    """() => Math.min(...[...document.querySelectorAll('#main td a')]
                        .filter(a => a.getBoundingClientRect().height > 0)
                        .map(a => a.getBoundingClientRect().height))"""
                )
                self.assertGreaterEqual(smallest, 44)

    def test_filters_start_closed_and_open_on_a_press(self):
        page = self.open("bursar", "/payments/")
        search = page.locator('input[name="q"]')

        self.assertFalse(search.is_visible())
        page.get_by_role("button", name="Search and filter").click()
        self.assertTrue(search.is_visible())

    def test_filters_stay_open_when_a_search_is_applied(self):
        page = self.open("bursar", "/students/?q=Adeyemi1")

        self.assertTrue(page.locator('#id_q').is_visible())

    def test_the_bottom_bar_is_there_and_me_leads_to_everything(self):
        page = self.open("bursar", "/finance/")

        self.assertTrue(page.locator(".bottom-nav").is_visible())
        self.assertEqual(page.locator("#mobile-nav-open").count(), 0)
        # Me is a "More" tile on the Home tab now, not its own bar button.
        page.locator('.bottom-nav a[data-tour="tab-home"]').click()
        page.wait_for_load_state("load")
        page.locator('a.service-tile[href="/me/"]').click()
        page.wait_for_url("**/me/")
        page.locator('main a[href="/services/"]').first.click()
        page.wait_for_url("**/services/")
        self.assertTrue(page.locator('main a[href="/fees/"]').first.is_visible())

    def test_the_bottom_bar_does_not_hide_the_end_of_a_page(self):
        page = self.open("owner", "/students/new/")
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        button = page.locator('main button[type="submit"]').last

        self.assertLessEqual(
            button.bounding_box()["y"] + button.bounding_box()["height"],
            page.locator(".bottom-nav").bounding_box()["y"],
        )

    def test_the_header_and_bottom_bar_cover_the_page_as_it_scrolls(self):
        # Like a native app: content scrolls under the pinned header and the docked
        # bottom bar, never over them, and never shows around or below the bar.
        probe = """() => {
            window.scrollTo(0, 240);
            const w = window.innerWidth, h = window.innerHeight;
            const header = document.querySelector('.app-header');
            const bar = document.querySelector('.bottom-nav');
            const hb = header.getBoundingClientRect(), bb = bar.getBoundingClientRect();
            const hit = (x, y, el) => el.contains(document.elementFromPoint(x, y));
            return {
                headerTop: hb.top,
                // Without its own layer, a later card can paint over the header in
                // some engines (dark-mode cards on iOS) even where hit-testing misses it.
                headerLayer: Number(getComputedStyle(header).zIndex) || 0,
                header: [8, w / 2, w - 8].every(x => hit(x, hb.top + 4, header)),
                barBottom: Math.round(h - bb.bottom),
                barWidth: Math.round(bb.width - w),
                bar: [2, w / 2, w - 2].every(x => hit(x, h - 2, bar)),
            };
        }"""
        self.page.emulate_media(color_scheme="dark")
        self.sign_in(self.page, "owner")
        for path in ("/school/", "/students/", "/students/find/", "/payments/",
                     "/reports/", "/fees/", "/me/", "/services/"):
            with self.subTest(path=path):
                self.go(self.page, path)
                self.page.wait_for_load_state("load")
                found = self.page.evaluate(probe)
                self.assertEqual(found["headerTop"], 0)
                self.assertGreaterEqual(found["headerLayer"], 30)
                self.assertTrue(found["header"], "page content paints over the header")
                self.assertEqual(found["barBottom"], 0)
                self.assertEqual(found["barWidth"], 0)
                self.assertTrue(found["bar"], "page content shows around the bottom bar")

    def test_the_notifications_panel_opens_in_front_of_the_page(self):
        probe = """() => {
            const panel = document.querySelector('#bell-panel');
            const r = panel.getBoundingClientRect();
            return [[r.left + 20, r.top + 20], [r.left + r.width / 2, r.top + r.height / 2],
                    [r.right - 20, r.bottom - 20]]
                .every(([x, y]) => panel.contains(document.elementFromPoint(x, y)));
        }"""
        self.page.emulate_media(color_scheme="dark")
        self.sign_in(self.page, "principal")
        for path in ("/branch/", "/students/", "/me/"):
            with self.subTest(path=path):
                self.go(self.page, path)
                self.page.wait_for_load_state("load")
                self.page.locator("[data-bell-button]").first.click()
                self.page.locator("#bell-panel").wait_for(state="visible")
                self.assertTrue(self.page.evaluate(probe), "the page covers the panel")


class DeskLayoutTests(BrowserTestCase):
    def test_the_phone_only_parts_are_gone_at_a_desk(self):
        page = self.page_for(DESKTOP)
        self.sign_in(page, "bursar")
        self.go(page, "/students/")

        self.assertFalse(page.locator(".bottom-nav").is_visible())
        self.assertTrue(page.locator("#main thead th").first.is_visible())
        self.assertTrue(page.locator('#id_q').is_visible())
        self.assertFalse(page.get_by_role("button", name="Search and filter").is_visible())


class StudentSearchInTheBrowserTests(BrowserTestCase):
    def test_typing_a_name_offers_that_child(self):
        page = self.page_for(PHONE)
        self.sign_in(page, "bursar")
        self.go(page, "/payments/record/")

        page.locator("[data-record-search]").press_sequentially("Adeyemi3", delay=20)
        option = page.locator("[data-results] button.list-row").first
        option.wait_for(state="visible")

        self.assertIn(self.students[2].last_name, option.inner_text())


class FontTests(BrowserTestCase):
    def test_our_fonts_load_and_nothing_asks_a_third_party(self):
        page = self.page_for(PHONE)
        hosts = []
        page.on("request", lambda request: hosts.append(request.url.split("/")[2]))
        self.sign_in(page, "bursar")
        self.go(page, "/payments/")
        page.wait_for_load_state("networkidle")

        self.assertEqual(set(hosts), {self.live_server_url.split("/")[2]})
        self.assertTrue(page.evaluate("document.fonts.check('16px \"DM Sans\"')"))


@override_settings(PUBLIC_SIGNUP_ENABLED=True)  # the self-serve signup, kept behind a switch
class SignupStepperTests(BrowserTestCase):
    def test_a_new_school_walks_the_steps_to_the_bank_and_on_to_go_live(self):
        page = self.page_for(PHONE)
        self.go(page, "/signup/")
        form = page.locator("[data-signup-form]")

        # Step 1 will not move on without the terms box.
        form.locator('[name="email"]').fill("stepper@school.example")
        page.locator('[data-signup-step="1"] [data-signup-next]').click()
        self.assertTrue(page.locator('[data-signup-step="1"]').is_visible())
        form.locator('[name="accept_terms"]').check()
        # The founding schools' "feedback and a testimonial" box, when it is asked.
        give_back = form.locator('[name="give_back"]')
        if give_back.count():
            give_back.check()
        page.locator('[data-signup-step="1"] [data-signup-next]').click()

        self.assertIn("Step 2 of 5", page.locator("[data-signup-label]").inner_text())
        form.locator('[name="school_name"]').fill("Stepper Academy")
        form.locator('[name="full_name"]').fill("Ada Stepper")
        form.locator('[name="phone"]').fill("0803 123 4567")
        form.locator('[name="state"]').select_option(index=1)
        city = form.locator('[name="city"]')
        city.select_option(city.evaluate(
            "s => [...s.options].find(o => o.value && o.value !== '__other__' && !o.disabled && !o.hidden"
            " && !(o.parentElement.disabled || o.parentElement.hidden)).value"
        ))
        page.locator('[data-signup-step="2"] label.sc-chip:has-text("Primary")').click()
        page.locator('[data-signup-step="2"] label.sc-chip:has-text("Bank transfer")').click()
        page.locator('[data-signup-step="2"] [data-signup-next]').click()

        form.locator('[name="password"]').fill("a-long-and-unusual-passphrase-42")
        form.locator('[name="password_confirm"]').fill("a-long-and-unusual-passphrase-42")
        page.locator('[data-signup-step="3"] button[type="submit"]').click()
        page.wait_for_url("**/welcome/bank/**")
        self.assertLessEqual(page.evaluate(
            "document.documentElement.scrollWidth - document.documentElement.clientWidth"
        ), 0)

        page.get_by_role("link", name="Skip", exact=True).click()

        # Step 5: the school fees for each class, then on to Go live.
        page.wait_for_url("**/welcome/fees/**")
        page.locator("input[data-money]").first.press_sequentially("45000", delay=10)
        page.get_by_role("button", name="Same for all").click()
        page.get_by_role("button", name="Save and continue").click()
        page.wait_for_url("**/founding/go-live/**")
        self.assertEqual(
            FeeComponent.all_objects.filter(
                fee_structure__school_class__school__name="Stepper Academy", amount=45000,
            ).count(),
            Class.all_objects.filter(school__name="Stepper Academy").count(),
        )
        self.assertEqual(page.script_errors, [])


class StudentFlowTests(BrowserTestCase):
    def test_students_to_find_a_student_to_a_profile_on_a_phone(self):
        page = self.page_for(PHONE)
        self.sign_in(page, "bursar")
        self.go(page, "/students/")

        # The Students screen is for finding a student: a name, then Next.
        page.fill("#hub-q", "Adeyemi1")
        page.get_by_role("button", name="Next").click()
        page.wait_for_url("**/students/find/?q=*")
        rows = page.locator("main .list-row")
        self.assertIn("Adeyemi1", rows.first.inner_text())

        rows.first.click()
        page.wait_for_url("**/students/*/")
        self.assertTrue(page.get_by_role("link", name="Record Payment").is_visible())
        self.assertLessEqual(page.evaluate(
            "document.documentElement.scrollWidth - document.documentElement.clientWidth"
        ), 0)
        self.assertEqual(page.script_errors, [])


def _vapid():
    from io import StringIO

    from django.core.management import call_command

    out = StringIO()
    call_command("vapid_keys", stdout=out)
    pairs = dict(line.split("=", 1) for line in out.getvalue().splitlines() if "=" in line)
    return {
        "WEBPUSH_VAPID_PUBLIC_KEY": pairs["VAPID_PUBLIC_KEY"],
        "WEBPUSH_VAPID_PRIVATE_KEY": pairs["VAPID_PRIVATE_KEY"],
        "WEBPUSH_VAPID_SUBJECT": "mailto:e2e@example.test",
        "PWA_ENABLED": True,
    }


class LiveNotificationTests(BrowserTestCase):
    """A new notice drops down as a banner without anyone turning anything on."""

    def test_a_new_notice_drops_down_as_a_banner(self):
        from apps.notifications.models import Kind, Notification

        page = self.page_for(PHONE)
        self.sign_in(page, "bursar")
        bursar = self.users["bursar"]
        Notification.objects.create(
            recipient=bursar, school_id=bursar.school_id, branch_id=bursar.branch_id,
            kind=Kind.PAYMENT_WAITING, title="Payment waiting for a check",
            body="₦20,000 for Ada", url="/payments/",
        )
        banner = page.locator(".live-banner")
        banner.wait_for(state="visible", timeout=20000)
        self.assertIn("Payment waiting for a check", banner.inner_text())
        self.assertIn("/notifications/", banner.locator("a").get_attribute("href"))
        self.assertEqual(page.locator(".bell-count").first.inner_text(), "1")

        banner.locator(".live-banner-close").click()
        banner.wait_for(state="detached", timeout=3000)
        self.assertEqual(page.script_errors, [])


class PhoneAlertsTests(BrowserTestCase):
    """Phone alerts ask once, from any page, and never from a settings switch."""

    def test_the_allow_sheet_shows_once_and_not_now_rests_it(self):
        with override_settings(**_vapid()):
            page = self.page_for(PHONE)
            # Headless Chromium answers "denied" before anyone is asked; a phone
            # that has never been asked says "default".
            page.add_init_script(
                "Object.defineProperty(Notification, 'permission', {get: () => 'default'});"
            )
            self.sign_in(page, "bursar")
            sheet = page.locator("[data-alerts-sheet]")
            sheet.wait_for(state="visible", timeout=10000)
            self.assertIn("Allow alerts", sheet.inner_text())

            page.click("[data-alerts-later]")
            sheet.wait_for(state="detached", timeout=3000)
            self.go(page, "/students/")
            page.wait_for_timeout(2500)
            self.assertEqual(page.locator("[data-alerts-sheet]").count(), 0)
            self.assertEqual(page.script_errors, [])

    def test_already_allowed_asks_nothing(self):
        with override_settings(**_vapid()):
            context = self.browser.new_context(viewport=PHONE)
            self.addCleanup(context.close)
            context.grant_permissions(["notifications"], origin=self.live_server_url)
            page = context.new_page()
            page.script_errors = []
            page.on("pageerror", lambda error: page.script_errors.append(str(error)))
            self.sign_in(page, "bursar")
            page.wait_for_timeout(2500)
            self.assertEqual(page.locator("[data-alerts-sheet]").count(), 0)
