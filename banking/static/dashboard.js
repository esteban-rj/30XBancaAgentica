const byId = id => document.getElementById(id);
const welcome = byId("welcome");
const workspace = byId("workspace");
const form = byId("owner-login");
const refresh = byId("refresh");
const currency = byId("currency");
const reportMonth = byId("report-month");
const marketRefresh = byId("market-refresh");
const filterButtons = [...document.querySelectorAll("[data-direction]")];
const navigation = [...document.querySelectorAll(".navigation a")];
const panels = [...document.querySelectorAll("[data-view]")];
const titles = new Map([
  ["overview", "Account overview"], ["transactions", "Transactions"], ["obligations", "Obligations"],
  ["anomalies", "Spending anomalies"], ["skills", "Saved skills"],
]);
const reportViews = new Set(["overview", "transactions", "anomalies"]);
const languagePickers = [...document.querySelectorAll("[data-language-picker]")];
const staticText = [...document.querySelectorAll("[data-i18n]")].map(node => [node, node.textContent]);
const staticAttributes = ["aria-label", "title"].flatMap(attribute =>
  [...document.querySelectorAll(`[${attribute}]`)].map(node => [node, attribute, node.getAttribute(attribute)]));
let shortDate;
let monthName;
const pageSize = 7;
let account;
let csrf = "";
let direction = "all";
let page = 1;
let reportCurrency = "";
let transactionCurrency = "";
let marketResult;
let marketRequest;

function renderLanguage() {
  const language = BelocitoLanguage.get();
  document.documentElement.lang = language;
  if (form.elements.owner_key.validity.customError) {
    form.elements.owner_key.setCustomValidity(translated("Enter your owner access key to continue."));
  }
  for (const picker of languagePickers) picker.value = language;
  for (const [node, source] of staticText) node.textContent = translated(source);
  for (const [node, attribute, source] of staticAttributes) node.setAttribute(attribute, translated(source));
  const locale = language === "es" ? "es-CO" : "en-US";
  shortDate = new Intl.DateTimeFormat(locale, {month: "short", day: "numeric", timeZone: "UTC"});
  monthName = new Intl.DateTimeFormat(locale, {month: "long", year: "numeric", timeZone: "UTC"});
  for (const node of document.querySelectorAll("[data-message]")) node.textContent = translated(node.dataset.message);
  renderMarket();
  if (account) renderAccount(reportMonth.value);
  else showView();
}

function message(id, source) {
  const node = byId(id);
  node.dataset.message = source;
  node.textContent = translated(source);
}

function errorMessage(error) {
  return Object.hasOwn(dashboardSpanish, error.message) ? error.message : "The account desk could not load your request.";
}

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
  const spanish = BelocitoLanguage.get() === "es";
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, spanish ? "." : ",");
  return fraction ? grouped + (spanish ? "," : ".") + fraction : grouped;
}

function amount(value, unit) {
  return `${formattedAmount(value)} ${unit}`;
}

function category(key) {
  return account.category_labels?.[key]?.[BelocitoLanguage.get()] ?? translated("Other");
}

function emptyState(id, empty, reason) {
  text(id, empty ? reason : "");
  byId(id).hidden = !empty;
}

function historyStatus() {
  if (!account.paired) return translated("Pair your chat on this Mac to view saved account activity.");
  if (!account.connected) return translated("Connect your belo account from your paired chat.");
  if (!account.as_of) return translated("Transaction history will appear after your first account sync.");
  if (!account.has_coverage) return translated("The selected month is outside the synchronized history.");
  return "";
}

