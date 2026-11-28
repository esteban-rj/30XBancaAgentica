# Read your belo balance in WhatsApp

Use your Mac to authorize read-only access to belo and keep the connector running while you test. The WhatsApp gateway runs on the same Mac. Meta delivers messages through a webhook-only HTTPS tunnel. The belo access token stays in the connector's memory. [WhatsApp balance flow](../README.md#read-your-belo-balance-from-whatsapp)

## Authorize the connector on your Mac

1. Start the Compose stack and pair your phone with the local gateway. In a second Terminal window on the same Mac, open this checkout. For the isolated Colima profile, set `export DOCKER_CONTEXT=colima-banca` here as well. [Start the stack](whatsapp.md#start-docker-compose-on-the-mac) · [Pair your phone](whatsapp.md#pair-your-phone-and-test-text-and-voice)
2. Start the interactive connector. Compose publishes the callback on Mac loopback port 8765 for this session. The connector uses the existing public `BELO_CLIENT_ID` when supplied. Otherwise it reuses the client ID in its volume or registers one on first use.

   ```sh
   docker compose run --rm --service-ports connector
   ```

3. When prompted in Terminal, enter your own paired WhatsApp number with its country code. Spaces, parentheses, hyphens and a leading plus sign are accepted. Open the consent URL from Terminal in a browser on this same Mac. Sign in to the intended account on the belo authorization page and review the `account:read` permission. After you approve, the browser returns to `http://127.0.0.1:8765/callback`. Leave Terminal running after authorization.
4. In the private WhatsApp chat with the test sender, send the full **`conecta belo …`** text printed in Terminal. The part after `belo` is a pairing digest specific to this phone number and connector run. Wait for **“Conector de belo vinculado”**. Keep provider tokens, sign-in codes and callback URLs out of chat.

After sign-in, the Mac checks the authenticated catalog for the read-only balance tool. For a current grant, the connector opens a per-binding Unix socket on the private Docker volume. Hermes reads the short-lived grant in memory and calls the authenticated MCP directly. The event MCP publishes `belo_get_balances` and returns the available amount for each currency. The connector also recognizes `account.balances` when a provider advertises that name with a compatible schema.

## Check the balance

1. Send **`saldo`** as a new text message. Look for BELOCITO’s answer containing the amounts and denominations returned by belo, or an explanation if none were reported. Compare with the same account in the belo app. You can confirm success without sharing amounts or screenshots.
2. With the Mac still awake and connected, enable OpenAI transcription in the gateway and send a new WhatsApp voice note saying **“saldo”**. The gateway obtains a transcript, Hermes selects the tool and creates the reply, and WhatsApp delivers it as text.
3. Send **`presupuesto`** to read the demo budget. The connector only reads account balances. Payments and spending rules use the demo wallet.

For a single asset, send **“¿Todavía tengo USDC disponible?”** or record **“¿Cuánto ether me queda?”**. Terra interprets the wording and asset in Hermes. The reply contains the requested currency amount from belo. A reported zero, a missing asset and an unavailable connector produce distinct responses.

| What you see | What to do |
| --- | --- |
| Client registration is declined | Ask belo for a public client ID approved for the exact redirect `http://127.0.0.1:8765/callback`. Set `BELO_CLIENT_ID` in the private `.env` and run the connector again. |
| The callback page cannot connect | Open the authorization link on the Mac running the connector. Start a fresh authorization if the process exited or the link expired. |
| WhatsApp asks for a wallet pairing code | Complete the original phone pairing first, then send the connector command from that same phone. |
| The reply says “billetera de prueba” | Send the pairing command printed by the current connector to the test sender and wait for acknowledgment before sending `saldo` again. |
| The real balance is unavailable | Check that the Mac is awake, the connector is running and the account authorization is current. Retry with a new `saldo` message. An unavailable connector produces an unavailable reply for the linked account. |

## Disconnect and reconnect

Send **`desconecta belo`** from the paired phone to return balance queries to the demo wallet. Press **Control-C** in Terminal to stop the connector and discard its in-memory credentials. To reconnect with the saved public client ID, run `docker compose run --rm --service-ports connector` again, authorize belo again and send the new pairing command from the same phone.

A connector session opened before the BELOCITO upgrade can keep serving its existing paired phone through the previous private transport. A renewed grant uses the direct Hermes MCP client. Provider grants and balance replies stay in process memory. A gateway restart during a lookup can require a new `saldo` message. The phone binding persists in the gateway volume. The connector reaches the gateway over the private local connection, independently of the public webhook tunnel.
