const byId = id => document.getElementById(id);
const welcome = byId("welcome");
const workspace = byId("workspace");
const form = byId("owner-login");
const refresh = byId("refresh");
const currency = byId("currency");
const reportMonth = byId("report-month");
const filterButtons = [...document.querySelectorAll("[data-direction]")];
const navigation = [...document.querySelectorAll(".navigation a")];
const panels = [...document.querySelectorAll("[data-view]")];
const titles = new Map([
  ["overview", "Account overview"], ["transactions", "Transactions"], ["obligations", "Obligations"],
  ["anomalies", "Spending anomalies"], ["skills", "Saved skills"],
]);
const reportViews = new Set(["overview", "transactions", "anomalies"]);
const shortDate = new Intl.DateTimeFormat("en", {month: "short", day: "numeric", timeZone: "UTC"});
const monthName = new Intl.DateTimeFormat("en", {month: "long", year: "numeric", timeZone: "UTC"});
const categoryNames = {
  housing: "Housing", utilities: "Utilities", food: "Food & groceries", transport: "Transport",
  leisure: "Leisure", shopping: "Shopping", salary: "Salary", freelance: "Freelance",
  deposit: "Deposit", transfer: "Transfer", withdrawal: "Withdrawal", pix_payout: "Pix payment",
  swap: "Currency exchange", payment: "Payment", vault: "Vault movement", card: "Card", other: "Other",
};
const pageSize = 7;
let account;
let csrf = "";
let direction = "all";
let page = 1;

function text(id, value) {
  byId(id).textContent = value;
}

function element(tag, value = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = value;
  if (className) node.className = className;
  return node;
}

function dateValue(value) {
  return new Date(`${value}T00:00:00Z`);
}

function dateLabel(value) {
  return shortDate.format(dateValue(value));
}

function formattedAmount(value) {
  const [whole, fraction] = String(value).split(".");
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return fraction ? `${grouped}.${fraction}` : grouped;
}

function amount(value, unit) {
  return `${formattedAmount(value)} ${unit}`;
}

function category(key) {
  return categoryNames[key] || categoryNames.other;
}

function emptyState(id, empty, reason) {
  text(id, empty ? reason : "");
  byId(id).hidden = !empty;
}

function historyStatus() {
  if (!account.paired) return "Pair your chat on this Mac to view saved account activity.";
  if (!account.connected) return "Connect your belo account from your paired chat.";
  if (!account.as_of) return "Transaction history will appear after your first account sync.";
  if (!account.has_coverage) return "The selected month is outside the synchronized history.";
  return "";
}

function clearAccount() {
  account = undefined;
  for (const id of ["daily-bars", "daily-axis", "category-list", "transaction-rows", "obligation-list",
    "anomaly-list", "skill-list", "currency", "monthly-current", "monthly-comparison", "monthly-currency",
    "connection-status", "transaction-count", "transaction-page", "anomaly-preview",
    "overview-transactions", "overview-obligations", "overview-skills"]) {
    byId(id).replaceChildren();
  }
  byId("daily-chart").removeAttribute("aria-label");
  for (const id of ["daily-chart", "daily-axis", "month-control", "currency-control", "transaction-pages", "transaction-table"]) {
    byId(id).hidden = true;
  }
}

function showLogin(message) {
  clearAccount();
  csrf = "";
  workspace.hidden = true;
  welcome.hidden = false;
  form.hidden = false;
  reportMonth.replaceChildren();
  byId("month-control").hidden = true;
  direction = "all";
  page = 1;
  for (const button of filterButtons) button.setAttribute("aria-pressed", String(button.dataset.direction === direction));
  text("welcome-message", message);
}

async function request(path, options) {
  const response = await fetch(path, {headers: {Accept: "application/json"}, ...options});
  const result = await response.json();
  if (!response.ok) {
    if (response.status === 401) showLogin("Enter your owner access key to continue.");
    throw new Error(result.error || "The account desk could not load your request.");
  }
  return result;
}

