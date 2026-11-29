const byId = id => document.getElementById(id);
const form = byId("owner-login");
const review = byId("review");
const title = byId("message");
const details = byId("review-body");
const controls = byId("decision-controls");
const language = byId("language");
const quoteId = location.pathname.split("/").pop();
const path = "/api/belo/approvals/" + encodeURIComponent(quoteId);
let csrf = "";
let staging = false;

const operations = {
  belo_preview_transfer: ["Transferencia", "Transfer"],
  belo_preview_swap: ["Cambio de moneda", "Currency exchange"],
  belo_preview_pix_payout: ["Pago Pix", "Pix payment"],
  belo_preview_create_vault: ["Crear alcancía", "Create savings vault"],
  belo_preview_fund_vault: ["Depositar en alcancía", "Fund savings vault"],
  belo_preview_withdraw_vault: ["Retirar de alcancía", "Withdraw from savings vault"],
  belo_preview_set_card_status: ["Cambiar estado de tarjeta", "Change card status"],
  belo_preview_payment: ["Pagar a comercio", "Pay merchant"],
  belo_preview_pay_collection_link: ["Pagar cobro simulado", "Pay simulated collection request"],
  belo_preview_create_end_user: ["Registrar usuario", "Register user"],
};
const states = {
  awaiting_approval: ["Abre belo para revisar y aprobar o rechazar la operación.", "Open belo to review and approve or reject the transaction."],
  pending: ["Belo está procesando tu operación.", "Belo is processing your transaction."],
  processing: ["Estamos enviando tu decisión a belo.", "Your decision is being sent to belo."],
  success: ["Belo confirmó la operación.", "Belo confirmed the transaction."],
  failed: ["Belo informa que la operación falló.", "Belo reported that the transaction failed."],
  unknown: ["Belo aún no confirma el resultado. Consulta el estado antes de intentar otra operación.", "Belo has not confirmed the outcome. Check the status before attempting another transaction."],
  expired: ["El plazo de esta operación venció. Solicita una nueva cotización en tu chat.", "This quote expired. Request a new quote in your chat."],
  rejected: ["La operación fue rechazada.", "The transaction was rejected."],
};
const simulatedStates = {
  success: ["El simulador completó la operación con fondos ficticios.", "The simulator completed the transaction with fictional funds."],
  processing: ["El simulador está procesando tu decisión.", "The simulator is processing your decision."],
  unknown: ["Consulta de nuevo el estado de la operación simulada.", "Check the simulated transaction status again."],
};
const fieldLabels = new Map([
  ["Monto a transferir", "Transfer amount"], ["Destino", "Destination"], ["Red o vía", "Network or method"],
  ["Importe solicitado", "Requested amount"], ["Monto a pagar", "Payment amount"], ["Destinatario", "Recipient"],
  ["Clave Pix", "Pix key"], ["Descuento del balance", "Balance debit"], ["Comisión informada", "Reported fee"],
  ["Tipo de cambio", "Exchange rate"], ["Monto a recibir", "Amount to receive"], ["Comisión", "Fee"],
  ["Titular simulado", "Simulated account holder"], ["Cobro simulado", "Simulated collection request"],
  ["Cuenta receptora", "Receiving account"], ["Tipo de cambio simulado", "Simulated exchange rate"],
  ["Operación", "Operation"], ["Bóveda", "Savings vault"], ["Monto", "Amount"], ["Nombre", "Name"],
  ["Moneda", "Currency"], ["Tarjeta simulada", "Simulated card"], ["Estado solicitado", "Requested status"],
]);
const operationValues = new Map([
  ["Depósito en bóveda", "Vault deposit"], ["Retiro de bóveda", "Vault withdrawal"],
  ["Crear bóveda", "Create savings vault"], ["Registrar usuario ficticio", "Register fictional user"],
]);
const errorMessages = new Map([
  ["Sign in with the account owner's key.", "Inicia sesión con la clave del titular."],
  ["Invalid owner key.", "La clave del titular es incorrecta."],
  ["Invalid owner host.", "Abre la página del titular en tu Mac."],
  ["Invalid browser session token.", "La sesión no es válida. Recarga la página."],
  ["The linked account is unavailable.", "La cuenta vinculada no está disponible."],
  ["Link your belo account in WhatsApp.", "Vincula tu cuenta de belo en WhatsApp."],
  ["Quote unavailable. Ask Ana de Belo for a new quote.", "La cotización no está disponible. Pide una nueva a Ana de Belo."],
  ["The linked quote is unavailable.", "La cotización vinculada no está disponible."],
  ["This quote is unavailable for the linked account.", "La cotización no está disponible para la cuenta vinculada."],
  ["The linked account changed. Ask for a new quote.", "La cuenta vinculada cambió. Pide una nueva cotización."],
  ["Choose a decision for the reviewed quote.", "Elige si aprobar o rechazar la cotización revisada."],
  ["The quote changed. Review its latest details.", "La cotización cambió. Revisa los detalles actualizados."],
  ["Approval service temporarily unavailable. Retry this request.", "El servicio de aprobaciones no está disponible. Vuelve a consultar el estado."],
  ["Operation not found.", "No se encontró la operación."],
]);
const checkStatus = ["Consultar estado", "Check status"];

function setCopy(node, spanish, english) {
  node.dataset.es = spanish;
  node.dataset.en = english;
  node.textContent = node.dataset[language.value];
  return node;
}

