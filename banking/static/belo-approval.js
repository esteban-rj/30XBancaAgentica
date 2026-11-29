const byId = id => document.getElementById(id);
const form = byId("owner-login");
const review = byId("review");
const title = byId("message");
const details = byId("review-body");
const controls = byId("decision-controls");
const quoteId = location.pathname.split("/").pop();
const path = "/api/belo/approvals/" + encodeURIComponent(quoteId);
let csrf = "";
let staging = false;

const operations = {
  belo_preview_transfer: "Transferencia",
  belo_preview_swap: "Cambio de moneda",
  belo_preview_pix_payout: "Pago Pix",
  belo_preview_create_vault: "Crear bóveda",
  belo_preview_fund_vault: "Depositar en bóveda",
  belo_preview_withdraw_vault: "Retirar de bóveda",
  belo_preview_set_card_status: "Cambiar estado de tarjeta",
  belo_preview_payment: "Pagar a comercio",
  belo_preview_pay_collection_link: "Pagar cobro simulado",
  belo_preview_create_end_user: "Registrar usuario",
};
const states = {
  awaiting_approval: "Abre belo para revisar y aprobar o rechazar la operación.",
  pending: "Belo está procesando tu operación.",
  processing: "Estamos enviando tu decisión a belo.",
  success: "Belo confirmó la operación.",
  failed: "Belo informa que la operación falló.",
  unknown: "Belo aún no confirma el resultado. Consulta el estado antes de intentar otra operación.",
  expired: "El plazo de esta operación venció. Solicita una nueva cotización en tu chat.",
  rejected: "La operación fue rechazada.",
};

function element(tag, text, classes) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (classes) node.className = classes;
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
    throw new Error(result.error || "No se pudo completar la solicitud.");
  }
  return result;
}

function action(label, callback, cssClass) {
  const button = element("button", label, cssClass);
  button.type = "button";
  button.onclick = async () => {
    for (const control of controls.querySelectorAll("button")) control.disabled = true;
    try {
      await callback();
    } catch (error) {
      title.textContent = error.message;
      if (csrf) controls.replaceChildren(action("Consultar estado", refresh, "secondary"));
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
    title.textContent = "Comprueba los importes y el destino antes de decidir.";
    const rows = document.createElement("dl");
    for (const [label, value] of quote.details) {
      rows.append(element("dt", label), element("dd", value));
    }
    const deadline = new Date(quote.expires_at).toLocaleString();
    details.append(element("h2", operations[quote.operation]), rows, element("p", "Vence: " + deadline));
    const decide = decision => async () => render(await request(path, {decision, fingerprint: result.fingerprint}));
    controls.append(action("Aprobar esta cotización", decide("approve")), action("Rechazar", decide("reject"), "secondary"));
    return;
  }
  const simulatedStates = {
    success: "El simulador completó la operación con fondos ficticios.",
    processing: "El simulador está procesando tu decisión.",
    unknown: "Consulta de nuevo el estado de la operación simulada.",
  };
  title.textContent = (staging && simulatedStates[result.status]) || states[result.status] || states.unknown;
  if (result.approval_url) {
    const link = element("a", "Revisar en belo");
    link.href = result.approval_url;
    link.rel = "noopener noreferrer";
    details.append(link);
  }
  if (result.approval_expires_at) {
    details.append(element("p", "Plazo de aprobación en belo: " + new Date(result.approval_expires_at).toLocaleString()));
  }
  if (["awaiting_approval", "pending", "processing", "unknown"].includes(result.status)) {
    controls.append(action("Consultar estado", refresh, "secondary"));
  }
}

async function refresh() {
  render(await request(path));
}

async function openSession(data) {
  const session = data === undefined ? await request("/api/session") : await request("/api/login", data);
  csrf = session.csrf;
  staging = session.environment === "staging";
  byId("account-mode").textContent = staging ? "Staging · Dinero ficticio" : "Cuenta de belo";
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
    title.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

openSession().catch(error => { title.textContent = error.message; });
