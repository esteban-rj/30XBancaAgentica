# Connect a WhatsApp test number

## Create the Meta test app

1. Sign in to **Meta for Developers → My Apps → Create App**. Select **Connect with customers through WhatsApp**, choose a business portfolio, and open **WhatsApp → API Setup**. In the use-case dashboard this is **Customize → Start using the API**. [Meta setup guide](https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started)
2. Select the test sender in **From**. Add your WhatsApp number to **To** using its country code and verify it. Use **Send message** to deliver Meta's sample, then reply from your phone. Save the **Phone Number ID**, **WhatsApp Business Account ID** (WABA ID) and Graph API version displayed in the sample request.
3. Click **Generate access token** in **API Setup** and accept access for the test business. Keep the temporary token's expiry in mind when scheduling the demo. Copy **App secret** from **App settings → Basic → Show**. [Meta access tokens](https://developers.facebook.com/documentation/business-messaging/whatsapp/access-tokens)

## Start Docker Compose on the Mac

Use a running Docker engine with Compose v2. Run the commands from the project root. For the isolated Colima profile `banca`, set `export DOCKER_CONTEXT=colima-banca` in each Terminal window first. Docker Desktop users can use their existing context.

1. Run `python3 scripts/local_setup.py`. It creates the private `.env` file and generates the owner key, the internal service credential and the Meta webhook verify token. On later runs it preserves supplied values. [Environment template](../.env.example)
2. Edit `.env` locally. Populate the Meta values below using the app and test sender that will deliver the messages. Keep the private file on the Mac. GitHub environment secrets cannot be retrieved as plaintext from GitHub.
3. Start and inspect the stack.

   ```sh
   docker compose up -d --build
   docker compose ps
   python3 scripts/local_webhook.py
   ```

   The helper obtains the temporary hostname from the tunnel, checks the public verification challenge and route isolation, then prints the URL to use in Meta. To select the isolated Colima engine explicitly, use `python3 scripts/local_webhook.py --context colima-banca`. The owner UI is available on the Mac at `http://127.0.0.1:8080`. Open it in the Mac browser and sign in with `BANK_OWNER_SECRET` from the private file.
4. Keep Docker and the Mac running for the session. The tunnel gets a random public hostname without requiring a domain. After recreating the tunnel, run the callback helper again and enter the new URL in Meta. [Cloudflare Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)

| Local setting | Value |
| --- | --- |
| `WHATSAPP_CLOUD_PHONE_NUMBER_ID`, `WHATSAPP_GRAPH_VERSION` | The sending number's numeric phone ID and the Graph API version in Meta's API Setup example. |
| `WHATSAPP_CLOUD_ACCESS_TOKEN` | Generate a fresh token in the Meta test app. Meta rejected the token used in the previous AWS environment. The local gateway needs a valid token to reply and fetch voice media. Replace it here at expiry and run `docker compose up -d gateway`. |
| `WHATSAPP_CLOUD_APP_SECRET` | The app secret under Meta **App settings → Basic**. The gateway uses it to verify webhook signatures. |
| `WHATSAPP_CLOUD_VERIFY_TOKEN` | The locally generated value to enter when Meta verifies the new callback. |
| `GATEWAY_STT_PROVIDER`, `OPENAI_TRANSCRIPTION_API_KEY` | Use `off` for text only. For voice notes, select `openai-direct` and supply a key authorized for audio transcription. The gateway sends the voice recording to OpenAI. The OpenAI project is billed for usage. [OpenAI audio transcription](https://developers.openai.com/api/docs/guides/speech-to-text) |

## Switch the Meta callback

1. Before changing Meta, save the previous callback URL and keep its verification token available to the operator. For the previous AWS test deployment, the callback is `https://9jc04w8fwh.execute-api.us-east-2.amazonaws.com/whatsapp/webhook`.
2. After editing `.env`, run `docker compose up -d --no-deps --wait gateway` and `docker compose exec -T gateway python -m gateway verify-meta`. Meta checks the phone ID, access token and app-secret proof. If the proof fails, copy **App secret** from the same app under **App settings → Basic → Show** and repeat. Then run `python3 scripts/local_webhook.py` and copy the returned **HTTPS URL including `/whatsapp/webhook`**. [Meta secure requests](https://developers.facebook.com/docs/graph-api/guides/secure-requests)
3. In **Meta → WhatsApp → Configuration → Webhooks**, paste the URL and the local `WHATSAPP_CLOUD_VERIFY_TOKEN`. Choose **Verify and save**. Under **Manage webhook fields**, subscribe to `messages` on the WhatsApp Business Account. A dashboard test checks event delivery. A new message from your own test phone also checks the app subscription, sender and reply token. [Meta webhooks](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/overview/)
4. Pair the phone with the Mac gateway and send a fresh text using the steps below. Confirm the reply reaches that phone before retiring the AWS deployment. To roll back, restore the previous AWS callback and its verify token in Meta, then repeat the phone check. The two gateways have separate pairings and ledgers.

The test WABA can also use a webhook override for this app. Its `messages` events then follow the WABA override even if the app dashboard displays another callback. When the tunnel hostname changes, update the override by posting the verified `override_callback_uri` and the local `verify_token` to `/{WABA-ID}/subscribed_apps`. Read the same edge and check the override on the row for this app. To return to the app dashboard callback, subscribe the app to the same WABA again with no override parameters. [Meta WABA callback and rollback](https://www.postman.com/meta/whatsapp-business-platform/request/l6a09ow/override-callback-url)

## Pair your phone and test text and voice

1. In Mac Terminal, issue an invitation for the phone you verified in Meta. Replace `YOUR_NUMBER` with the user's WhatsApp number including country code and digits only. This invitation belongs to the local gateway's SQLite volume.

   ```sh
   docker compose exec gateway python -m gateway link YOUR_NUMBER
   ```

2. In the WhatsApp chat with the Meta test sender, type `vincula CODE`, substituting the invitation from Terminal. It expires after ten minutes. From an already paired phone, continue directly to the balance check.
3. Send a fresh `saldo`. The default reply identifies the **demo wallet**. To read your account, [authorize the belo connector](belo-local.md) and send `saldo` again. `presupuesto` reads the demo budget.
4. With transcription enabled, hold the WhatsApp microphone and say **“saldo”**. The gateway should return the selected balance as text. A real balance reply is only verified when you receive it.
5. For a synthetic payment, type `paga Internet COP 95.000`. Open the approval page on the Mac and review the payee, amount, fee and budget. Approve or reject as the owner. Use `estado OPERATION_ID` to request the receipt.

If the phone receives no reply, check the verified recipient and token expiry in Meta, the app subscription to the test WABA, and the current tunnel URL. If `saldo` asks for pairing after migration, pair on the Mac even if the same phone was previously linked on AWS. To unlink, send `desvincula` from the paired phone. [Meta test phone setup](https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started) · [WABA subscribed apps](https://developers.facebook.com/docs/graph-api/reference/whats-app-business-account/subscribed_apps/)
