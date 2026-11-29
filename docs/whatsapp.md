# Connect a WhatsApp test number

## Create the Meta test app

1. Sign in to **Meta for Developers → My Apps → Create App**. Select **Connect with customers through WhatsApp**, choose a business portfolio, and open **WhatsApp → API Setup**. In the use-case dashboard this is **Customize → Start using the API**. [Meta setup guide](https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started)
2. Select the test sender in **From**. Add your WhatsApp number to **To** using its country code and verify it. Use **Send message** to deliver Meta's sample, then reply from your phone. Save the **Phone Number ID**, **WhatsApp Business Account ID** (WABA ID) and Graph API version displayed in the sample request.
3. Click **Generate access token** in **API Setup** and accept access for the test business. Keep the temporary token's expiry in mind when testing WhatsApp. Copy **App secret** from **App settings → Basic → Show**. [Meta access tokens](https://developers.facebook.com/documentation/business-messaging/whatsapp/access-tokens)

## Start Docker Compose on the Mac

Use a running Docker engine with Compose v2. Run the commands from the project root. For the isolated Colima profile `banca`, set `export DOCKER_CONTEXT=colima-banca` in each Terminal window first. Docker Desktop users can use their existing context.

1. Run `python3 scripts/local_setup.py`. It creates the private `.env` file and generates the owner key and the Meta webhook verify token. On later runs it preserves supplied values. [Environment template](../.env.example)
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
| `WHATSAPP_CLOUD_ACCESS_TOKEN` | Use a current token from the Meta test app. The local gateway needs it to reply and fetch voice media. Replace it here at expiry, recreate the gateway and repeat the Meta credential check below. |
| `WHATSAPP_CLOUD_APP_SECRET` | The app secret under Meta **App settings → Basic**. The gateway uses it to verify webhook signatures. |
| `WHATSAPP_CLOUD_VERIFY_TOKEN` | The locally generated value to enter when Meta verifies the new callback. |
| `GATEWAY_STT_PROVIDER`, `OPENAI_TRANSCRIPTION_API_KEY` | Use `off` for text only. For voice notes, select `openai-direct` and supply a key authorized for audio transcription. The gateway sends the voice recording to OpenAI. The OpenAI project is billed for usage. [OpenAI audio transcription](https://developers.openai.com/api/docs/guides/speech-to-text) |
| `HERMES_OPENAI_MODEL`, `HERMES_OPENAI_API_KEY` | Beli uses `gpt-6.1-terra` for tool selection and final responses to text and transcribed requests. Set a dedicated inference key here or grant model access to the existing OpenAI transcription key, which Compose uses when this field is empty. OpenAI bills these interpretation requests separately from transcription. [Model documentation](https://developers.openai.com/api/docs/models) |

An existing installation keeps the model named in its private `.env`. Set `HERMES_OPENAI_MODEL=gpt-6.1-terra` to migrate. After editing the model or inference key, run `docker compose up -d --build hermes gateway`. Hermes runs on a private Compose network. Keep the local memory volume to retain saved obligations. The model sees the user's message and relevant obligation details. Exact live balances are inserted on the Mac. For a paired phone, try a text asking “¿Qué saldo me queda en ether?” and a voice note asking “¿Todavía tengo USDC disponible?”. An asset query retrieves holdings in that asset. Currency conversions require a separate quote. A movement requires a provider quote and the owner's authenticated approval.

## Enable spoken replies

Create a BuildSol key and add it to the private `.env` in the project root. Keep audio transcription enabled. For WhatsApp, set `GATEWAY_STT_PROVIDER=openai-direct` and fill in `OPENAI_TRANSCRIPTION_API_KEY`. Telegram uses the same OpenAI transcription key. [Create a BuildSol API key](https://www.buildsol.ai/api-keys)

```dotenv
GATEWAY_TTS_PROVIDER=sol
SOL_API_KEY=
SOL_VOICE_ID=
```

Paste the key after `SOL_API_KEY=`. Leaving `SOL_VOICE_ID` empty selects an adult female preset from Colombia. Set it to a matching preset ID if you want to keep a specific voice. [BuildSol voice catalog](https://www.buildsol.ai/docs#voice-catalogue)

Run `docker compose up -d --build payments hermes gateway` to apply the local changes. If you use Telegram too, run `docker compose --profile telegram up -d --build telegram`. Send **“¿Quién eres?”** as text or a voice note and look for a text reply. Try **“¿Quién eres? Respóndeme en voz.”** to hear a short answer. Ask for a breakdown when you need it. Approval links and other sensitive references use text, and text is the fallback if voice is unavailable. BuildSol retains the reply text it receives for synthesis in its History. [BuildSol text-to-speech](https://www.buildsol.ai/docs#text-to-speech)

For the separate staging bot, put `STAGING_GATEWAY_TTS_PROVIDER=sol`, `STAGING_SOL_API_KEY` and the optional `STAGING_SOL_VOICE_ID` in the private `.env.staging`. Keep `OPENAI_TRANSCRIPTION_API_KEY` in the shared private `.env`. Use the [staging launch command](../README.md#launch) to apply the settings.

## Switch the Meta callback

The test WhatsApp Business Account (WABA) currently routes this app's messages to the Mac through a callback override. An unpaired phone can send `saldo` and receive the pairing instructions. Continue with [phone pairing](#pair-your-phone-and-test-text-and-voice) to check the balance reply. The Meta app's default callback is a separate setting.

1. After editing `.env`, run `docker compose up -d --no-deps --wait gateway` and `docker compose exec -T gateway python -m gateway verify-meta`. Meta checks the phone ID, access token and app-secret proof. If the proof fails, copy **App secret** from the same app under **App settings → Basic → Show** and repeat. Run `python3 scripts/local_webhook.py` to get the verified **HTTPS URL including `/whatsapp/webhook`**. [Meta secure requests](https://developers.facebook.com/docs/graph-api/guides/secure-requests)
2. When the tunnel URL changes, an authorized WABA administrator updates the app's `/{WABA-ID}/subscribed_apps` subscription with `override_callback_uri` set to the new URL and `verify_token` set to the local verify token. Read the same edge and confirm the override on the row for this app. Under **Manage webhook fields**, keep the `messages` subscription on the WhatsApp Business Account object. [Meta WABA callback override](https://www.postman.com/meta/whatsapp-business-platform/request/l6a09ow/override-callback-url) · [Meta webhooks](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/overview/)
3. To change the **app-level default**, open **Meta → WhatsApp → Configuration → Webhooks**, set the Mac callback URL and enter the current `WHATSAPP_CLOUD_VERIFY_TOKEN` from the private `.env`. Select **Verify and save**, reload the page and check the saved URL. Meta applies this default to subscriptions without an override.
4. To return the test WABA to the app-level default, first verify that the default endpoint is available and can send replies. Subscribe the app to the same WABA again without override parameters. Confirm the subscription and send a fresh message from the test phone.

## Pair your phone and test text and voice

1. In Mac Terminal, issue an invitation for the phone you verified in Meta. Replace `YOUR_NUMBER` with the user's WhatsApp number including country code and digits only. This invitation belongs to the local gateway's SQLite volume.

   ```sh
   docker compose exec gateway python -m gateway link YOUR_NUMBER
   ```

2. In the WhatsApp chat with the Meta test sender, type `vincula CODE`, substituting the invitation from Terminal. It expires after ten minutes. From an already paired phone, continue directly to the balance check.
3. To read your own holdings, [authorize the belo connector](belo-local.md), then ask for your balance in your own words. For example, send **“¿Cómo ando de ether y bitcoin?”**. Without a current grant, Beli can explain how to connect.
4. With transcription enabled, hold the WhatsApp microphone and say **“saldo”**. The reply uses text by default. After [setting up spoken replies](#enable-spoken-replies), ask **“Dime mi saldo en una nota de voz”** to receive audio for an eligible reply.

If the phone receives no reply, check the verified recipient and token expiry in Meta, the app subscription to the test WABA, and the current tunnel URL. If `saldo` asks for pairing, use a fresh code from the local gateway. To unlink, send `desvincula` from the paired phone. [Meta test phone setup](https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started) · [WABA subscribed apps](https://developers.facebook.com/docs/graph-api/reference/whats-app-business-account/subscribed_apps/)
