const byId = id => document.getElementById(id);
const money = (amount, currency = "COP") => currency + " " + new Intl.NumberFormat("en-US").format(amount);
const message = text => { byId("message").textContent = text; };
let csrf = "";
let selected = location.pathname.startsWith("/approve/") ? location.pathname.split("/").pop() : null;

async function api(path, data) {
  const options = {headers: {"Accept": "application/json"}};
  if (data !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.headers["X-CSRF-Token"] = csrf;
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) {
    if (result.owner_login) {
      byId("desk").hidden = true;
      byId("owner-login").hidden = false;
    }
    throw new Error(result.error || "Request failed.");
  }
  return result;
}

function element(tag, text, className) {
  const item = document.createElement(tag);
  item.textContent = text;
  if (className) item.className = className;
  return item;
}

async function pending(button, callback) {
  button.disabled = true;
  try { await callback(); } catch (error) { message(error.message); }
  finally { button.disabled = false; }
}

const operationNames = {bill: "Bill payment", freeze: "Card protection", savings: "Savings deposit", allocation: "Income allocation", exchange: "Currency exchange"};

function review(op) {
  const view = byId("review-body");
  view.replaceChildren(element("p", operationNames[op.kind] + " · " + op.payee), element("p", money(op.amount, op.currency), "amount"), element("p", op.status + " · " + op.reason));
  if (op.kind === "bill" && op.status === "pending") view.append(element("p", "Fee " + money(op.fee) + " · Budget after approval " + money(op.remaining_budget)));
  if (op.kind === "exchange") view.append(element("p", "Receive " + money(op.details.cop_credit) + " at " + money(op.details.rate) + " per USD."));
  if (op.kind === "freeze") view.append(element("p", "Expected " + money(op.details.expected) + " · observed " + money(op.details.observed)));
  if (op.receipt) view.append(element("p", "Receipt " + op.receipt.id + " · Wallet " + money(op.receipt.balance), "metadata"));
  if (op.status === "pending") {
    const approveLabel = {bill: "Approve payment", savings: "Approve deposit", exchange: "Approve exchange", freeze: "Approve card freeze"}[op.kind];
    for (const [decision, label] of [["approve", approveLabel], ["reject", "Reject"]]) {
      const button = element("button", label, decision === "reject" ? "secondary" : "");
      button.onclick = () => pending(button, async () => {
        const result = await api("/api/operations/" + op.id + "/decision", {decision});
        await refresh();
        message(result.reason);
      });
      view.append(button);
    }
  }
}

async function refresh() {
  const state = await api("/api/state");
  byId("balance").textContent = money(state.balance);
  byId("available").textContent = money(state.available_budget);
  byId("reserved").textContent = money(state.reserved);
  byId("rule").elements.limit.value = state.budget_limit;
  byId("holdings").textContent = "Spendable " + money(state.usd_spendable, "USD") + " · Tax reserve " + money(state.tax_reserve, "USD") + " · Card " + state.card_state + Object.entries(state.pots).map(([name, amount]) => " · " + name + " " + money(amount)).join("");
  const list = byId("operations");
  list.replaceChildren();
  if (!state.operations.length) list.append(element("p", "No operations yet."));
  for (const op of state.operations) {
    const row = element("button", "", "entry");
    row.append(element("span", op.payee + " · " + operationNames[op.kind]), element("span", money(op.amount, op.currency) + " · " + op.status));
    row.onclick = () => { selected = op.id; review(op); byId("review").focus(); };
    list.append(row);
  }
  const op = state.operations.find(item => item.id === selected);
  if (op) review(op);
  else if (selected) {
    try { review(await api("/api/operations/" + encodeURIComponent(selected))); }
    catch (error) { byId("review-body").textContent = error.message; }
  }
}

