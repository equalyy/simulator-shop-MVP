const menu = document.getElementById("menu-button");
const navigation = document.getElementById("primary-nav");
if (menu && navigation) {
  menu.closest(".topbar-inner").classList.add("js-menu");
  menu.addEventListener("click", () => {
    menu.setAttribute("aria-expanded", String(navigation.classList.toggle("expanded")));
  });
}

const form = document.getElementById("week-form");
if (form) {
  const cash = BigInt(form.dataset.cash);
  const fixed = BigInt(form.dataset.fixed);
  const purchases = document.getElementById("budget-purchases");
  const marketing = document.getElementById("budget-marketing");
  const spending = document.getElementById("budget-total");
  const feedback = document.getElementById("budget-feedback");
  const wholeNumber = new Intl.NumberFormat("ru-RU");

  function toMoney(value) {
    return wholeNumber.format(value / 100n) + "," + String(value % 100n).padStart(2, "0") + "\u00a0₽";
  }

  function cents(input) {
    if (!/^[0-9]{1,10}([.,][0-9]{1,2})?$/.test(input)) return null;
    const [whole, fraction = ""] = input.split(/[.,]/);
    const value = BigInt(whole) * 100n + BigInt(fraction.padEnd(2, "0"));
    return value <= 100000000000n ? value : null;
  }

  function updateBudget() {
    let orderCost = 0n;
    let adCost = 0n;
    for (const row of form.querySelectorAll("tr[data-cost]")) {
      const quantity = row.querySelector("[name^=quantity_]").value.trim();
      const price = cents(row.querySelector("[name^=price_]").value.trim());
      const ad = cents(row.querySelector("[name^=marketing_]").value.trim());
      if (!/^[0-9]{1,7}$/.test(quantity) || Number(quantity) > 1000000 || !price || ad === null) {
        purchases.textContent = marketing.textContent = spending.textContent = "—";
        feedback.textContent = "Проверьте значения в форме.";
        feedback.classList.remove("field-error");
        return;
      }
      orderCost += BigInt(quantity) * BigInt(row.dataset.cost);
      adCost += ad;
    }
    const total = orderCost + adCost + fixed;
    purchases.textContent = toMoney(orderCost);
    marketing.textContent = toMoney(adCost);
    spending.textContent = toMoney(total);
    feedback.classList.toggle("field-error", total > cash);
    feedback.textContent = total > cash
      ? "Не хватает " + toMoney(total - cash) + "."
      : "Остаток до продаж · " + toMoney(cash - total);
  }

  form.addEventListener("input", updateBudget);
}

const resetConfirm = document.getElementById("reset-confirm");
if (resetConfirm) {
  const counter = document.getElementById("reset-counter");
  const deadline = performance.now() + Number(resetConfirm.dataset.delay);

  function tick() {
    const remaining = deadline - performance.now();
    if (remaining <= 0) {
      counter.hidden = true;
      resetConfirm.disabled = false;
      return;
    }
    const seconds = Math.ceil(remaining / 1000);
    counter.textContent = "· " + seconds + " с";
    setTimeout(tick, remaining - (seconds - 1) * 1000);
  }

  resetConfirm.disabled = true;
  tick();
}