function applyLanguage() {
  language.value = window.BelocitoLanguage.get();
  document.documentElement.lang = language.value;
  for (const node of document.querySelectorAll("[data-en]")) {
    setCopy(node, node.dataset.es ?? node.textContent, node.dataset.en);
  }
  for (const node of details.querySelectorAll("time")) formatTime(node);
}

language.addEventListener("change", () => {
  window.BelocitoLanguage.set(language.value);
  applyLanguage();
});

function formatTime(node) {
  const locale = language.value === "es" ? "es-CO" : "en-US";
  node.textContent = new Date(node.dateTime).toLocaleString(locale);
}

function deadline(labels, expiresAt) {
  const time = document.createElement("time");
  time.dateTime = expiresAt;
  formatTime(time);
  const paragraph = document.createElement("p");
  paragraph.append(setCopy(document.createElement("span"), ...labels), " ", time);
  return paragraph;
}

function element(tag, text, classes) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (classes) node.className = classes;
  return node;
}

function fieldValue(label, value) {
  const node = element("dd", value);
  if (label === "Operación" && operationValues.has(value)) return setCopy(node, value, operationValues.get(value));
  if (label === "Estado solicitado" && value === "frozen") return setCopy(node, "Congelada", "Frozen");
  if (label === "Estado solicitado" && value === "active") return setCopy(node, "Activa", "Active");
  if (label === "Comisión" && value === "Sin desglose separado en la cotización") {
    return setCopy(node, value, "Not listed separately in the quote");
  }
  const unknownCurrency = "moneda sin informar";
  if (label === "Comisión informada" && value.endsWith(" · " + unknownCurrency)) {
    node.replaceChildren(value.slice(0, -unknownCurrency.length),
      setCopy(document.createElement("span"), unknownCurrency, "currency unspecified"));
  }
  return node;
}

async function request(route, data) {
  const init = {headers: {"Accept": "application/json"}};
  if (data !== undefined) {
    init.method = "POST";
    init.headers["Content-Type"] = "application/json";
    init.headers["X-CSRF-Token"] = csrf;
    init.body = JSON.stringify(data);
  }
  const response = await fetch(route, init);
  const result = await response.json();
  if (!response.ok) {
    if (response.status === 401) {
      csrf = "";
      form.hidden = false;
      review.hidden = true;
    }
    throw new Error(result.error);
  }
  return result;
}

function showError(error) {
  const english = error.message;
  if (errorMessages.has(english)) setCopy(title, errorMessages.get(english), english);
  else setCopy(title, "No se pudo completar la solicitud. Consulta de nuevo el estado.", "The request could not be completed. Check the status again.");
  if (csrf) {
    review.hidden = false;
    controls.replaceChildren(action(checkStatus, refresh, "secondary"));
  }
}

function action(labels, callback, cssClass) {
  const button = setCopy(element("button", "", cssClass), ...labels);
  button.type = "button";
  button.onclick = async () => {
    for (const control of controls.querySelectorAll("button")) control.disabled = true;
    try {
      await callback();
    } catch (error) {
      showError(error);
    }
  };
  return button;
}

function render(result) {
  review.hidden = false;
  details.replaceChildren();
  controls.replaceChildren();
  if (result.status === "review") {
    const quote = result.quote;
    setCopy(title, "Comprueba los importes y el destino antes de decidir.", "Check the amounts and destination before deciding.");
    const rows = document.createElement("dl");
    for (const [label, value] of quote.details) {
      const heading = element("dt", label);
      if (fieldLabels.has(label)) setCopy(heading, label, fieldLabels.get(label));
      rows.append(heading, fieldValue(label, value));
    }
    const heading = document.createElement("h2");
    details.append(setCopy(heading, ...(operations[quote.operation] || ["Operación", "Transaction"])), rows,
      deadline(["Vence:", "Expires:"], quote.expires_at));
    const decide = decision => async () => render(await request(path, {decision, fingerprint: result.fingerprint}));
    controls.append(action(["Aprobar esta cotización", "Approve this quote"], decide("approve")),
      action(["Rechazar", "Reject"], decide("reject"), "secondary"));
    return;
  }
  setCopy(title, ...((staging && simulatedStates[result.status]) || states[result.status] || states.unknown));
  if (result.approval_url) {
    const link = setCopy(document.createElement("a"), "Revisar en belo", "Review in belo");
    link.href = result.approval_url;
    link.rel = "noopener noreferrer";
    details.append(link);
  }
  if (result.approval_expires_at) {
    details.append(deadline(["Plazo de aprobación en belo:", "Approval deadline in belo:"], result.approval_expires_at));
  }
  if (["awaiting_approval", "pending", "processing", "unknown"].includes(result.status)) {
    controls.append(action(checkStatus, refresh, "secondary"));
  }
}

async function refresh() {
  render(await request(path));
}

async function openSession(data) {
  const session = data === undefined ? await request("/api/session") : await request("/api/login", data);
  csrf = session.csrf;
  staging = session.environment === "staging";
  if (staging) setCopy(byId("account-mode"), "Staging · Dinero ficticio", "Staging · Fictional funds");
  else setCopy(byId("account-mode"), "Cuenta de belo", "Belo account");
  form.hidden = true;
  await refresh();
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  const button = form.querySelector("button");
  button.disabled = true;
  try {
    const key = form.elements.owner_key.value;
    form.elements.owner_key.value = "";
    await openSession({key});
  } catch (error) {
    showError(error);
  } finally {
    button.disabled = false;
  }
});

applyLanguage();
openSession().catch(showError);