const scenarios = {
  savings: [["amount", "Income (COP)", 100000], ["percent", "Share to save (%)", 10], ["pot", "Savings pot", "Emergency fund"], ["funding_enabled", "Enable simulated pot funding", true]],
  income: [["invoice", "Invoice reference", "INV-001"], ["amount", "Settled income (USD)", 1000], ["invoice_amount", "Expected invoice amount (USD)", 1000], ["percent", "Tax reserve (%)", 20]],
  exchange: [["usd_amount", "Amount to exchange (USD)", 25]],
  charges: [["merchant", "Merchant", "Subscription"], ["expected", "Expected charge (COP)", 30000], ["observed", "Posted charge (COP)", 45000], ["freeze_enabled", "Enable simulated card freeze", true]],
};

function showFields() {
  const fields = byId("scenario-fields");
  fields.replaceChildren();
  for (const [name, title, value] of scenarios[byId("action").value]) {
    const label = element("label", title);
    const input = document.createElement("input");
    input.type = typeof value === "number" ? "number" : typeof value === "boolean" ? "checkbox" : "text";
    input.name = name;
    if (input.type === "checkbox") input.checked = value;
    else { input.value = value; input.required = true; }
    if (input.type === "number") { input.min = "0"; input.step = "1"; }
    label.append(input);
    fields.append(label);
  }
}

function submitForm(id, handler) {
  const form = byId(id);
  let request = null;
  form.addEventListener("input", () => { request = null; });
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (form.querySelector("button").disabled) return;
    request ??= crypto.randomUUID();
    const submitted = request;
    pending(form.querySelector("button"), async () => {
      const result = await handler(form.elements, submitted);
      if (result.id) selected = result.id;
      await refresh();
      if (request === submitted) request = null;
      message(result.reason || "Monthly rule saved.");
    });
  });
}

submitForm("bill", (f, request_id) => api("/api/proposals", {
  request_id, payee: f.payee.value, invoice_id: f.invoice_id.value.trim() || null, amount: Number(f.amount.value), currency: "COP"
}));
submitForm("rule", f => api("/api/budget", {limit: Number(f.limit.value)}));
submitForm("scenario", (f, request_id) => {
  const action = byId("action").value;
  const payload = {request_id};
  for (const [name] of scenarios[action]) {
    const input = f[name];
    payload[name] = input.type === "checkbox" ? input.checked : input.type === "number" ? Number(input.value) : input.value;
  }
  if (action === "income") payload.currency = "USD";
  return api("/api/" + action, payload);
});
byId("action").onchange = showFields;
showFields();

async function start() {
  const key = new URLSearchParams(location.hash.slice(1)).get("login");
  if (key) history.replaceState(null, "", location.pathname);
  const session = key ? await api("/api/login", {key}) : await api("/api/session");
  await openWallet(session);
}

async function openWallet(session) {
  csrf = session.csrf;
  byId("belo").hidden = !session.belo;
  byId("owner-login").hidden = true;
  await refresh();
  byId("desk").hidden = false;
  message("Account owner · Synthetic funds");
}

byId("owner-login").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.currentTarget;
  pending(form.querySelector("button"), async () => {
    const key = form.elements.owner_key.value;
    form.elements.owner_key.value = "";
    await openWallet(await api("/api/login", {key}));
  });
});

start().catch(error => message(error.message));
window.addEventListener("hashchange", () => {
  if (new URLSearchParams(location.hash.slice(1)).has("login")) start().catch(error => message(error.message));
});


byId("belo-connect").onclick = event => pending(event.currentTarget, async () => {
  const result = await api("/api/belo/connect", {});
  location.assign(result.authorization_url);
});
byId("belo-list").onclick = event => pending(event.currentTarget, async () => {
  const view = byId("belo-tools");
  view.replaceChildren();
  const result = await api("/api/belo/capabilities", {});
  for (const tool of result.tools) view.append(element("li", tool));
  message(result.tools.length + " available provider tools.");
});

byId("belo-balance").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.currentTarget;
  pending(form.querySelector("button"), async () => {
    await api("/api/belo/balance-check", {tool: form.elements.tool.value});
    form.reset();
    message("belo confirmed read access to your balances.");
  });
});