function setCurrencyOptions() {
  const recent = account.transactions.map(row => row.currency);
  const reports = account.monthly.map(row => row.currency);
  const units = [...new Set([...recent, ...reports])];
  const selected = currency.value;
  currency.replaceChildren(...units.map(unit => {
    const option = element("option", unit);
    option.value = unit;
    return option;
  }));
  if (units.includes(selected)) currency.value = selected;
}

function setMonthOptions() {
  reportMonth.replaceChildren(...account.report_months.map(period => {
    const option = element("option", monthName.format(dateValue(`${period}-01`)));
    option.value = period;
    return option;
  }));
  reportMonth.value = account.report_date.slice(0, 7);
}

function renderChart(rows, unit) {
  const chart = byId("daily-chart");
  const bars = byId("daily-bars");
  const axis = byId("daily-axis");
  const through = account.as_of && account.as_of < account.report_date ? account.as_of : account.report_date;
  const [year, month, day] = through.split("-");
  const monthDates = Array.from({length: Number(day)}, (_, index) => `${year}-${month}-${String(index + 1).padStart(2, "0")}`);
  const values = new Map(rows.map(row => [row.date, row.amount]));
  const highest = Math.max(0, ...rows.map(row => Number(row.amount)));
  chart.hidden = axis.hidden = highest === 0;
  bars.replaceChildren();
  axis.replaceChildren();
  if (!highest) return;
  const peakDate = rows.find(row => Number(row.amount) === highest).date;
  chart.setAttribute("aria-label", `Daily spending in ${unit}. Highest on ${dateLabel(peakDate)}.`);
  bars.style.gridTemplateColumns = `repeat(${monthDates.length}, minmax(0, 1fr))`;
  for (const day of monthDates) {
    const value = Number(values.get(day) || 0);
    const bar = element("div", "", "daily-bar");
    if (value) {
      bar.classList.add("has-spend");
      if (value === highest) bar.classList.add("highest");
      bar.style.height = `${Math.max(3, value / highest * 100)}%`;
      bar.title = `${dateLabel(day)} · ${amount(values.get(day), unit)}`;
    }
    bars.append(bar);
  }
  for (const day of monthDates.filter((_, index) => index === 0 || index % 7 === 0 || index === monthDates.length - 1)) {
    axis.append(element("span", dateLabel(day)));
  }
}

function renderSpending() {
  const unit = currency.value;
  const currentMonth = row => row.currency === unit;
  const summary = account.monthly.find(currentMonth);
  const daily = account.daily.filter(currentMonth);
  const categories = account.categories.filter(currentMonth).sort((a, b) => Number(b.amount) - Number(a.amount));
  text("period", monthName.format(dateValue(account.report_date)));
  text("monthly-current", summary ? formattedAmount(summary.current) : "—");
  text("monthly-currency", summary ? unit : "");
  const comparison = byId("monthly-comparison");
  comparison.replaceChildren();
  if (summary?.change_percent != null) {
    const change = summary.change_percent;
    const mark = Number(change) > 0 ? "+" : "";
    comparison.append(element("strong", `${mark}${formattedAmount(change)}%`),
      ` vs previous month (${amount(summary.previous, unit)})`);
  } else if (summary) {
    comparison.textContent = account.has_comparison ? "No spending was recorded in the previous month."
      : "The previous month is outside the synchronized history.";
  }

  renderChart(daily, unit);
  const emptyMessage = historyStatus() || "No spending in this currency was recorded for this month.";
  emptyState("spending-empty", daily.length === 0, emptyMessage);
  emptyState("category-empty", categories.length === 0, emptyMessage);

  const total = categories.reduce((sum, row) => sum + Number(row.amount), 0);
  byId("category-list").replaceChildren(...categories.map(row => {
    const item = element("li", "", "category-row");
    const detail = element("div", "", "category-detail");
    detail.append(element("span", category(row.category)), element("strong", amount(row.amount, unit)));
    const track = element("div", "", "category-track");
    track.setAttribute("aria-hidden", "true");
    const fill = element("div", "", "category-fill");
    fill.style.width = `${Number(row.amount) / total * 100}%`;
    track.append(fill);
    item.append(detail, track);
    return item;
  }));
}