function clearAccount() {
  account = undefined;
  clearMarket();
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

function showLogin(prompt) {
  clearAccount();
  csrf = "";
  workspace.hidden = true;
  welcome.hidden = false;
  form.hidden = false;
  reportMonth.replaceChildren();
  byId("month-control").hidden = true;
  direction = "all";
  page = 1;
  reportCurrency = "";
  transactionCurrency = "";
  for (const button of filterButtons) button.setAttribute("aria-pressed", String(button.dataset.direction === direction));
  message("welcome-message", prompt);
  showView();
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


function marketTrend(history, direction) {
  const chart = element("canvas", "", "market-trend");
  chart.width = 360;
  chart.height = 100;
  chart.setAttribute("aria-hidden", "true");
  const graph = chart.getContext("2d");
  if (!graph) return chart;
  const values = history.map(([, value]) => value);
  const dates = history.map(([date]) => Date.parse(date));
  const low = Math.min(...values);
  const spread = Math.max(...values) - low;
  const start = dates[0];
  const duration = dates.at(-1) - start;
  graph.strokeStyle = {up: "#087146", down: "#a8374d", flat: "#665b7b"}[direction];
  graph.lineWidth = 3;
  graph.lineJoin = "round";
  graph.beginPath();
  for (const [index, value] of values.entries()) {
    const x = 5 + 350 * (dates[index] - start) / duration;
    const y = spread ? 94 - 88 * (value - low) / spread : 50;
    if (index === 0) graph.moveTo(x, y);
    else graph.lineTo(x, y);
  }
  graph.stroke();
  return chart;
}

function marketCard(asset) {
  const item = element("li", "", "market-asset");
  item.append(element("h3", asset.currency));
  if (asset.status !== "available") {
    item.append(element("p", translated("Insufficient data for this month."), "subtle"));
    return item;
  }
  const change = Number(asset.change_pct);
  const direction = change > 0 ? "up" : change < 0 ? "down" : "flat";
  const locale = document.documentElement.lang === "es" ? "es-CO" : "en-US";
  const percent = new Intl.NumberFormat(locale, {style: "percent", signDisplay: "exceptZero", maximumFractionDigits: 4});
  const usd = new Intl.NumberFormat(locale, {maximumSignificantDigits: 8});
  const trend = {up: "Appreciated", down: "Depreciated", flat: "Unchanged"}[direction];
  item.append(element("p", percent.format(change / 100), "market-percent " + direction),
    element("p", translated(trend), "subtle"), marketTrend(asset.history, direction));
  const details = element("dl", "", "market-values");
  for (const [date, value] of [[asset.first_date, asset.usd_first], [asset.last_date, asset.usd_last]]) {
    const row = element("div");
    row.append(element("dt", dateLabel(date)), element("dd", "USD " + usd.format(Number(value))));
    details.append(row);
  }
  item.append(details);
  return item;
}

function marketMessage(status = "") {
  message("market-message", status);
  byId("market-message").hidden = !status;
}

function renderMarket() {
  const assets = byId("market-assets");
  if (!marketResult) {
    byId("market-period").textContent = translated("Market change over the past month.");
    assets.replaceChildren();
    assets.hidden = true;
    byId("market-source").hidden = true;
    return;
  }
  text("market-period", dateLabel(marketResult.start) + " – " + dateLabel(marketResult.end));
  assets.replaceChildren(...marketResult.assets.map(marketCard));
  assets.hidden = marketResult.assets.length === 0;
  byId("market-source").hidden = assets.hidden;
  marketMessage(assets.hidden ? "Belo reported no currencies with a positive available balance." :
    marketResult.source_status === "unavailable" ? "Reference rates are temporarily unavailable." : "");
}

function clearMarket() {
  marketRequest?.abort();
  marketRequest = undefined;
  marketResult = undefined;
  marketRefresh.disabled = false;
  marketMessage();
  renderMarket();
}

async function loadMarket() {
  clearMarket();
  const pending = new AbortController();
  marketRequest = pending;
  marketRefresh.disabled = true;
  marketMessage("Checking your currencies…");
  try {
    const result = await request("/api/belo/market-performance", {signal: pending.signal});
    if (marketRequest === pending) {
      marketResult = result;
      renderMarket();
    }
  } catch (error) {
    if (marketRequest === pending) marketMessage(errorMessage(error));
  } finally {
    if (marketRequest === pending) {
      marketRequest = undefined;
      marketRefresh.disabled = false;
    }
  }
}

function setCurrencyOptions(transactions) {
  const recent = account.transactions.map(row => row.currency);
  const reports = account.monthly.map(row => row.currency);
  const units = [...new Set([...recent, ...reports])];
  const selected = transactions ? transactionCurrency || (account.environment === "staging" ? "all" : reportCurrency)
    : reportCurrency;
  if (transactions && units.length) units.unshift("all");
  currency.replaceChildren(...units.map(unit => {
    const option = element("option", unit === "all" ? translated("All currencies") : unit);
    option.value = unit;
    return option;
  }));
  if (units.includes(selected)) currency.value = selected;
  else if (transactions) currency.value = recent[0] || reports[0] || "";
  if (transactions) transactionCurrency = currency.value;
  else reportCurrency = currency.value;
}

function setMonthOptions(selected) {
  reportMonth.replaceChildren(...account.report_months.map(period => {
    const option = element("option", monthName.format(dateValue(`${period}-01`)));
    option.value = period;
    return option;
  }));
  reportMonth.value = account.report_months.includes(selected) ? selected : account.report_date.slice(0, 7);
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
  chart.setAttribute("aria-label", translated("Daily spending in {unit}. Highest on {date}.", {unit, date: dateLabel(peakDate)}));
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
      " " + translated("vs previous month ({previous})", {previous: amount(summary.previous, unit)}));
  } else if (summary) {
    comparison.textContent = account.has_comparison ? translated("No spending was recorded in the previous month.")
      : translated("The previous month is outside the synchronized history.");
  }

  renderChart(daily, unit);
  const emptyMessage = historyStatus() || translated("No spending in this currency was recorded for this month.");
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
  const group = category(row.category);
  if (row.merchant) {
    const label = element("span", row.merchant, "tx-merchant");
    label.append(element("small", group));
    caption.append(icon, label);
  } else {
    caption.append(icon, group);
  }
  label.append(caption);
  const sign = income ? "+" : expense ? "−" : "";
  item.append(label, element("td", dateLabel(row.date)),
    element("td", `${sign}${amount(row.amount, row.currency)}`, income ? "credit" : ""));
  return item;
}

