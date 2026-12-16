/* Naira amounts, typed with commas as you go: "50000" shows as "50,000".
 *
 * Every <input data-money> on a page is formatted as it is typed, keeping the
 * caret where the person is typing. The naira sign is the field's own label or
 * its .money-field wrapper, never part of the value. The server takes "50,000" or
 * "50000" (apps.core.forms.MoneyField), so a page without this script still works.
 *
 * Also gives the page's own scripts one way to read and write an amount:
 *   SchoolCordMoney.parse("₦50,000.50") -> 50000.5
 *   SchoolCordMoney.format(50000.5)     -> "50,000.50"
 *   SchoolCordMoney.naira(50000)        -> "₦50,000"
 */
(function () {
  'use strict';

  function parse(text) {
    var cleaned = String(text == null ? '' : text).replace(/[^\d.]/g, '');
    var first = cleaned.indexOf('.');
    if (first !== -1) {
      cleaned = cleaned.slice(0, first + 1) + cleaned.slice(first + 1).replace(/\./g, '');
    }
    var value = parseFloat(cleaned);
    return isNaN(value) ? 0 : value;
  }

  function group(digits) {
    return digits.replace(/^0+(?=\d)/, '').replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }

  // What the box shows for what was typed: commas in the naira, at most two kobo digits.
  function tidy(text) {
    var cleaned = String(text).replace(/[^\d.]/g, '');
    if (!cleaned) return '';
    var dot = cleaned.indexOf('.');
    if (dot === -1) return group(cleaned);
    var whole = cleaned.slice(0, dot) || '0';
    var kobo = cleaned.slice(dot + 1).replace(/\./g, '').slice(0, 2);
    return group(whole) + '.' + kobo;
  }

  function format(value) {
    var amount = Number(value) || 0;
    var whole = Math.round(amount * 100) % 100 === 0;
    return amount.toLocaleString('en-NG', {
      minimumFractionDigits: whole ? 0 : 2,
      maximumFractionDigits: 2
    });
  }

  function naira(value) {
    return '₦' + format(value);
  }

  function onInput(event) {
    var input = event.target;
    if (!input.matches || !input.matches('input[data-money]')) return;
    var before = input.value;
    var caret = input.selectionStart == null ? before.length : input.selectionStart;
    // Count the digits and the dot left of the caret, so it lands after the same one.
    var significant = before.slice(0, caret).replace(/[^\d.]/g, '').length;
    var after = tidy(before);
    if (after === before) return;
    input.value = after;
    var position = 0;
    var seen = 0;
    while (position < after.length && seen < significant) {
      if (/[\d.]/.test(after[position])) seen += 1;
      position += 1;
    }
    try { input.setSelectionRange(position, position); } catch (e) { /* not focusable */ }
  }

  function tidyAll(root) {
    (root || document).querySelectorAll('input[data-money]').forEach(function (input) {
      if (input.value) input.value = tidy(input.value);
    });
  }

  document.addEventListener('input', onInput, true);
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { tidyAll(); });
  } else {
    tidyAll();
  }

  window.SchoolCordMoney = { parse: parse, format: format, naira: naira, tidy: tidy, tidyAll: tidyAll };
})();
