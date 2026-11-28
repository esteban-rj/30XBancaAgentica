# Connect a WhatsApp test number

## Create the Meta test app

1. Sign in to **Meta for Developers → My Apps → Create App**. Select **Connect with customers through WhatsApp**, choose a business portfolio, and open **WhatsApp → API Setup**. In the use-case dashboard this is **Customize → Start using the API**. [Meta setup guide](https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started)
2. Select the test sender in **From**. Add your WhatsApp number to **To** using its country code and verify it. Use **Send message** to deliver Meta's sample, then reply from your phone. Save the **Phone Number ID**, **WhatsApp Business Account ID** (WABA ID) and Graph API version displayed in the sample request.
3. Click **Generate access token** in **API Setup** and accept access for the test business. Keep the temporary token's expiry in mind when scheduling the demo. Copy **App secret** from **App settings → Basic → Show**. [Meta access tokens](https://developers.facebook.com/documentation/business-messaging/whatsapp/access-tokens)
4. Generate a random webhook verification token and save it in a password manager. The same value goes into the application configuration and Meta's webhook setup.

## Configure the GitHub dev environment

Open **Settings → Environments → dev** in the project repository. Enter these names exactly. Put secret values in environment secrets. [Project environments](https://github.com/esteban-rj/30XBancaAgentica/settings/environments)

| Setting | Kind | Source and purpose |
| --- | --- | --- |
| `WHATSAPP_CLOUD_PHONE_NUMBER_ID` | Variable | The sending number's numeric **Phone Number ID** from Meta. |
| `WHATSAPP_GRAPH_VERSION` | Variable | The version in Meta's setup example, including the leading `v`. |
| `WHATSAPP_CLOUD_ACCESS_TOKEN` | Secret | Meta access token for sending messages and accessing media. |
| `WHATSAPP_CLOUD_APP_SECRET` | Secret | Meta app secret for verifying signatures on incoming events. |
| `WHATSAPP_CLOUD_VERIFY_TOKEN` | Secret | Your random verification token for the initial webhook handshake. |
| `GATEWAY_STT_PROVIDER` | Optional variable | `hermes` runs Whisper locally in the gateway. Select `openai` for the OpenAI Transcriptions API or `sol` for Sol. |
| `OPENAI_TRANSCRIPTION_API_KEY` | Secret for `openai` | Create a project API key with permission to call `/v1/audio/transcriptions`. The gateway uses it to transcribe new voice notes from the linked WhatsApp number. [OpenAI API keys](https://platform.openai.com/api-keys) |
| `GATEWAY_TTS_PROVIDER` | Optional variable | `sol` enables spoken replies to voice notes; `off` uses text replies. |
| `SOL_API_KEY` | Optional secret | Required if either voice provider is `sol`. |

To enable OpenAI, add the key to the GitHub **dev** environment secrets, set the environment variable `GATEWAY_STT_PROVIDER` to `openai`, and deploy the **whatsapp** component. The gateway sends the recording to `gpt-transcribe` with a Spanish language hint. OpenAI bills the API project for usage. After transcription, the gateway routes a recognized balance request to the demo wallet or the sender's linked belo connector. [OpenAI file transcription guide](https://developers.openai.com/api/docs/guides/speech-to-text)

## Deploy and register the webhook

1. Apply the project's API Gateway deploy-role update in the test account. Follow the AWS section of the [README](../README.md#plan-the-aws-foundation). AWS provides the HTTPS hostname and certificate.
2. In **Actions → Deploy AWS dev → Run workflow**, choose branch **main**, components **whatsapp** and leave **apply** cleared. Review the plan. Repeat with **apply** selected to deploy payments and the gateway. The workflow publishes images and initializes runtime secrets during preparation. [Deploy AWS dev](https://github.com/esteban-rj/30XBancaAgentica/actions/workflows/deploy-dev.yml)
3. Copy the actual **Owner sign-in** URL from the successful workflow and append `/whatsapp/webhook`. The full address has the form `https://<api-id>.execute-api.us-east-2.amazonaws.com/whatsapp/webhook`.
4. In **WhatsApp → Configuration → Webhooks**, enter that callback and the same **Verify token**. Select **Verify and save**. In **Manage webhook fields**, subscribe to **messages** on the **WhatsApp Business Account** object. If real incoming messages do not arrive, verify that this app is subscribed to this WABA with `GET /<WABA-ID>/subscribed_apps` in Meta's Graph API Explorer. An authorized business administrator can subscribe it with `POST /<WABA-ID>/subscribed_apps` using the correct app and WABA. [Meta webhooks](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/overview/) · [WABA subscribed apps](https://developers.facebook.com/docs/graph-api/reference/whats-app-business-account/subscribed_apps/)

## Pair your phone and test text and voice

1. On the phone you verified in Meta, open the WhatsApp conversation where the test sender sent the first message. Type `saldo`. An unlinked phone receives a request for a pairing code. If the agent returns your demo balance, your phone is already linked and you can skip to step 4.
2. Once the agent asks for a code, open **AWS CloudShell → Ohio (us-east-2)** in the test account with operator access to the gateway table. In a fresh CloudShell checkout, run the following. Enter your **own WhatsApp number** at the prompt, including the country code, using digits only. The **Phone Number ID** in Meta identifies the business sender.

   ```sh
   git clone --depth 1 https://github.com/esteban-rj/30XBancaAgentica.git
   cd 30XBancaAgentica
   read -rp 'Your WhatsApp number with country code: ' wa_sender
   AWS_DEFAULT_REGION=us-east-2 GATEWAY_TABLE=30x-banca-dev-gateway python3 -m gateway link "$wa_sender"
   ```

3. In that same WhatsApp conversation, send `vincula CODE`, replacing `CODE` with the exact value CloudShell printed. It expires in ten minutes and works once, from the designated phone. Wait for “Este número quedó vinculado a la billetera de demostración.” Then type `saldo` to read the balance and available budget in COP.
4. Hold the WhatsApp microphone, say **“Saldo”** and send the voice note. With transcription working, the expected reply is the same balance and budget. The default response is text. Spoken replies require the optional Sol text-to-speech configuration.

To read your own account after pairing, [authorize the local belo connector on your Mac](belo-local.md). An opted-in phone receives the belo balance by text. The demo budget remains available with `presupuesto`.

**If the first text gets no reply:** In Meta's WhatsApp setup, check the verified recipient, the `messages` field subscription and the app's subscription to the test WABA. The app dashboard shows which deliveries are available in its current publication mode. A dashboard test can succeed while phone-originated messages are unavailable. Check the gateway's access token if AWS receives the incoming message but the reply never reaches your phone. [Meta's test phone walkthrough](https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started)

**Optional payment test:** Record “Paga Internet, noventa y cinco mil pesos.” When the agent asks for the details in writing, type `paga Internet COP 95.000`. The gateway creates a synthetic proposal and returns its approval link. The authorized test-account owner can open that link, sign in with `BANK_OWNER_SECRET` from **AWS Secrets Manager → 30x-banca-dev-payments-runtime**, and review the payee, amount, fee and remaining budget before choosing **Approve payment**. Use `estado OPERATION_ID` for the receipt.

To unlink your phone, send `desvincula` from the linked number. The wallet owner can also run `AWS_DEFAULT_REGION=us-east-2 GATEWAY_TABLE=30x-banca-dev-gateway python3 -m gateway disconnect` from the checkout.

## Refresh a temporary Meta token

The first deployment seeds **AWS Secrets Manager → 30x-banca-dev-gateway-runtime** from the GitHub values. For rotation, replace the expired `WHATSAPP_CLOUD_ACCESS_TOKEN` in that AWS secret, preserving the other keys. Update its GitHub dev secret as well and rerun the **whatsapp** workflow so ECS picks up the new secret version. Meta also supports system-user tokens for ongoing use. [Meta access tokens](https://developers.facebook.com/documentation/business-messaging/whatsapp/access-tokens)
