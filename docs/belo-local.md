# Connect belo to BELOCITO in WhatsApp

Authorize belo on the Mac and keep the connector running while you use BELOCITO. The WhatsApp gateway runs on the same Mac. Meta delivers messages through a webhook-only HTTPS tunnel. An expanded session keeps the belo access token in the connector's memory and separates the chat tools from owner approval. [WhatsApp balance flow](ARCHITECTURE.md#read-your-belo-balance-from-whatsapp)

## Authorize the connector on your Mac

1. Start the Compose stack and pair your phone with the local gateway. In a second Terminal window on the same Mac, open this checkout. For the isolated Colima profile, set `export DOCKER_CONTEXT=colima-banca` here as well. [Start the stack](whatsapp.md#start-docker-compose-on-the-mac) · [Pair your phone](whatsapp.md#pair-your-phone-and-test-text-and-voice)
2. Start the interactive connector. Compose publishes the callback on Mac loopback port 8765 for this session. The connector uses the existing public `BELO_CLIENT_ID` when supplied. Otherwise it reuses the client ID in its volume or registers one on first use.

   ```sh
   docker compose run --rm --service-ports connector --register --expanded
   ```

3. When prompted in Terminal, enter your own paired WhatsApp number with its country code. Spaces, parentheses, hyphens and a leading plus sign are accepted. Open the consent URL from Terminal in a browser on this same Mac. Sign in to the intended belo account and review the requested scopes. After you approve, the browser returns to `http://127.0.0.1:8765/callback`. Leave Terminal running after authorization.
4. In the private WhatsApp chat with the test sender, send the full **`conecta belo …`** text printed in Terminal. The part after `belo` is a pairing digest specific to this phone number and connector run. Wait for **“Conector de belo vinculado”**. Keep provider tokens, sign-in codes and callback URLs out of chat.

After sign-in, Terminal lists the scopes returned by belo, the requested scopes absent from the grant and the number of tools available to BELOCITO. The connector checks the authenticated MCP catalog and opens a Unix socket for the current pairing. The event MCP publishes `belo_get_balances` and returns the available amount for each currency. The connector also recognizes `account.balances` when a provider advertises that name with a compatible schema. For a balance-only session, run the same command without `--expanded`.

## Check the balance

1. Send **`saldo`** as a new text message. Look for BELOCITO’s answer containing the amounts and denominations returned by belo, or an explanation if none were reported. Compare with the same account in the belo app. You can confirm success without sharing amounts or screenshots.
2. With the Mac still awake and connected, enable OpenAI transcription in the gateway and send a new WhatsApp voice note saying **“saldo”**. The gateway obtains a transcript, Hermes selects the tool and creates the reply, and WhatsApp delivers it as text.

For a single asset, send **“¿Todavía tengo USDC disponible?”** or record **“¿Cuánto ether me queda?”**. Terra interprets the wording and asset in Hermes. The reply contains the requested currency amount from belo. A reported zero, a missing asset and an unavailable connector produce distinct responses.

## Expanded belo permissions

The expanded connector requests all 17 published scopes. The default balance session requests only `account:read`. Each chat tool requires a matching scope on the current grant and a compatible operation in the authenticated MCP catalog. [belo protected resource metadata](https://b2b.belo.app/.well-known/oauth-protected-resource)

| Scope | What BELOCITO can do |
| --- | --- |
| `account:read` | Read available balances by asset. |
| `contacts:read` | List contacts or look up a saved contact. |
| `deposits:read` | Show receiving addresses and their networks. |
| `pix:read` | Look up a Pix recipient or an indicative price. |
| `pix:write` | Prepare a Pix quote for owner approval. |
| `swaps:execute` | Prepare an asset conversion quote for owner approval. |
| `transactions:read` | List transactions, find a transaction and check its status. |
| `transfers:initiate` | Prepare a transfer quote for owner approval. |
| `transfers:read` | Check supported networks, limits and fees for an asset. |
| `vaults:read` | List vaults and read their details. |
| `vaults:write` | Requested for savings vault management. Deposits and withdrawals in chat are pending a verified provider operation with owner approval. |
| `cards:read`, `cards:write` | Requested for cards. Chat support is pending. |
| `payments:read`, `payments:write` | Requested for payments. Chat support for this permission family is pending. |
| `end-users:read`, `end-users:write` | Requested for end-user management. The personal chat has no end-user management tools. |

For a read-only check, try **“¿Qué redes admite belo para transferir USDT?”**. If a tool is absent from belo's authenticated catalog or needs an ungranted scope, the connector leaves it unavailable.

To move money, ask for a quote and specify the intended amount, currency and destination or conversion pair. Open the review link **in a browser on the Mac**, sign in to the owner UI with the local owner key, and review the exact debit, destination, fees and expiry. Select approve or reject. For a pending provider decision, finish the requested approval in belo and check the status of the original operation. A WhatsApp reply, including “sí”, cannot approve a debit. If belo requires Pix terms, review and accept them through belo's own interface before asking for a quote.

| What you see | What to do |
| --- | --- |
| Client registration is declined | Ask belo for a public client ID approved for the exact redirect `http://127.0.0.1:8765/callback`. Set `BELO_CLIENT_ID` in the private `.env` and run the connector again. |
| The callback page cannot connect | Open the authorization link on the Mac running the connector. Start a fresh authorization if the process exited or the link expired. |
| WhatsApp asks for a wallet pairing code | Complete the original phone pairing first, then send the connector command from that same phone. |
| The real balance is unavailable | Check that the Mac is awake, the connector is running and the account authorization is current. Retry with a new `saldo` message. An unavailable connector produces an unavailable reply for the linked account. |

## Disconnect and reconnect

Send **`desconecta belo`** from the paired phone to remove access to the linked account for future queries. Press **Control-C** in Terminal to stop the connector and discard its in-memory credentials. To reconnect with the saved public client ID, repeat the authorization command and send the new pairing command from the same phone.

The phone binding persists in the gateway volume. The expanded connector keeps each quote in memory until approval, expiry or restart. The owner service records decisions in its local SQLite database. After an uncertain result, it checks the original provider ID. The connector reaches the gateway over a private local connection independent of the public webhook tunnel.

## Upgrade an existing connector session

An already running connector keeps its original code and OAuth grant in memory when the rest of Compose is upgraded. Existing balance and quote tools continue to use that session. To use newly added connector operations, finish any open quote reviews, then close the connector with **Control-C** in its Terminal. If it was launched detached, stop that specific connector container. Run the expanded authorization command above and use the new pairing command from the same WhatsApp phone. Renewing the session requires the owner's consent in the browser.

## Income alerts

Link the paired phone to an expanded connector running the current version with `transactions:read`. Send **`activa avisos de ingresos`** or **`enable income alerts`**. To choose a share for the question, send **`activa avisos de ingresos al 10%`** or **`enable income alerts at 10%`**, replacing 10 with a whole percentage from 1 to 100. You can also leave the percentage open. To stop, send **`desactiva avisos de ingresos`** or **`disable income alerts`**.

With the Mac awake and the grant active, the gateway checks every two minutes while the paired phone's latest signed user message is within the WhatsApp customer service window. It stops shortly before the 24-hour cutoff and resumes after a new user message. An eligible reply in the chat can also include a question. Background checks pause during an active conversation decision. The gateway omits alerts outside the service window. Business-initiated messages outside that window require an approved message template. [WhatsApp Business Messaging Policy](https://business.whatsapp.com/policy)

BELOCITO checks deposits created after opt-in. It recognizes a positive amount and the provider's `success` status. The transaction catalog also lists transfers but does not distinguish every incoming transfer from an outgoing one. Only entries classified as deposits qualify. BELOCITO reads one page of up to 50 movements per check, then revisits the history to pick up deposits that settle later. A backlog can delay an alert.

Each eligible deposit can trigger one question about setting aside a share. The question omits balances, amounts, receipts and counterparties. Within 30 minutes, reply **`sí`** to calculate your chosen share, supply a percentage such as **`20%`**, or decline with **`no`**. When you have left the share open, an affirmative reply asks which percentage to calculate. The connector rechecks the original settled deposit and returns the exact share in its currency. If the original amount cannot be verified, BELOCITO asks for the exact terms. To request a quote, send the intended amount, currency and destination together. A debit requires separate approval on the authenticated owner page on the Mac and any approval requested by belo.

The preference belongs to the paired phone and its current connector session. Reconnect and opt in again after changing that pairing. Disabling income alerts or asking to forget financial memory removes the preference and recorded deposit matches. SQLite stores only pseudonymous identifiers for matched deposits and turns, plus the timing and preferences used to check the ledger and handle replies.
