/* The guided tour: where to click for the first things a school does, ending at
 * its next setup step.
 *
 * Built on Driver.js (MIT, vendored at static/js/vendor/driver.js.iife.js), which
 * does the parts that are genuinely fiddly -- cutting a hole in an overlay around
 * an arbitrary element, positioning a popover that stays on screen, trapping focus,
 * scrolling a target into view, and coping with a resize mid-tour. Writing that
 * again would be a worse version of it.
 *
 * WHAT THE TOUR POINTS AT
 *
 * Elements are found by `data-tour="<name>"`, never by class or by position. A
 * class is a styling decision and moves; `data-tour` is a promise that a step in
 * this file depends on that element. A step whose target is missing is dropped
 * rather than shown against the wrong thing -- which is what makes this safe
 * across roles, because a bursar's sidebar genuinely does not contain the entries a
 * proprietor's does.
 *
 * ROLE AWARENESS
 *
 * Each step declares the roles it is for. The tour a bursar gets talks about
 * recording money and chasing balances; a proprietor's talks about campuses and
 * reports. One list with a `roles` field on each step rather than four lists,
 * because most of the stops are the same stop and duplicating them is how they
 * drift apart.
 *
 * WHEN IT RUNS
 *
 * Automatically, once, for an account that has not seen it -- tracked in
 * localStorage under a key that includes the account id, so two people sharing an
 * office computer each get their own first run. Deliberately not a column on the
 * user: this is a UI preference of the same kind as the collapsed sidebar and the
 * theme, both of which already live there, and a migration to remember that
 * somebody clicked "Done" would be a heavier promise than the feature needs.
 *
 * The consequence, and it is the right trade: clearing site data or signing in on
 * a second machine offers the tour again. That is a tour, not a loss.
 *
 * And on demand, always, from the "Take a tour" button in the sidebar footer --
 * so it is never a thing you got once and cannot get back.
 *
 * Progressive: with this file blocked the button is inert and nothing else on the
 * page changes. Under `prefers-reduced-motion` Driver.js is told not to animate.
 */