function transactionRow(row) {
  const item = element("tr");
  const label = element("td");
  const caption = element("span", "", "tx-label");
  const income = row.direction === "income";
  const expense = row.direction === "expense";
  const mark = income ? "↙" : expense ? "↗" : "↔";
  const icon = element("span", mark, income ? "transaction-icon credit" : "transaction-icon");
  icon.setAttribute("aria-hidden", "true");
  caption.append(icon, category(row.category));
  label.append(caption);
  const sign = income ? "+" : expense ? "−" : "";
  item.append(label, element("td", dateLabel(row.date)),
    element("td", `${sign}${amount(row.amount, row.currency)}`, income ? "credit" : ""));
  return item;
}

function renderTransactions() {
  const rows = account.transactions.filter(row => row.currency === currency.value
    && (direction === "all" || row.direction === direction));
  const pages = Math.max(1, Math.ceil(rows.length / pageSize));
  page = Math.min(page, pages);
  byId("transaction-rows").replaceChildren(...rows.slice((page - 1) * pageSize, page * pageSize).map(transactionRow));
  byId("transaction-table").hidden = rows.length === 0;
  byId("transaction-pages").hidden = pages < 2;
  byId("transaction-prev").disabled = page <= 1;
  byId("transaction-next").disabled = page >= pages;
  text("transaction-page", `Page ${page} of ${pages}`);
  text("transaction-count", rows.length ? `${rows.length} recent ${rows.length === 1 ? "movement" : "movements"}` : "");
  emptyState("transaction-empty", rows.length === 0, historyStatus() || "No recent transactions match this filter.");
}

function itemRow(title, detail, value) {
  const row = element("li");
  const description = element("div");
  description.append(element("strong", title));
  if (detail) description.append(element("small", detail));
  row.append(description, element("span", value, "item-value"));
  return row;
}

function obligationRow(row) {
  const schedule = [];
  if (row.due_date) schedule.push(`Due ${dateLabel(row.due_date)}`);
  if (row.recurrence) schedule.push(row.recurrence[0].toUpperCase() + row.recurrence.slice(1));
  return itemRow(row.label, schedule.join(" · "), amount(row.amount, row.currency));
}

function skillRow(row) {
  if (row.kind === "income_above_amount") {
    return itemRow("Income alert", "Triggers when a deposit exceeds your threshold", amount(row.amount, row.currency));
  }
  if (row.kind === "unusual_spending") {
    return itemRow("Unusual spending alert", "Triggers when a new expense falls outside your usual pattern",
      row.currency || "All currencies");
  }
  const scope = row.currency ? `Spending in ${row.currency}` : "Spending";
  return itemRow("Monthly spending alert", `${scope} rises above your threshold`, `+${row.percent}%`);
}

function renderMemory() {
  byId("obligation-list").replaceChildren(...account.obligations.map(obligationRow));
  byId("skill-list").replaceChildren(...account.skills.map(skillRow));
  emptyState("obligation-empty", account.obligations.length === 0,
    account.paired ? "Ask BELOCITO in your paired chat to remember an obligation." : "Pair your chat to see your saved obligations.");
  emptyState("skill-empty", account.skills.length === 0,
    account.paired ? "Ask BELOCITO to save a monthly spending alert." : "Pair your chat to see your saved skills.");
}

function renderAnomalies() {
  const deviation = row => Number(row.amount) - Number(row.mean);
  const anomalies = account.anomalies.filter(row => row.currency === currency.value)
    .sort((a, b) => deviation(b) - deviation(a));
  const anomalyRow = row => itemRow(category(row.category),
    `${dateLabel(row.date)} · Prior average ${amount(row.mean, row.currency)}`, amount(row.amount, row.currency));
  byId("anomaly-list").replaceChildren(...anomalies.map(anomalyRow));
  byId("anomaly-preview").replaceChildren(...anomalies.slice(0, 2).map(anomalyRow));
  const reason = historyStatus() || "No spending anomalies were flagged this month.";
  emptyState("anomaly-empty", anomalies.length === 0, reason);
  emptyState("anomaly-preview-empty", anomalies.length === 0, reason);
}

