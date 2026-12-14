/* The parent app's few behaviours. No framework; every page works without it.
 *
 * - [data-pay-form]: "Pay in full" / "Pay part" shows one half at a time, and the
 *   "You pay" total follows the ticked children or the typed amount. The server
 *   works the figures out again; this is only the preview.
 * - [data-digits]: three one-digit boxes that move on as you type.
 * - [data-print]: prints the page (a receipt, or the pay codes).
 */
(function () {
  "use strict";

  function naira(value) {
    var n = Math.round(Number(value) || 0);
    return "₦" + n.toLocaleString("en-NG");
  }

  function initPayForm(form) {
    var modes = form.querySelectorAll("[data-pay-mode]");
    var sections = form.querySelectorAll("[data-pay-section]");
    var total = form.querySelector("[data-pay-total]");
    var count = form.querySelector("[data-pay-count]");
    var amount = form.querySelector("[data-pay-amount]");
    var over = form.querySelector("[data-pay-over]");
    var checks = form.querySelectorAll("input[name=child]");

    function mode() {
      for (var i = 0; i < modes.length; i++) if (modes[i].checked) return modes[i].value;
      return "full";
    }

    function update() {
      var current = mode();
      sections.forEach(function (section) {
        section.hidden = section.getAttribute("data-pay-section") !== current;
      });
      var sum = 0;
      if (current === "part") {
        sum = Number(String(amount.value).replace(/[^\d.]/g, "")) || 0;
        var balance = Number(amount.getAttribute("data-balance")) || 0;
        if (over) over.classList.toggle("hidden", !(sum > balance && balance >= 0));
        if (count) count.textContent = checks.length ? "Part payment for " + checks.length + " children" : "You pay";
      } else if (checks.length) {
        var ticked = 0;
        checks.forEach(function (box) {
          if (box.checked && !box.disabled) { sum += Number(box.getAttribute("data-owed")) || 0; ticked += 1; }
        });
        if (count) count.textContent = ticked === 1 ? "You pay for 1 child" : "You pay for " + ticked + " children";
      } else {
        sum = Number(total.getAttribute("data-full")) || 0;
        if (count) count.textContent = "You pay";
      }
      total.textContent = naira(sum);
    }

    form.addEventListener("change", update);
    if (amount) amount.addEventListener("input", update);
    update();
  }

  function initDigits(group) {
    var boxes = group.querySelectorAll("input");
    boxes.forEach(function (box, index) {
      box.addEventListener("input", function () {
        box.value = box.value.replace(/\D/g, "").slice(-1);
        if (box.value && boxes[index + 1]) boxes[index + 1].focus();
      });
      box.addEventListener("keydown", function (event) {
        if (event.key === "Backspace" && !box.value && boxes[index - 1]) boxes[index - 1].focus();
      });
      box.addEventListener("paste", function (event) {
        var text = (event.clipboardData || window.clipboardData).getData("text").replace(/\D/g, "");
        if (!text) return;
        event.preventDefault();
        boxes.forEach(function (b, i) { b.value = text[i] || ""; });
        boxes[Math.min(text.length, boxes.length) - 1].focus();
      });
    });
    if (boxes[0] && !boxes[0].value) boxes[0].focus();
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-pay-form]").forEach(initPayForm);
    document.querySelectorAll("[data-digits]").forEach(initDigits);
    document.querySelectorAll("[data-print]").forEach(function (button) {
      button.addEventListener("click", function () { window.print(); });
    });
  });
})();
