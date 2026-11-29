<a name="connect-belocito-to-telegram"></a>
<a name="connect-ana-de-belo-to-telegram"></a>

# Connect Beli to Telegram

The optional Telegram service runs on the Mac alongside the WhatsApp gateway. It polls the Telegram Bot API over outbound HTTPS and needs no public listener or Telegram webhook. [Telegram Bot API](https://core.telegram.org/bots/api#getupdates)

## Create a bot and start the service

1. In Telegram, open [@BotFather](https://t.me/BotFather), send `/newbot` and choose a name and username. Copy the token into `TELEGRAM_BOT_TOKEN` in the project's private `.env` on the Mac. [Telegram bot setup](https://core.telegram.org/bots/features#creating-a-new-bot)
2. From the checkout on the Mac, select the Docker context running Beli and start the service. For the project's isolated Colima profile, run the commands below. With Docker Desktop, omit the `export` line.

   ```sh
   export DOCKER_CONTEXT=colima-banca
   docker compose --profile telegram up -d --build telegram
   docker compose --profile telegram ps telegram
   ```

3. Keep the Mac awake and Docker running while using the bot. For voice notes, set `OPENAI_TRANSCRIPTION_API_KEY` to a key authorized for audio transcription. Enable BuildSol to request spoken replies. [Enable spoken replies](whatsapp.md#enable-spoken-replies)

## Pair your private chat

First [pair the owner's WhatsApp number](whatsapp.md#pair-your-phone-and-test-text-and-voice). To read balances, [authorize the belo connector](belo-local.md#authorize-the-connector-on-your-mac) before pairing Telegram. Pair Telegram again when you replace the linked connector authorization.

1. Open your new bot in Telegram and send `/start` in its private chat. The bot replies with your numeric Telegram user ID.
2. In Mac Terminal, replace `USER_ID` with that number and run:

   ```sh
   docker compose exec telegram python -m gateway.telegram link USER_ID
   ```

3. Copy the full `/start CODE` command printed in Terminal and send it in the same private chat. The code expires in ten minutes. Your Telegram pairing uses the same Beli profile as the linked WhatsApp number. Saved obligations are shared, and each chat keeps its own recent conversation.

## Check text, voice and balance

1. Send **“¿Quién eres?”** and look for Beli's text reply.
2. Send a voice note asking **“¿Quién eres?”** and look for text. With spoken replies enabled, add **“Respóndeme en voz”** to a text message or voice note to hear a short audio reply.
3. Send **`/beli`** to see the animated 3D mascot.
4. With the current belo connector authorized, ask **“¿Qué saldo tengo en USDC?”** in the bot's private chat. Compare the answer with the same account in the belo app. The Telegram service uses the existing belo grant in the Mac connector. [Authorize the connector](belo-local.md#authorize-the-connector-on-your-mac)

For transfers, swaps or Pix, open the quote review link in a browser on the Mac and sign in to the owner page. The owner reviews and approves the exact provider quote there.

Telegram stores bot conversations as cloud chats. Messages such as balance replies can remain in the Telegram chat history. [Telegram privacy policy](https://telegram.org/privacy#3-3-1-cloud-chats)

## Authorize belo from the Mac when WhatsApp delivery is unavailable

With the owner's Telegram chat already paired, run this command from the project directory in Mac Terminal. Use the Docker context running Beli and make sure the current Telegram service is running. If an older connector occupies port 8765, finish any open quote reviews and stop that connector in its own Terminal before continuing.

```sh
python3 -m scripts.connect_telegram_belo
```

The default requests `account:read` for balances. To request the same 17 published permissions as the expanded WhatsApp connector, add `--expanded`.

```sh
python3 -m scripts.connect_telegram_belo --expanded
```

Sign in to the intended belo account in the browser on the Mac and review the permissions during consent. The connector reuses the saved public client ID or registers a public loopback client when needed. After belo verifies the grant, Terminal shows the granted permissions, any permissions belo withheld, the number of compatible chat tools, and a new ten-minute invitation. Send it to the same private Telegram bot chat and leave Terminal open while you use the connector. The active grant and the provider catalog determine which operations the bot can offer. Review and approve transfer, swap, and Pix quotes on the authenticated owner page on the Mac. [Expanded capabilities and approvals](belo-local.md#expanded-belo-permissions)

## Receive deposit notices

With the expanded belo grant active, send **“activa avisos de ingresos”** in the paired Telegram chat to receive deposit notices there. Add **“al 20%”** to choose the share Beli offers to calculate. The most recent opt-in selects the chat that receives notices. The Mac and connector must stay online for deposit checks. Telegram can receive the opted-in notices beyond the WhatsApp service window.

The notice asks about setting money aside in a savings vault. Reply **“sí”** to calculate the configured share once Beli verifies the deposit, or send a percentage such as **“20%”**. When multiple vaults match the deposit currency, choose one by name or number. Open the vault in belo to confirm the deposit. In staging, you can request a simulated funding quote and review it on the Mac. To stop the notices, send **“desactiva avisos de ingresos”**.

## Unlink Telegram

Run this command on the Mac to revoke the Telegram pairing.

```sh
docker compose exec telegram python -m gateway.telegram unlink
```

The linked WhatsApp number, saved obligations and running belo grant stay available. To stop the Telegram service as well, run `docker compose --profile telegram stop telegram`.