function renderData() {
  text("overview-transactions", account.transactions.filter(row => row.currency === currency.value).length);
  text("overview-obligations", account.obligations.length);
  text("overview-skills", account.skills.length);
  renderSpending();
  renderTransactions();
  renderMemory();
  renderAnomalies();
}

function renderAccount() {
  byId("environment").hidden = account.environment !== "staging";
  const status = account.as_of ? `Belo activity · History synced ${dateLabel(account.as_of)}` : historyStatus();
  text("connection-status", status);
  setMonthOptions();
  setCurrencyOptions();
  showView();
  renderData();
}

async function loadAccount() {
  refresh.disabled = true;
  reportMonth.disabled = true;
  byId("notice").hidden = true;
  try {
    const path = reportMonth.value ? `/api/dashboard?month=${encodeURIComponent(reportMonth.value)}` : "/api/dashboard";
    account = await request(path);
    renderAccount();
  } catch (error) {
    clearAccount();
    text("notice", error.message);
    byId("notice").hidden = false;
  } finally {
    refresh.disabled = false;
    reportMonth.disabled = false;
  }
}

async function openSession(options) {
  const session = options ? await request("/api/login", options) : await request("/api/session");
  csrf = session.csrf;
  form.hidden = true;
  welcome.hidden = true;
  workspace.hidden = false;
  showView(Boolean(options));
  await loadAccount();
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  const submit = form.querySelector("button");
  submit.disabled = true;
  const key = form.elements.owner_key.value;
  form.reset();
  try {
    await openSession({method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({key})});
  } catch (error) {
    text("welcome-message", error.message);
  } finally {
    submit.disabled = false;
  }
});

byId("logout").addEventListener("click", async () => {
  try {
    await request("/api/logout", {method: "POST", headers: {"X-CSRF-Token": csrf}});
    showLogin("You are signed out.");
    byId("owner-key").focus();
  } catch (error) {
    text("notice", error.message);
    byId("notice").hidden = false;
  }
});

refresh.addEventListener("click", loadAccount);
reportMonth.addEventListener("change", () => { page = 1; loadAccount(); });
currency.addEventListener("change", () => { page = 1; if (account) renderData(); });
byId("transaction-prev").addEventListener("click", () => { page -= 1; if (account) renderTransactions(); });
byId("transaction-next").addEventListener("click", () => { page += 1; if (account) renderTransactions(); });
for (const button of filterButtons) {
  button.addEventListener("click", () => {
    direction = button.dataset.direction;
    page = 1;
    for (const choice of filterButtons) choice.setAttribute("aria-pressed", String(choice === button));
    if (account) renderTransactions();
  });
}

function showView(focus = false) {
  const route = location.hash.slice(1);
  const activeView = titles.has(route) ? route : "overview";
  if (route && route !== activeView) history.replaceState(history.state, "", "#overview");
  for (const panel of panels) panel.hidden = panel.dataset.view !== activeView;
  for (const link of navigation) {
    if (link.hash === `#${activeView}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  const title = titles.get(activeView);
  text("view-title", title);
  document.title = `BELOCITO · ${title}`;
  const filtersAvailable = Boolean(account) && reportViews.has(activeView);
  byId("month-control").hidden = !filtersAvailable || !reportMonth.options.length;
  byId("currency-control").hidden = !filtersAvailable || !currency.options.length;
  if (focus && !workspace.hidden) {
    byId("view-title").focus({preventScroll: true});
    window.scrollTo(0, 0);
  }
}

document.querySelector(".skip-link").addEventListener("click", event => {
  event.preventDefault();
  byId("view-title").focus();
});
window.addEventListener("hashchange", () => showView(true));
window.addEventListener("pageshow", event => { if (event.persisted) openSession().catch(() => {}); });
showView();
openSession().catch(error => { if (form.hidden) text("welcome-message", error.message); });