(function () {
  'use strict';

  var STORAGE_PREFIX = 'schoolcord-tour-seen:';

  function config() {
    try {
      var el = document.getElementById('tour-config');
      return el ? JSON.parse(el.textContent) : null;
    } catch (e) {
      return null;
    }
  }

  /* ---------------------------------------------------------------------- *
   * The stops
   *
   * `roles` is the permission role, as apps/core/roles.py spells it. `element`
   * is a `data-tour` name, or omitted for a step that floats in the middle of
   * the screen -- the opening and closing ones, which are about the app rather
   * than about a thing on it.
   * ---------------------------------------------------------------------- */
  var ALL = ['platform_owner', 'school_owner', 'principal', 'bursar'];
  var SCHOOL = ['school_owner', 'principal', 'bursar'];

  /* Every stop says what to TAP, not only what a thing is (the owner's review,
   * 19 Dec: a tour that only names things doesn't help a first-time user). Text
   * may be a function of `ctx`: `next` is the label of the school's next setup
   * step and `nextHref` where it goes, both read from the setup card on the
   * page, so the last stop can take the person straight there. */
  var STEPS = [
    {
      roles: ALL,
      title: 'Welcome to SchoolCord',
      text: function (ctx) {
        return ctx.next
          ? 'Let\u2019s get your school running. {stops} quick stops showing where to click, then we start on your next step.'
          : '{stops} quick stops showing where to click for the things you\u2019ll do most.';
      }
    },
    {
      roles: SCHOOL,
      element: 'setup-continue',
      side: 'bottom',
      title: 'Start here',
      text: function (ctx) {
        return 'Your next step is ' + ctx.next + '. Click Continue setup to do it. ' +
          'This card stays until every step is done.';
      }
    },
    {
      roles: ['school_owner'],
      element: 'go-live',
      side: 'bottom',
      title: 'Go live when you\u2019re ready',
      text: 'Once your students and fees are in, click Go live to see your price and pay. ' +
        'Parents can pay you after that.'
    },
    {
      roles: SCHOOL,
      element: 'record-payment',
      side: 'bottom',
      title: 'When a parent pays',
      text: 'Click Record a payment, pick the child and type the amount. Their balance updates at once.'
    },
    {
      roles: SCHOOL,
      element: 'nav-students',
      side: 'right',
      title: 'Find or add a child',
      text: 'Click Students to search by name, add a child, or import a whole class list.'
    },
    {
      roles: ['school_owner', 'principal'],
      element: 'nav-fees',
      side: 'right',
      title: 'Set what each class pays',
      text: 'Click here to set each class\u2019s fees for the term. Balances and receipts all come from these.'
    },
    {
      roles: ['bursar'],
      element: 'nav-payments',
      side: 'right',
      title: 'Check what parents sent',
      text: 'Click Payments to see what came in and check transfers parents have reported.'
    },
    {
      roles: ALL,
      element: 'nav-reports',
      side: 'right',
      title: 'See where you stand',
      text: 'Click Reports for what\u2019s collected, who owes, and PDFs to print.'
    },
    {
      roles: ALL,
      title: 'You\u2019re ready',
      done: true,
      text: function (ctx) {
        return ctx.next
          ? 'Let\u2019s do your next step now: ' + ctx.next + '.'
          : 'Your home shows what needs doing next. Take this tour again any time from the sidebar.';
      }
    }
  ];

  /* A phone points at the bottom bar's tabs and the home's buttons instead of
   * the sidebar, which isn't there. */
  var PHONE_STEPS = [
    STEPS[0],
    {
      roles: SCHOOL,
      element: 'setup-continue',
      side: 'top',
      title: 'Start here',
      text: function (ctx) {
        return 'Your next step is ' + ctx.next + '. Tap Continue setup to do it.';
      }
    },
    {
      roles: ['school_owner'],
      element: 'go-live',
      side: 'bottom',
      title: 'Go live when you\u2019re ready',
      text: 'Once your students and fees are in, tap Go live to see your price and pay.'
    },
    {
      roles: SCHOOL,
      element: 'record-phone',
      side: 'top',
      title: 'When a parent pays',
      text: 'Tap Record a payment, pick the child and type the amount. Their balance updates at once.'
    },
    {
      roles: ['school_owner'],
      element: 'waiting',
      side: 'top',
      title: 'Payments to check',
      text: 'Transfers that still need checking show here. Tap the amount to check them.'
    },
    {
      roles: SCHOOL,
      element: 'tab-students',
      side: 'top',
      title: 'Find or add a child',
      text: 'Tap Students to search by name, add a child, or import a class list.'
    },
    {
      roles: SCHOOL,
      element: 'tab-payments',
      side: 'top',
      title: 'Who still owes',
      text: 'Tap Payments to record one, see what came in, and check every class\u2019s fees.'
    },
    {
      roles: ALL,
      element: 'tab-home',
      side: 'top',
      title: 'Settings and help',
      text: 'More on Home: your school account, staff, fee structures, help, and this tour again.'
    },
    {
      roles: ALL,
      title: 'You\u2019re ready',
      done: true,
      text: function (ctx) {
        return ctx.next
          ? 'Let\u2019s do your next step now: ' + ctx.next + '.'
          : 'Your home shows what needs doing next.';
      }
    }
  ];

  /** What the page says about this person's setup: the next step and its link. */
  function context() {
    var card = document.querySelector('[data-tour="setup-progress"]');
    var link = document.querySelector('[data-tour="setup-continue"]');
    var next = card && card.getAttribute('data-tour-next');
    return {
      next: next || '',
      nextHref: next && link ? link.getAttribute('href') : ''
    };
  }

  function isPhone() {
    return window.matchMedia('(max-width: 1023.98px)').matches;
  }

  /** Resolve a step's text, which may be a function of the page's context. */
  function textFor(step, ctx) {
    if (typeof step.text === 'function') return step.text(ctx);
    return step.text;
  }

  /** The steps this role gets, minus any whose target is not on the page. */
  function stepsFor(role, go) {
    var out = [];
    var ctx = context();
    (isPhone() ? PHONE_STEPS : STEPS).forEach(function (step) {
      if (step.roles.indexOf(role) === -1) return;
      // A stop about the next setup step needs one.
      if (step.element === 'setup-continue' && !ctx.next) return;
      var selector = null;
      if (step.element) {
        selector = '[data-tour="' + step.element + '"]';
        // Only the first copy. `_nav.html` renders twice -- the desktop rail and
        // the mobile drawer -- and highlighting the hidden one would cut a hole
        // in the overlay around nothing.
        var target = document.querySelector(selector);
        if (!target || !isVisible(target)) return;
      }
      var popover = {
        title: step.title,
        description: textFor(step, ctx),
        side: step.side || 'bottom',
        align: 'start'
      };
      // The last stop takes them to their next setup step, rather than leaving
      // them to find it.
      if (step.done && ctx.nextHref) {
        popover.doneBtnText = 'Start: ' + ctx.next;
        popover.onNextClick = function () { go(ctx.nextHref); };
      }
      out.push({ element: selector || undefined, popover: popover });
    });
    // The count is the steps this person actually gets, never a number typed in.
    out.forEach(function (step) {
      step.popover.description = step.popover.description.replace('{stops}', String(out.length));
    });
    return out;
  }

  function isVisible(el) {
    // `offsetParent` is null for anything `display: none`, which is exactly the
    // mobile drawer on a desktop and the desktop rail on a phone.
    return !!(el.offsetParent || el.getClientRects().length);
  }

  /* ---------------------------------------------------------------------- *
   * Running it
   * ---------------------------------------------------------------------- */
  function start(role) {
    var factory = window.driver && window.driver.js && window.driver.js.driver;
    if (!factory) return false;

    var tour = null;
    var steps = stepsFor(role, function (href) {
      if (tour) tour.destroy();
      window.location.href = href;
    });
    if (!steps.length) return false;

    var still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    tour = factory({
      steps: steps,
      animate: !still,
      overlayColor: '#12203A',
      overlayOpacity: 0.62,
      smoothScroll: !still,
      allowClose: true,
      showProgress: true,
      progressText: '{{current}} of {{total}}',
      nextBtnText: 'Next',
      prevBtnText: 'Back',
      doneBtnText: 'Done',
      popoverClass: 'tour-popover'
    });
    tour.drive();
    return true;
  }

  function seenKey(userId) {
    return STORAGE_PREFIX + (userId || 'anon');
  }

  function hasSeen(userId) {
    try {
      return window.localStorage.getItem(seenKey(userId)) === 'yes';
    } catch (e) {
      // Storage blocked: treat it as seen rather than reopening the tour on
      // every single page load, which would be far worse than never offering it.
      return true;
    }
  }

  function remember(userId) {
    try {
      window.localStorage.setItem(seenKey(userId), 'yes');
    } catch (e) { /* private mode: the tour simply offers itself again */ }
  }

  function init() {
    var settings = config();
    if (!settings || !settings.role) return;

    // The button is always there, whether or not the tour has been seen.
    var triggers = document.querySelectorAll('[data-tour-start]');
    for (var i = 0; i < triggers.length; i++) {
      triggers[i].addEventListener('click', function (event) {
        event.preventDefault();
        remember(settings.userId);
        if (!start(settings.role)) {
          if (window.toast) {
            window.toast('The tour could not load. Try refreshing the page.', 'info');
          }
        }
      });
    }

    // A sign-up step marks itself `data-tour-hold`: a tour of the sidebar over a
    // form the owner is still filling in is in the way. Not remembered as seen,
    // so it starts on the next page instead.
    var held = !!document.querySelector('[data-tour-hold]');
    // It starts by itself only on a home screen, where the things it points at
    // are; Take a tour still runs it anywhere.
    var home = !!document.querySelector('[data-tour-home]');
    if (settings.autoStart && home && !held && !hasSeen(settings.userId)) {
      remember(settings.userId);
      // A beat after paint. The dashboard's own reveal animations are still
      // arriving, and cutting a hole around an element mid-slide measures it
      // where it was rather than where it lands.
      window.setTimeout(function () { start(settings.role); }, 700);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
