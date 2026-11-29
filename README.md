<img src="banking/static/belocito-3d.webp" alt="Beli, a 3D violet robot with a mint smile" width="120" height="120">

<a name="belocito"></a>
<a name="ana-de-belo"></a>

# Beli

**Your money, in your own words.** Send a message or a voice note. Ask what you have, remember what you owe, or choose how much of your next deposit to save. Beli replies in text. Say **“Respóndeme en voz”** with your question for a short answer in a Colombian voice when spoken replies are enabled.

![Beli's account overview with fictional transactions and spending insights](docs/media/account-overview.webp)

## Know what you can spend

Ask about your spending in Spanish or English, by text or voice. Beli gives a short answer and offers to break it down. When you leave the currency open, Beli gives you a total in US dollars using historical rates. Ask **“¿Cuánto gastaremos el próximo mes?”** for a combined estimate in US dollars that follows recent changes in your monthly spending. Name a currency to forecast expenses paid in that currency. The report names each category in the language you use. In the dashboard, choose **Español** or **English** to browse transactions, review obligations or see which purchases stand out. [Preview the dashboard on mobile](docs/media/account-overview-mobile.webp)

## See how your currencies moved

From **Overview**, select **Check currencies**. See which currencies in your belo wallet gained or lost value against the US dollar over the past month.

## Find room to save

Say **“Necesito ahorrar”** to compare similar subscriptions you have saved. If you use both services equally, Beli can tell you which one would save more to drop. Turn on deposit notices to set a share aside for a goal, and choose a savings vault if several match.

## Make your own money rules

Tell Beli “Let me know when I spend 15% more than last month.” Review your personal alerts and decide which ones to keep. When money arrives, ask how much you could convert. You review the amount and destination before approving a movement.

![A tour of the Beli dashboard using fictional accounts](docs/media/account-dashboard.gif)

## Try it with fictional money

The staging version of Beli gives you two fictional accounts in a separate Telegram bot. Move money between them, create a travel vault, receive an income alert and practice exchanging part of a deposit. In the real account, the operations available to you depend on what belo grants. Currency research and chart links are available in both environments.

Open **Obligations** to see streaming, delivery, phone and household bills for the fictional account. Find their named charges in **Transactions** for the twelve previous months and the current month. Use the fictional household's full year to see how Beli estimates the next charge. Send **`/beli`** in your paired Telegram chat to meet the 3D mascot.

![Beli's animated purple robot face](gateway/belocito.gif)

## Launch

From the project directory on a Mac with Docker Compose, initialize the settings.

```sh
python3 scripts/environment.py production setup
python3 scripts/environment.py staging setup
```

1. Set `HERMES_OPENAI_API_KEY` in the private `.env`. Add `OPENAI_TRANSCRIPTION_API_KEY` for voice. Both environments use these settings. On this project's Colima installation, select Docker with `export DOCKER_CONTEXT=colima-banca`.
2. Set `STAGING_TELEGRAM_BOT_TOKEN` in `.env.staging` to the dedicated bot's token. The default username is `BelocitoSTGBot`. For another staging bot, set `STAGING_TELEGRAM_USERNAME` there too.
3. Run `python3 scripts/environment.py staging up`. Open the [staging dashboard on your Mac](http://127.0.0.1:18080) and enter `STAGING_OWNER_SECRET` from `.env.staging` in **Owner access key**. To use Telegram, send `/start` to [Beli on Telegram](https://t.me/BelocitoSTGBot), run `python3 scripts/environment.py staging link YOUR_TELEGRAM_ID` using the ID it returns, and send the invitation in that private chat.
4. To hear short audio replies, follow the [voice setup](docs/whatsapp.md#enable-spoken-replies). Explore a year of sample charges with `python3 -m scripts.recurring_demo history`.
5. For your real account, configure the production channel credentials in `.env`, run `python3 scripts/environment.py production up` and authorize the Mac connector. [Production setup](docs/whatsapp.md) · [Telegram pairing](docs/telegram.md) · [Authorize belo](docs/belo-local.md) · [Owner dashboard](http://127.0.0.1:8080) · [Architecture and staging scenarios](docs/ARCHITECTURE.md)
