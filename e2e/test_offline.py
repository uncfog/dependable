"""Working offline, in a real browser with the network switched off.

Each test sets a device up the way staff do (sign in online once, set a PIN in
the workspace at /office/), then works with the connection off, slow, dropping,
or on two devices at once, and checks what reaches the database.
"""

from __future__ import annotations

from decimal import Decimal

from django.test import override_settings

try:
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
except ImportError:  # the tests skip themselves without Playwright
    PlaywrightTimeout = Exception

from apps.offline.models import SyncAction
from apps.payments.models import Payment
from apps.students.models import Student

from .test_smoke import DESKTOP, PHONE, BrowserTestCase

PIN = "2468"


@override_settings(PWA_ENABLED=True)
class OfflineWorkspaceTests(BrowserTestCase):
    # -- helpers ----------------------------------------------------------------

    def set_up_device(self, role="owner", viewport=PHONE, pin=PIN):
        page = self.page_for(viewport)
        self.sign_in(page, role)
        page.evaluate("navigator.serviceWorker.ready.then(() => true)")
        # A page that loaded before the worker was active is taken over by its
        # clients.claim(); on a slow CI runner that can lag well behind `ready`.
        # Staff reach /office/ on a later page load, which the worker always
        # controls, so a reload here is that later load, not a way round it.
        try:
            page.wait_for_function("navigator.serviceWorker.controller !== null", timeout=5000)
        except PlaywrightTimeout:
            page.reload()
            page.wait_for_function("navigator.serviceWorker.controller !== null")
        page.add_init_script("window.print = () => { window.__printed = true; }")
        self.go(page, "/office/")
        page.wait_for_selector("text=Set a PIN for this device")
        page.fill('input[name="pin0"]', pin)
        page.fill('input[name="pin1"]', pin)
        page.click("button:has-text('Save PIN')")
        page.wait_for_selector(".office-app")
        return page

    def offline(self, page):
        page.context.set_offline(True)
        self.addCleanup(page.context.set_offline, False)
        page.wait_for_function("!navigator.onLine")

    def open_student(self, page, name):
        page.click(".office-tab:has-text('Students')")
        page.fill('input[type="search"]', name)
        page.locator(".office-row", has=page.get_by_text(name, exact=True)).first.click()
        page.wait_for_selector(f".office-card h2:text-is('{name}')")

    def record_payment(self, page, name, amount, method="Cash", reference=""):
        self.open_student(page, name)
        page.click("button:has-text('Record payment')")
        page.fill('.sheet input[name="amount"]', str(amount))
        page.click(f".sheet .office-chip:has-text('{method}')")
        if reference:
            page.fill('.sheet input[name="reference"]', reference)
        page.click(".sheet button:has-text('Save payment')")
        page.wait_for_selector(".sheet .office-receipt")
        number = page.inner_text(".sheet .office-receipt-number")
        page.click(".sheet button:has-text('Close')")
        return number

    def badge(self, page):
        return page.inner_text(".office-top [data-net-badge]")

    def wait_synced(self, page, timeout=30000):
        page.wait_for_function(
            """async () => { const q = await SCDB.queue(); return q.length > 0 && q.every(i => i.status === 'synced'); }""",
            timeout=timeout,
        )
        page.wait_for_function(
            "document.querySelector('.office-top [data-net-badge]').getAttribute('data-state') === 'online'",
            timeout=timeout,
        )

    def queue(self, page):
        return page.evaluate("SCDB.queue()")

    def student(self, number):
        return f"Oluwadamilola Adeyemi{number}"

    # -- the main flow ----------------------------------------------------------

    def test_offline_payment_new_student_and_receipt_sync_once(self):
        page = self.set_up_device("owner")
        self.offline(page)
        page.reload(wait_until="domcontentloaded")  # the kept page opens with no network
        page.wait_for_selector(".office-app")
        self.assertIn("You're offline. You can keep working.", page.inner_text(".office-banner"))

        number = self.record_payment(page, self.student(1), 5000)
        self.assertEqual(number, "T-0001")

        # A provisional receipt prints, marked as such.
        page.click(".office-tab:has-text('Payments')")
        page.locator(".office-row", has_text="T-0001").click()
        self.assertIn("Provisional receipt", page.inner_text(".sheet"))
        page.click(".sheet button:has-text('Print')")
        self.assertTrue(page.evaluate("window.__printed === true"))
        self.assertIn("T-0001", page.inner_text("#print-area"))
        self.assertIn("Waiting to sync", page.inner_text("#print-area"))
        page.click(".sheet button:has-text('Close')")

        # A new student, and a payment for them, before either reaches the server.
        page.click(".office-tab:has-text('Students')")
        page.click("button:has-text('Add student')")
        page.fill('.sheet input[name="first_name"]', "Chidi")
        page.fill('.sheet input[name="last_name"]', "Eze")
        page.fill('.sheet input[name="admission_number"]', "BF/2026/500")
        page.select_option('.sheet select[name="school_class"]', label="JSS 1A")
        page.select_option('.sheet select[name="sex"]', value="male")
        page.fill('.sheet input[name="parent_name"]', "Mrs Eze")
        page.fill('.sheet input[name="parent_phone"]', "08035556666")
        page.click(".sheet button:has-text('Add student')")
        page.wait_for_selector(".sheet", state="detached")
        self.assertEqual(self.record_payment(page, "Chidi Eze", 3000), "T-0002")

        self.assertEqual(self.badge(page), "Offline (3 waiting)")
        self.assertEqual(Payment.all_objects.count(), 1)
        self.assertFalse(Student.all_objects.filter(first_name="Chidi").exists())

        page.context.set_offline(False)
        self.wait_synced(page)

        chidi = Student.all_objects.get(first_name="Chidi", last_name="Eze")
        self.assertEqual(Payment.all_objects.filter(student=chidi).get().amount, Decimal("3000"))
        self.assertEqual(Payment.all_objects.filter(student=self.students[0], amount=Decimal("5000")).count(), 1)
        self.assertEqual(SyncAction.all_objects.count(), 3)

        # Sent again (another tab, a retry after a lost answer): still saved once.
        page.evaluate("""async () => {
            for (const item of await SCDB.queue()) await SCDB.update(item.id, { status: 'waiting' });
            return SCSync.run({ manual: true });
        }""")
        self.wait_synced(page)
        self.assertEqual(Payment.all_objects.count(), 3)
        self.assertEqual(Student.all_objects.filter(first_name="Chidi").count(), 1)

        # Every copy now shows the final number.
        final = Payment.all_objects.get(student=self.students[0], amount=Decimal("5000")).receipt_number
        page.click(".office-tab:has-text('Payments')")
        page.locator(".office-row", has_text=final).first.click()
        self.assertIn(final, page.inner_text(".sheet .office-receipt-number"))
        self.assertNotIn("Provisional", page.inner_text(".sheet"))
        self.assertEqual(page.script_errors, [])

    def test_a_connection_that_drops_mid_sync_saves_once(self):
        page = self.set_up_device("bursar")
        # The first send reaches the server and is saved, then the connection
        # drops before the answer comes back.
        page.evaluate("""() => {
            const real = window.fetch.bind(window);
            window.__dropped = 0;
            window.fetch = (url, options) => {
                if (String(url).includes('/offline/api/sync/') && !window.__dropped) {
                    window.__dropped = 1;
                    window.__log = (window.__log || []).concat(['send']); return real(url, options).then((r) => r.text().then((t) => { window.__log.push(r.status + t.slice(0, 200)); throw new TypeError('Failed to fetch'); }), (e) => { window.__log.push('err ' + e); throw e; });
                }
                return real(url, options);
            };
        }""")
        self.record_payment(page, self.student(2), 4000, method="Transfer", reference="TRF-778")
        page.wait_for_function("(window.__log || []).length >= 2")  # sent, answered, answer lost
        page.wait_for_function("async () => { const q = await SCDB.queue(); return Boolean(q[0] && q[0].status === 'waiting' && q[0].attempts >= 1); }")
        self.assertEqual(Payment.all_objects.filter(student=self.students[1]).count(), 1)

        page.click(".office-tab:has-text('Waiting to sync')")
        page.click(".office-main button:has-text('Sync now')")
        self.wait_synced(page)
        self.assertEqual(Payment.all_objects.filter(student=self.students[1]).count(), 1)
        item = self.queue(page)[0]
        self.assertTrue(item["receipt"].startswith("RCP-"))

    def test_a_throttled_connection_still_gets_there(self):
        page = self.set_up_device("bursar")
        cdp = page.context.new_cdp_session(page)
        cdp.send("Network.enable")
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 1500,
            "downloadThroughput": 20 * 1024, "uploadThroughput": 10 * 1024,
        })
        self.record_payment(page, self.student(3), 2500)
        self.wait_synced(page, timeout=60000)
        self.assertEqual(Payment.all_objects.filter(student=self.students[2]).count(), 1)

    def test_two_devices_paying_for_the_same_student(self):
        phone = self.set_up_device("owner")
        laptop = self.set_up_device("bursar", viewport=DESKTOP)
        self.offline(phone)
        self.offline(laptop)
        self.assertEqual(self.record_payment(phone, self.student(4), 5000), "T-0001")
        self.assertEqual(self.record_payment(laptop, self.student(4), 7000), "T-0001")

        phone.context.set_offline(False)
        laptop.context.set_offline(False)
        self.wait_synced(phone)
        self.wait_synced(laptop)
        amounts = sorted(p.amount for p in Payment.all_objects.filter(student=self.students[3]))
        self.assertEqual(amounts, [Decimal("5000"), Decimal("7000")])
        numbers = {self.queue(phone)[0]["receipt"], self.queue(laptop)[0]["receipt"]}
        self.assertEqual(len(numbers), 2)

    # -- security ---------------------------------------------------------------

    def test_a_device_offline_too_long_must_sign_in_again(self):
        page = self.set_up_device("bursar")
        self.offline(page)
        self.record_payment(page, self.student(5), 1000)
        page.evaluate("""async () => {
            const s = await SCDB.get('meta', 'session');
            s.last_online = Date.now() - 15 * 86400000;
            await SCDB.set('meta', 'session', s);
        }""")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector(".office-gate-title:has-text('Sign in again')")
        self.assertIn("more than 14 days", page.inner_text(".office-gate"))
        self.assertIn("1 unsent change is kept", page.inner_text(".office-gate"))
        self.assertNotIn("Adeyemi", page.content())
        self.assertEqual(len(self.queue(page)), 1)

    def test_lock_unlock_change_pin_and_too_many_wrong_pins(self):
        page = self.set_up_device("bursar")
        page.click(".office-menu button[aria-label='More']")
        page.click("button:has-text('Change PIN')")
        page.fill('.sheet input[name="pin0"]', PIN)
        page.fill('.sheet input[name="pin1"]', "13579")
        page.fill('.sheet input[name="pin2"]', "13579")
        page.click(".sheet button:has-text('Change PIN')")
        page.wait_for_selector(".sheet", state="detached")

        page.click(".office-menu button[aria-label='More']")
        page.click("button:has-text('Lock now')")
        page.wait_for_selector("text=Enter your PIN")
        self.assertFalse(page.is_visible(".office-app"))
        page.fill('input[name="pin0"]', PIN)  # the old one
        page.click("button:has-text('Unlock')")
        page.wait_for_selector("text=That PIN is not right. 4 tries left.")
        page.fill('input[name="pin0"]', "13579")
        page.click("button:has-text('Unlock')")
        page.wait_for_selector(".office-app", state="visible")

        # The PIN is stored salted and hashed, never as typed.
        session = page.evaluate("SCDB.get('meta', 'session')")
        self.assertNotIn("13579", str(session))
        self.assertEqual(len(session["pin"]["salt"]), 32)
        self.assertEqual(page.evaluate("Object.keys(localStorage).filter(k => !k.startsWith('schoolcord-tour') && k !== 'schoolcord-theme')"), [])

        page.click(".office-menu button[aria-label='More']")
        page.click("button:has-text('Lock now')")
        for _ in range(5):
            page.wait_for_selector('input[name="pin0"]')
            page.fill('input[name="pin0"]', "0000")
            page.click("button:has-text('Unlock')")
            page.wait_for_timeout(400)
        page.wait_for_selector(".office-gate-title:has-text('Locked')")

    def test_inactivity_locks_the_workspace(self):
        page = self.set_up_device("bursar")
        page.evaluate("""async () => {
            const s = await SCDB.get('meta', 'session');
            s.activity = Date.now() - 6 * 60000;
            await SCDB.set('meta', 'session', s);
        }""")
        page.context.set_offline(True)
        self.addCleanup(page.context.set_offline, False)
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("text=Enter your PIN")

    def test_signing_out_with_unsent_changes_warns_then_clears(self):
        page = self.set_up_device("bursar")
        self.offline(page)
        self.record_payment(page, self.student(6), 1500)
        messages = []

        page.once("dialog", lambda dialog: (messages.append(dialog.message), dialog.dismiss()))
        page.click(".office-menu button[aria-label='More']")
        page.click("button:has-text('Sign out of this device')")
        page.wait_for_timeout(500)
        self.assertIn("1 change hasn\u2019t reached the server", messages[0])
        self.assertEqual(len(self.queue(page)), 1)

        page.once("dialog", lambda dialog: dialog.accept())
        page.click(".office-menu button[aria-label='More']")
        page.click("button:has-text('Sign out of this device')")
        page.wait_for_selector("text=Everything from this device was deleted")
        self.assertEqual(self.queue(page), [])
        self.assertIsNone(page.evaluate("SCDB.get('meta', 'session')"))
        self.assertIsNone(page.evaluate("SCDB.get('data', 'snapshot')"))

    def test_the_app_logout_warns_about_unsent_changes(self):
        page = self.set_up_device("bursar", viewport=DESKTOP)
        page.context.route("**/offline/api/sync/", lambda route: route.abort("connectionrefused"))
        self.record_payment(page, self.student(7), 1500)
        self.go(page, "/payments/")
        page.wait_for_selector("[data-net-badge]:not([hidden])")
        messages = []
        page.once("dialog", lambda dialog: (messages.append(dialog.message), dialog.dismiss()))
        page.locator("form[action='/accounts/logout/'] button").first.click()
        page.wait_for_timeout(1500)
        self.assertTrue(messages and "reached the server" in messages[0])
        self.assertIn("/payments/", page.url)

        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("form[action='/accounts/logout/'] button").first.click()
        page.wait_for_function("!location.pathname.startsWith('/payments/')")
        page.wait_for_load_state()
        self.go(page, "/office/")
        page.wait_for_selector("text=Work offline on this device")
        self.assertEqual(self.queue(page), [])

    def test_another_person_signing_in_clears_the_device(self):
        page = self.set_up_device("owner", viewport=DESKTOP)
        owner_pk = self.users["owner"].pk
        page.context.clear_cookies()
        self.sign_in(page, "bursar")
        # The owner's copy and PIN are gone as soon as the bursar's first page loads.
        page.wait_for_function(f"""async () => {{
            const s = await SCDB.get('meta', 'session');
            return !s || (s.user_id !== {owner_pk} && !s.pin);
        }}""")
        self.go(page, "/office/")
        page.wait_for_selector("text=Set a PIN for this device")
        snapshot = page.evaluate("async () => (await SCDB.get('data', 'snapshot')).user.id")
        self.assertEqual(snapshot, self.users["bursar"].pk)

    def test_a_bursar_sees_no_add_student_and_network_actions_are_disabled(self):
        page = self.set_up_device("bursar")
        self.assertEqual(page.locator("button:has-text('Add student')").count(), 0)
        self.offline(page)
        page.click(".office-tab:has-text('Waiting to sync')")
        page.wait_for_selector(".office-main h3:text-is('Needs a connection')")
        text = page.inner_text(".office-main")
        for words in ("Online payments by parents", "Matching bank alerts", "Sending email or SMS",
                      "Adding staff or changing roles"):
            self.assertIn(words, text)
        self.assertIn("Needs a connection", text)
