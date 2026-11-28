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
| `GATEWAY_STT_PROVIDER` | Optional variable | `hermes` selects Hermes transcription. Set `sol` to use Sol for Colombian Spanish. |
| `GATEWAY_TTS_PROVIDER` | Optional variable | `sol` enables spoken replies to voice notes; `off` uses text replies. |
| `SOL_API_KEY` | Optional secret | Required if either voice provider is `sol`. |

## Deploy and register the webhook

1. Apply the project's API Gateway deploy-role update in the test account. Follow the AWS section of the [README](../README.md#plan-the-aws-foundation). AWS provides the HTTPS hostname and certificate.
2. In **Actions → Deploy AWS dev → Run workflow**, choose branch **main**, components **whatsapp** and leave **apply** cleared. Review the plan. Repeat with **apply** selected to deploy payments and the gateway. The workflow publishes images and initializes runtime secrets during preparation. [Deploy AWS dev](https://github.com/esteban-rj/30XBancaAgentica/actions/workflows/deploy-dev.yml)
3. Copy the actual **Owner sign-in** URL from the successful workflow and append `/whatsapp/webhook`. The full address has the form `https://<api-id>.execute-api.us-east-2.amazonaws.com/whatsapp/webhook`.
4. In **WhatsApp → Configuration → Webhooks**, enter that callback and the same **Verify token**. Select **Verify and save**. In **Manage webhook fields**, subscribe to **messages** on the **WhatsApp Business Account** object. If real incoming messages do not arrive, verify that this app is subscribed to this WABA with `GET /<WABA-ID>/subscribed_apps` in Meta's Graph API Explorer. An authorized business administrator can subscribe it with `POST /<WABA-ID>/subscribed_apps` using the correct app and WABA. [Meta webhooks](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/overview/) · [WABA subscribed apps](https://developers.facebook.com/docs/graph-api/reference/whats-app-business-account/subscribed_apps/)

## Pair your phone and try a payment

1. Open AWS CloudShell in **Ohio** under the test account with operator access to the gateway table. From a checkout of this project with Python and boto3, run the following, substituting the verified recipient's WhatsApp sender ID including country code, digits only.

   ```sh
   export AWS_DEFAULT_REGION=us-east-2
   export GATEWAY_TABLE=30x-banca-dev-gateway
   python3 -m gateway link YOUR_WHATSAPP_SENDER_ID
   ```

2. From that phone, message the Meta test sender with `vincula CODE` within ten minutes. Send `saldo` to check the linked synthetic wallet. An owner can revoke the binding with `python3 -m gateway disconnect`.
3. Send the voice note “Paga Internet, noventa y cinco mil pesos.” When prompted, type `paga Internet COP 95.000`. The gateway creates a proposal and returns its approval link.
4. Open the link on your phone. The authorized test-account owner retrieves `BANK_OWNER_SECRET` from **AWS Secrets Manager → 30x-banca-dev-payments-runtime → Retrieve secret value** and signs in on the HTTPS wallet page. Keep that key in the owner's password manager. Review the payee, amount, fee and remaining budget before choosing **Approve payment**. Use `estado OPERATION_ID` for the receipt.

## Refresh a temporary Meta token

The first deployment seeds **AWS Secrets Manager → 30x-banca-dev-gateway-runtime** from the GitHub values. For rotation, replace the expired `WHATSAPP_CLOUD_ACCESS_TOKEN` in that AWS secret, preserving the other keys. Update its GitHub dev secret as well and rerun the **whatsapp** workflow so ECS picks up the new secret version. Meta also supports system-user tokens for ongoing use. [Meta access tokens](https://developers.facebook.com/documentation/business-messaging/whatsapp/access-tokens)
