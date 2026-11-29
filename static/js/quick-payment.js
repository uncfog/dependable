/* Quick payment (templates/payments/quick.html).
 *
 * The page already works without this file: search is a GET, a result is a link,
 * saving is a POST. This makes the same steps happen in place: results as you
 * type, choosing a child without a page load, the amount filled with what they
 * owe, the "balance after" line, and the credit box when the amount is more than
 * they owe. The server checks every one of these again when the form is saved.
 */
(function () {
  "use strict";

  function init(root) {
    var $ = function (sel) { return root.querySelector(sel); };
    var find = $("[data-qp-find]");
    var query = $("[data-qp-query]");
    var results = $("[data-qp-results]");
    var rows = $("[data-qp-result-rows]");
    var none = $("[data-qp-none]");
    var recent = $("[data-qp-recent]");
    var pay = $("[data-qp-pay]");
    var studentInput = $("[data-qp-student]");
    var amount = $("[data-qp-amount]");
    var after = $("[data-qp-after]");
    var credit = $("[data-qp-credit]");
    var creditBox = $("[data-qp-credit-box]");
    var save = $("[data-qp-save]");
    var toast = $("[data-qp-toast]");
    var foot = $("[data-qp-foot]");
    var fullForm = $("[data-qp-full-form]");
    var searchUrl = root.getAttribute("data-search-url");
    var minLength = parseInt(root.getAttribute("data-min-length"), 10) || 2;

    var go = $("[data-qp-go]");
    if (go) go.hidden = true;
    var chips = $("[data-qp-chips]");
    if (chips) chips.hidden = false;

    var selected = null;
    var timer = null;
    var asked = 0;

    function naira(n) {
      var whole = Math.round(n * 100) % 100 === 0;
      return "₦" + n.toLocaleString("en-NG", {
        minimumFractionDigits: whole ? 0 : 2, maximumFractionDigits: 2
      });
    }

    function parseAmount(text) {
      var clean = String(text || "").replace(/[₦,\s]/g, "");
      if (!/^\d+(\.\d{1,2})?$/.test(clean)) return NaN;
      return parseFloat(clean);
    }

    function grouped(n) {
      return n.toLocaleString("en-NG", { maximumFractionDigits: 2 });
    }

    function fromRow(el) {
      return {
        id: el.getAttribute("data-id"),
        name: el.getAttribute("data-name"),
        first: el.getAttribute("data-first"),
        initials: el.getAttribute("data-initials"),
        detail: el.getAttribute("data-detail"),
        owed: parseFloat(el.getAttribute("data-owed")) || 0,
        owedText: el.getAttribute("data-owed-text")
      };
    }

    function setText(sel, text) {
      root.querySelectorAll(sel).forEach(function (el) { el.textContent = text; });
    }

    /* ----- The figures under the amount --------------------------------- */

    function refresh() {
      if (!selected) return;
      var paid = parseAmount(amount.value);
      var ok = paid > 0;
      var left = selected.owed - (ok ? paid : 0);
      if (!amount.value.trim()) {
        after.textContent = selected.owed > 0 ? "Type what the parent paid." : "Nothing is owed right now.";
      } else if (!ok) {
        after.textContent = "Type the amount in naira, like 45,000.";
      } else if (left > 0.004) {
        after.textContent = "Balance after this payment: " + naira(left) + ".";
      } else if (left > -0.005) {
        after.textContent = "This clears the balance.";
      } else {
        after.textContent = "This is " + naira(-left) + " more than " + selected.first + " owes.";
      }
      var over = ok && left < -0.004;
      credit.hidden = !over;
      if (!over) creditBox.checked = false;
      save.disabled = !ok || (over && !creditBox.checked);
    }

    function setAmount(n) {
      amount.value = n > 0 ? grouped(n) : "";
      refresh();
      amount.focus();
    }

    /* ----- Choosing and un-choosing a child ----------------------------- */

    function choose(student) {
      selected = student;
      studentInput.value = student.id;
      setText("[data-qp-sel-initials]", student.initials);
      setText("[data-qp-sel-name]", student.name);
      setText("[data-qp-sel-detail]", student.detail);
      setText("[data-qp-sel-first]", student.first);
      setText("[data-qp-sel-owes]", student.owed > 0 ? "owes " + student.owedText : "paid up");
      if (fullForm) fullForm.href = fullForm.href.split("?")[0] + "?student=" + encodeURIComponent(student.id);
      root.querySelectorAll(".qp-error").forEach(function (el) { el.remove(); });
      creditBox.checked = false;
      find.hidden = true;
      pay.hidden = false;
      if (foot) foot.hidden = true;
      if (toast) toast.hidden = true;
      amount.value = student.owed > 0 ? grouped(student.owed) : "";
      refresh();
      amount.focus();
      amount.select();
    }

    function unchoose() {
      selected = null;
      studentInput.value = "";
      pay.hidden = true;
      find.hidden = false;
      if (foot) foot.hidden = false;
      query.value = "";
      showSearch("");
      query.focus();
    }

    /* ----- Searching ------------------------------------------------------ */

    function showSearch(text) {
      var searching = text.length >= minLength;
      results.hidden = !searching;
      recent.hidden = searching;
      if (!searching) { rows.innerHTML = ""; none.hidden = true; }
    }

    function render(list) {
      rows.textContent = "";
      list.forEach(function (s) {
        var a = document.createElement("a");
        a.className = "qp-row";
        a.href = "?student=" + encodeURIComponent(s.id);
        a.setAttribute("data-qp-pick", "");
        a.setAttribute("data-id", s.id);
        a.setAttribute("data-name", s.name);
        a.setAttribute("data-first", s.first_name);
        a.setAttribute("data-initials", s.initials);
        a.setAttribute("data-detail", s.detail);
        a.setAttribute("data-owed", s.owed);
        a.setAttribute("data-owed-text", s.owed_text);

        var avatar = document.createElement("span");
        avatar.className = "qp-avatar";
        avatar.setAttribute("aria-hidden", "true");
        avatar.textContent = s.initials;

        var text = document.createElement("span");
        text.className = "flex min-w-0 flex-1 flex-col";
        var name = document.createElement("span");
        name.className = "qp-row-name";
        name.textContent = s.name;
        var detail = document.createElement("span");
        detail.className = "qp-row-detail";
        detail.textContent = s.detail;
        text.appendChild(name);
        text.appendChild(detail);

        var owed = document.createElement("span");
        owed.className = "qp-owed" + (s.paid_up ? " qp-owed-clear" : "");
        owed.textContent = s.owed_text;

        a.appendChild(avatar);
        a.appendChild(text);
        a.appendChild(owed);
        rows.appendChild(a);
      });
      none.hidden = list.length > 0;
    }

    function search() {
      var text = query.value.trim();
      showSearch(text);
      if (text.length < minLength) return;
      var mine = ++asked;
      fetch(searchUrl + "?q=" + encodeURIComponent(text), {
        headers: { "Accept": "application/json" }, credentials: "same-origin"
      })
        .then(function (r) { return r.ok ? r.json() : Promise.reject(r); })
        .then(function (data) { if (mine === asked) render(data.results || []); })
        .catch(function () { /* the Search button's GET still works */ });
    }

    /* ----- Wiring --------------------------------------------------------- */

    query.addEventListener("input", function () {
      clearTimeout(timer);
      timer = setTimeout(search, 200);
    });
    find.addEventListener("submit", function (e) { e.preventDefault(); search(); });

    root.addEventListener("click", function (e) {
      var row = e.target.closest("[data-qp-pick]");
      if (row && root.contains(row)) {
        e.preventDefault();
        choose(fromRow(row));
      }
    });

    $("[data-qp-change]").addEventListener("click", function (e) {
      e.preventDefault();
      unchoose();
    });
    $("[data-qp-full]").addEventListener("click", function () {
      if (selected) setAmount(selected.owed);
    });
    $("[data-qp-half]").addEventListener("click", function () {
      if (selected) setAmount(Math.round(selected.owed / 2));
    });
    amount.addEventListener("input", refresh);
    amount.addEventListener("blur", function () {
      var n = parseAmount(amount.value);
      if (n > 0) amount.value = grouped(n);
    });
    creditBox.addEventListener("change", refresh);

    pay.addEventListener("submit", function (e) {
      if (save.disabled) { e.preventDefault(); return; }
      // One tap, one payment: the server's duplicate guard is the backstop.
      save.disabled = true;
      save.textContent = "Saving…";
    });

    // Arrived with a child already chosen (a refused form, or ?student=).
    if (studentInput.value) {
      selected = {
        id: studentInput.value,
        name: ($("[data-qp-sel-name]") || {}).textContent || "",
        first: ($("[data-qp-sel-first]") || {}).textContent || "",
        owed: parseFloat(root.getAttribute("data-selected-owed")) || 0
      };
      var keepCredit = creditBox.checked;
      refresh();
      if (keepCredit) { creditBox.checked = true; refresh(); }
    }

    window.addEventListener("pageshow", function (e) {
      // Back to a page the browser kept: let the button work again.
      if (e.persisted) { save.disabled = false; save.textContent = "Save and record next"; refresh(); }
    });
  }

  /* ===== The Family tab ================================================= */

  function initFamily(root) {
    var $ = function (sel) { return root.querySelector(sel); };
    var find = $("[data-qp-find]");
    var query = $("[data-qp-query]");
    var results = $("[data-qp-results]");
    var rows = $("[data-qp-result-rows]");
    var none = $("[data-qp-none]");
    var recent = $("[data-qp-recent]");
    var pay = $("[data-qp-pay]");
    var familyInput = $("[data-qp-family]");
    var total = $("[data-qp-amount]");
    var kidsBox = $("[data-qp-kids]");
    var status = $("[data-qp-split-status]");
    var credit = $("[data-qp-credit]");
    var creditBox = $("[data-qp-credit-box]");
    var save = $("[data-qp-save]");
    var toast = $("[data-qp-toast]");
    var elsewhere = $("[data-qp-elsewhere]");
    var fullForm = $("[data-qp-full-form]");
    var searchUrl = root.getAttribute("data-search-url");
    var minLength = parseInt(root.getAttribute("data-min-length"), 10) || 2;

    var go = $("[data-qp-go]");
    if (go) go.hidden = true;
    var chips = $("[data-qp-chips]");
    if (chips) chips.hidden = false;
    status.hidden = false;

    var family = null;
    var timer = null;
    var asked = 0;

    function naira(n) {
      var whole = Math.round(n * 100) % 100 === 0;
      return "₦" + n.toLocaleString("en-NG", {
        minimumFractionDigits: whole ? 0 : 2, maximumFractionDigits: 2
      });
    }
    function parseAmount(text) {
      var clean = String(text || "").replace(/[₦,\s]/g, "");
      if (clean === "") return 0;
      if (!/^\d+(\.\d{1,2})?$/.test(clean)) return NaN;
      return parseFloat(clean);
    }
    function grouped(n) { return n > 0 ? n.toLocaleString("en-NG", { maximumFractionDigits: 2 }) : ""; }
    function cents(n) { return Math.round(n * 100); }

    function kidEls() { return Array.prototype.slice.call(root.querySelectorAll("[data-qp-kid]")); }

    /* Earlier terms first, then this term; the list is already eldest class first. */
    function split(amount) {
      var left = cents(amount);
      var shares = {};
      family.children.forEach(function (c) { shares[c.id] = 0; });
      ["arrears", "outstanding"].forEach(function (key) {
        family.children.forEach(function (c) {
          var give = Math.min(cents(parseFloat(c[key]) || 0), left);
          shares[c.id] += give;
          left -= give;
        });
      });
      kidEls().forEach(function (el) {
        el.querySelector("[data-qp-kid-input]").value = grouped((shares[el.getAttribute("data-id")] || 0) / 100);
      });
      refresh();
    }

    function refresh() {
      var paid = parseAmount(total.value);
      var bad = isNaN(paid);
      var given = 0, over = false, badKid = false;
      kidEls().forEach(function (el) {
        var input = el.querySelector("[data-qp-kid-input]");
        var after = el.querySelector("[data-qp-kid-after]");
        var a = parseAmount(input.value);
        var owed = parseFloat(el.getAttribute("data-owed")) || 0;
        if (isNaN(a)) { badKid = true; after.textContent = "Type an amount like 45,000."; after.className = "qp-kid-after qp-warn"; return; }
        given += cents(a);
        var left = cents(owed) - cents(a);
        if (a === 0) { after.textContent = "Nothing this time"; after.className = "qp-kid-after"; }
        else if (left > 0) { after.textContent = "Still owes " + naira(left / 100); after.className = "qp-kid-after"; }
        else if (left === 0) { after.textContent = "Fully paid"; after.className = "qp-kid-after qp-good"; }
        else { over = true; after.textContent = naira(-left / 100) + " over: needs the credit box"; after.className = "qp-kid-after qp-warn"; }
      });
      var rest = cents(bad ? 0 : paid) - given;
      if (bad) status.textContent = "Type the total in naira, like 45,000.";
      else if (!paid) status.textContent = "Type the total the parent paid.";
      else if (rest === 0) status.textContent = "All " + naira(paid) + " shared.";
      else if (rest > 0) status.textContent = naira(rest / 100) + " not shared yet. It is kept as unallocated, to share later.";
      else status.textContent = naira(-rest / 100) + " more shared than received.";
      status.className = "qp-split-status" + (rest < 0 || bad ? " qp-split-bad" : rest > 0 ? " qp-split-left" : " qp-split-ok");

      credit.hidden = !over;
      if (!over) creditBox.checked = false;
      save.disabled = bad || badKid || !(paid > 0) || rest < 0 || (over && !creditBox.checked);
    }

    function buildKids() {
      kidsBox.textContent = "";
      family.children.forEach(function (c) {
        var row = document.createElement("div");
        row.className = "qp-kid";
        row.setAttribute("data-qp-kid", "");
        row.setAttribute("data-id", c.id);
        row.setAttribute("data-first", c.first_name);
        row.setAttribute("data-owed", c.owed);

        var text = document.createElement("span");
        text.className = "flex min-w-0 flex-1 flex-col";
        var name = document.createElement("span");
        name.className = "qp-row-name";
        name.textContent = c.name;
        var detail = document.createElement("span");
        detail.className = "qp-row-detail";
        detail.textContent = c.detail + " · owes " + c.owed_text;
        var after = document.createElement("span");
        after.className = "qp-kid-after";
        after.setAttribute("data-qp-kid-after", "");
        text.appendChild(name);
        text.appendChild(detail);
        text.appendChild(after);

        var label = document.createElement("label");
        label.className = "qp-kid-amount";
        var sr = document.createElement("span");
        sr.className = "sr-only";
        sr.textContent = "Amount for " + c.name;
        var sign = document.createElement("span");
        sign.setAttribute("aria-hidden", "true");
        sign.textContent = "₦";
        var input = document.createElement("input");
        input.type = "text";
        input.setAttribute("inputmode", "decimal");
        input.setAttribute("autocomplete", "off");
        input.name = "share_" + c.id;
        input.setAttribute("data-qp-kid-input", "");
        label.appendChild(sr);
        label.appendChild(sign);
        label.appendChild(input);

        row.appendChild(text);
        row.appendChild(label);
        kidsBox.appendChild(row);
      });
    }

    function choose(card) {
      family = card;
      familyInput.value = card.id;
      root.querySelectorAll("[data-qp-sel-initials]").forEach(function (el) { el.textContent = card.initials; });
      root.querySelectorAll("[data-qp-sel-name]").forEach(function (el) { el.textContent = card.name; });
      var n = card.children.length;
      $("[data-qp-sel-detail]").textContent = n + (n === 1 ? " child" : " children") + " here · " +
        (parseFloat(card.owed) > 0 ? "owe " + card.owed_text : "paid up");
      elsewhere.hidden = !card.elsewhere;
      if (fullForm) fullForm.href = fullForm.href.split("?")[0] + "?family=" + encodeURIComponent(card.id);
      root.querySelectorAll(".qp-error").forEach(function (el) { el.remove(); });
      creditBox.checked = false;
      buildKids();
      find.hidden = true;
      pay.hidden = false;
      if (toast) toast.hidden = true;
      var owed = parseFloat(card.owed) || 0;
      total.value = grouped(owed);
      split(owed);
      total.focus();
      total.select();
    }

    function unchoose() {
      family = null;
      familyInput.value = "";
      pay.hidden = true;
      find.hidden = false;
      query.value = "";
      showSearch("");
      query.focus();
    }

    function showSearch(text) {
      var searching = text.length >= minLength;
      results.hidden = !searching;
      recent.hidden = searching;
      if (!searching) { rows.textContent = ""; none.hidden = true; }
    }

    function render(list) {
      rows.textContent = "";
      list.forEach(function (f) {
        var a = document.createElement("a");
        a.className = "qp-row";
        a.href = "?family=" + encodeURIComponent(f.id);
        a.setAttribute("data-qp-pick", "");
        a.setAttribute("data-card", JSON.stringify(f));
        var avatar = document.createElement("span");
        avatar.className = "qp-avatar";
        avatar.setAttribute("aria-hidden", "true");
        avatar.textContent = f.initials;
        var text = document.createElement("span");
        text.className = "flex min-w-0 flex-1 flex-col";
        var name = document.createElement("span");
        name.className = "qp-row-name";
        name.textContent = f.name;
        var sub = document.createElement("span");
        sub.className = "qp-row-detail";
        sub.textContent = f.sub;
        text.appendChild(name);
        text.appendChild(sub);
        var owed = document.createElement("span");
        owed.className = "qp-owed" + (f.paid_up ? " qp-owed-clear" : "");
        owed.textContent = f.owed_text;
        a.appendChild(avatar);
        a.appendChild(text);
        a.appendChild(owed);
        rows.appendChild(a);
      });
      none.hidden = list.length > 0;
    }

    function search() {
      var text = query.value.trim();
      showSearch(text);
      if (text.length < minLength) return;
      var mine = ++asked;
      fetch(searchUrl + "?q=" + encodeURIComponent(text), {
        headers: { "Accept": "application/json" }, credentials: "same-origin"
      })
        .then(function (r) { return r.ok ? r.json() : Promise.reject(r); })
        .then(function (data) { if (mine === asked) render(data.results || []); })
        .catch(function () { /* the Search button's GET still works */ });
    }

    query.addEventListener("input", function () {
      clearTimeout(timer);
      timer = setTimeout(search, 200);
    });
    find.addEventListener("submit", function (e) { e.preventDefault(); search(); });

    root.addEventListener("click", function (e) {
      var row = e.target.closest("[data-qp-pick]");
      if (!row || !root.contains(row)) return;
      var card;
      try { card = JSON.parse(row.getAttribute("data-card")); } catch (err) { return; }
      e.preventDefault();
      choose(card);
    });

    $("[data-qp-change]").addEventListener("click", function (e) { e.preventDefault(); unchoose(); });
    $("[data-qp-full]").addEventListener("click", function () {
      if (!family) return;
      var owed = parseFloat(family.owed) || 0;
      total.value = grouped(owed);
      split(owed);
    });
    $("[data-qp-resplit]").addEventListener("click", function () {
      if (!family) return;
      var paid = parseAmount(total.value);
      split(isNaN(paid) ? 0 : paid);
    });
    total.addEventListener("input", refresh);
    root.addEventListener("input", function (e) {
      if (e.target.hasAttribute("data-qp-kid-input")) refresh();
    });
    creditBox.addEventListener("change", refresh);
    root.addEventListener("blur", function (e) {
      var t = e.target;
      if (t === total || (t.hasAttribute && t.hasAttribute("data-qp-kid-input"))) {
        var n = parseAmount(t.value);
        if (n > 0) t.value = grouped(n);
      }
    }, true);

    pay.addEventListener("submit", function (e) {
      if (save.disabled) { e.preventDefault(); return; }
      save.disabled = true;
      save.textContent = "Saving…";
    });
    window.addEventListener("pageshow", function (e) {
      if (e.persisted) { save.disabled = false; save.textContent = "Save family payment"; refresh(); }
    });

    // Arrived with a family already chosen (a refused form, or ?family=): the
    // server filled in the boxes; only the figures need working out.
    if (familyInput.value) {
      try { family = JSON.parse(root.getAttribute("data-selected-card") || "null"); } catch (err) { family = null; }
      family = family || { id: familyInput.value, owed: "0", children: [] };
      refresh();
    }
  }

  function start() {
    document.querySelectorAll("[data-quick-payment]").forEach(init);
    document.querySelectorAll("[data-quick-family]").forEach(initFamily);
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
})();