function renderTransactions() {
  const rows = account.transactions.filter(row => (transactionCurrency === "all" || row.currency === transactionCurrency)
    && (direction === "all" || row.direction === direction));
  const pages = Math.max(1, Math.ceil(rows.length / pageSize));
  page = Math.min(page, pages);
  byId("transaction-rows").replaceChildren(...rows.slice((page - 1) * pageSize, page * pageSize).map(transactionRow));
  byId("transaction-table").hidden = rows.length === 0;
  byId("transaction-pages").hidden = pages < 2;
  byId("transaction-prev").disabled = page <= 1;
  byId("transaction-next").disabled = page >= pages;
  text("transaction-page", translated("Page {page} of {pages}", {page, pages}));
  const countLabel = rows.length === 1 ? "{count} recent movement" : "{count} recent movements";
  text("transaction-count", rows.length ? translated(countLabel, {count: rows.length}) : "");
  emptyState("transaction-empty", rows.length === 0, historyStatus() || translated("No recent transactions match this filter."));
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
  if (row.due_date) schedule.push(translated("Due {date}", {date: dateLabel(row.due_date)}));
  if (row.recurrence) schedule.push(translated(row.recurrence[0].toUpperCase() + row.recurrence.slice(1)));
  return itemRow(row.label, schedule.join(" · "), amount(row.amount, row.currency));
}

function skillRow(row) {
  if (row.kind === "income_above_amount") {
    return itemRow(translated("Income alert"), translated("Triggers when a deposit exceeds your threshold"), amount(row.amount, row.currency));
  }
  if (row.kind === "unusual_spending") {
    return itemRow(translated("Unusual spending alert"), translated("Triggers when a new expense falls outside your usual pattern"),
      row.currency || translated("All currencies"));
  }
  const condition = row.currency ? translated("Spending in {unit} rises above your threshold", {unit: row.currency})
    : translated("Spending rises above your threshold");
  return itemRow(translated("Monthly spending alert"), condition, `+${formattedAmount(row.percent)}%`);
}

