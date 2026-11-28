# Read your belo balance in WhatsApp

Use your Mac to authorize read-only access to belo and keep the connector running while you test. AWS receives WhatsApp messages and delivers the reply. The belo access token stays in the connector's memory. [Cloud and local flow](../README.md#read-your-belo-balance-from-whatsapp)

## Authorize the connector on your Mac

1. Open **Terminal** in the project checkout. The AWS dev gateway must be running this release. Use the phone you already paired with the AWS test sender. [Deploy the WhatsApp gateway](whatsapp.md#deploy-and-register-the-webhook) · [Pair a phone](whatsapp.md#pair-your-phone-and-test-text-and-voice)
2. On a Mac, double-click [connect-belo.command](../scripts/connect-belo.command) in Finder to start the connector in Terminal. You can also run the following command from the project root. It registers a public loopback client on first use and reuses its ID on later runs.

   ```sh
   python3 -m banking.local_connector --register
   ```

   If belo has already issued you a client ID for this callback, start with that ID instead. Replace `CLIENT_ID` with its value.

   ```sh
   python3 -m banking.local_connector --client-id CLIENT_ID
   ```

3. When prompted in Terminal, enter your own paired WhatsApp number with its country code. Spaces, parentheses, hyphens and a leading plus sign are accepted. On this same Mac, sign in to the intended account in the belo authorization page and review the `account:read` permission. After you approve, the browser returns to `http://127.0.0.1:8765/callback`. Leave Terminal running after authorization.
4. In the private WhatsApp chat with the test sender, send the full **`conecta belo …`** text printed in Terminal. The part after `belo` is a pairing digest specific to this phone number and connector run. Wait for **“Conector de belo vinculado”**. Keep provider tokens, sign-in codes and callback URLs out of chat.

After sign-in, the Mac checks the authenticated catalog for the read-only balance tool. The event MCP publishes `belo_get_balances` and returns the available amount for each currency. The connector also recognizes `account.balances` when a provider advertises that name with a compatible schema.

## Check the balance

1. Send **`saldo`** as a new text message. Look for **“Saldo de tu cuenta de belo”** and an amount for each currency returned, or a message that belo returned no balances. Compare with the same account in the belo app. You can confirm success without sharing amounts or screenshots.
2. With the Mac still awake and connected, send a new WhatsApp voice note saying **“saldo”**. The gateway transcribes the request and replies by text.
3. Send **`presupuesto`** to read the demo budget. The connector only reads account balances. Payments and spending rules use the demo wallet.

| What you see | What to do |
| --- | --- |
| Client registration is declined | Ask belo for a public client ID approved for the exact redirect `http://127.0.0.1:8765/callback`. Start the connector with `--client-id`. |
| The callback page cannot connect | Open the authorization link on the Mac running the connector. Start a fresh authorization if the process exited or the link expired. |
| WhatsApp asks for a wallet pairing code | Complete the original phone pairing first, then send the connector command from that same phone. |
| The reply says “billetera de prueba” | Send the pairing command printed by the current connector to the test sender and wait for acknowledgment before sending `saldo` again. |
| The real balance is unavailable | Check that the Mac is awake, the connector is running and the account authorization is current. Retry with a new `saldo` message. An unavailable connector produces an unavailable reply for the linked account. |

## Disconnect and reconnect

Send **`desconecta belo`** from the paired phone to return balance queries to the demo wallet. Press **Control-C** in Terminal to stop the connector and discard its in-memory credentials. To reconnect with the saved public client ID, run `python3 -m banking.local_connector`, authorize belo again and send the new pairing command from the same phone.

The development gateway uses a single ECS task. The phone binding survives task restarts. Each balance request and result are held in memory for delivery, so a gateway restart during a lookup can require a new `saldo` message. The connector polls AWS over HTTPS. The only listener on the Mac is the temporary OAuth callback on its loopback interface.
