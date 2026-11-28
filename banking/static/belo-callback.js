async function completeAuthorization() {
  const params = new URLSearchParams(location.search);
  history.replaceState(null, "", location.pathname);
  if (params.has("error")) throw new Error("Authorization was declined or interrupted.");
  if (params.getAll("code").length !== 1 || params.getAll("state").length !== 1) {
    throw new Error("Invalid authorization response. Return to the wallet to connect again.");
  }
  const session = await fetch("/api/session");
  if (!session.ok) throw new Error("Sign in again from the wallet and restart the connection.");
  const {csrf} = await session.json();
  const response = await fetch("/api/belo/complete", {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-CSRF-Token": csrf},
    body: JSON.stringify({code: params.get("code"), state: params.get("state")})
  });
  if (!response.ok) throw new Error((await response.json()).error || "Authorization failed.");
  return "Read-only access is connected. Return to the wallet to list available tools.";
}

completeAuthorization().then(result => {
  document.getElementById("result").textContent = result;
}).catch(error => {
  document.getElementById("result").textContent = error.message;
});