function renderMemory() {
  byId("obligation-list").replaceChildren(...account.obligations.map(obligationRow));
  byId("skill-list").replaceChildren(...account.skills.map(skillRow));
  emptyState("obligation-empty", account.obligations.length === 0,
    account.paired ? translated("Ask Ana de Belo in your paired chat to remember an obligation.") : translated("Pair your chat to see your saved obligations."));
  emptyState("skill-empty", account.skills.length === 0,
    account.paired ? translated("Ask Ana de Belo to save a monthly spending alert.") : translated("Pair your chat to see your saved skills."));
}

function renderAnomalies() {
  const deviation = row => Number(row.amount) - Number(row.mean);
  const anomalies = account.anomalies.filter(row => row.currency === currency.value)
    .sort((a, b) => deviation(b) - deviation(a));
  const anomalyRow = row => itemRow(category(row.category),
    dateLabel(row.date) + " · " + translated("Prior average {average}", {average: amount(row.mean, row.currency)}),
    amount(row.amount, row.currency));
  byId("anomaly-list").replaceChildren(...anomalies.map(anomalyRow));
  byId("anomaly-preview").replaceChildren(...anomalies.slice(0, 2).map(anomalyRow));
  const reason = historyStatus() || translated("No spending anomalies were flagged this month.");
  emptyState("anomaly-empty", anomalies.length === 0, reason);
  emptyState("anomaly-preview-empty", anomalies.length === 0, reason);
}

function renderData() {
  text("overview-transactions", account.transactions.filter(row => row.currency === reportCurrency).length);
  text("overview-obligations", account.obligations.length);
  text("overview-skills", account.skills.length);
  renderSpending();
  renderTransactions();
  renderMemory();
  renderAnomalies();
}

function renderAccount(selectedMonth) {
  byId("environment").hidden = account.environment !== "staging";
  const status = account.as_of ? translated("Belo activity · History synced {date}", {date: dateLabel(account.as_of)})
    : historyStatus();
  text("connection-status", status);
  setMonthOptions(selectedMonth);
  showView();
}

async function loadAccount() {
  clearMarket();
  refresh.disabled = true;
  reportMonth.disabled = true;
  byId("notice").hidden = true;
  try {
    const path = reportMonth.value ? `/api/dashboard?month=${encodeURIComponent(reportMonth.value)}` : "/api/dashboard";
    account = await request(path);
    renderAccount();
  } catch (error) {
    clearAccount();
    message("notice", errorMessage(error));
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

form.elements.owner_key.addEventListener("invalid", event => {
  if (event.target.validity.valueMissing) event.target.setCustomValidity(translated("Enter your owner access key to continue."));
});
form.elements.owner_key.addEventListener("input", event => event.target.setCustomValidity(""));

form.addEventListener("submit", async event => {
  event.preventDefault();
  const submit = form.querySelector("button");
  submit.disabled = true;
  const key = form.elements.owner_key.value;
  form.reset();
  try {
    await openSession({method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({key})});
  } catch (error) {
    message("welcome-message", errorMessage(error));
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
    message("notice", errorMessage(error));
    byId("notice").hidden = false;
  }
});

refresh.addEventListener("click", loadAccount);
marketRefresh.addEventListener("click", loadMarket);
reportMonth.addEventListener("change", () => { page = 1; loadAccount(); });
currency.addEventListener("change", () => {
  page = 1;
  if (location.hash === "#transactions") transactionCurrency = currency.value;
  else reportCurrency = currency.value;
  if (account) renderData();
});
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
  const title = translated(titles.get(activeView));
  text("view-title", title);
  document.title = `Ana de Belo · ${workspace.hidden ? translated("Sign in") : title}`;
  const filtersAvailable = Boolean(account) && reportViews.has(activeView);
  if (filtersAvailable) setCurrencyOptions(activeView === "transactions");
  if (account) renderData();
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
for (const picker of languagePickers) {
  picker.addEventListener("change", () => {
    BelocitoLanguage.set(picker.value);
    renderLanguage();
  });
}
renderLanguage();
openSession().catch(error => { if (form.hidden) message("welcome-message", errorMessage(error)); });
