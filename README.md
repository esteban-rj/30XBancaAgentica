<a name="belocito"></a>
<a name="ana-de-belo"></a>

# Beli

**English** · [Español](README.es.md)

![Beli, a violet 3D assistant, with the belo and 30X logos](docs/media/beli-cover.webp)

**Give your money a plan, in one chat.** Tell Beli what you want to save, which bill is coming up, or what you expect to spend. Write or send a voice note on WhatsApp or Telegram. Add **“Reply by voice”** to hear a short answer in a Colombian voice when audio is enabled.

Built for the belo Agentic Banking challenge at the 30X Hackathon. [belo](https://www.belo.app/co) · [30X Hackathon](https://hackathon.30x.com/)

[Watch the Beli hackathon demo on YouTube (2:22)](https://youtube.com/shorts/OqWYzKN1Ehw)

## What you can ask Beli

The clips show English translations of simulated conversations with fictional accounts. Review every proposed movement before approving it.

### 1. Give every deposit a job

**“Turn on income alerts at 20%.”** Beli can alert you when a deposit arrives, calculate your share and help you choose a matching savings vault. Try a vault transfer with owner approval in the simulator.

**Coming next.** Put the share to work automatically and get alerts when there is a good time to move it.

![Beli calculates a share of a fictional deposit and asks which vault to use](docs/media/beli-chat-income-en.gif)

### 2. Get paid and plan for what's due

**“Create a payment request for 19 USDT.”** Practice creating a collection link and previewing an exchange. Tell Beli what you need to reserve for taxes and when rent or bills are due. Beli saves those obligations after you confirm them. For a real collection, Beli can guide you through belopay.

**Coming next.** Automatically set aside taxes and schedule fixed payments after collection.

![Beli helps a fictional business collect a payment, preview an exchange and plan a tax reserve](docs/media/beli-chat-collections-en.gif)

### 3. Catch a charge that stands out

**“What unusual charges did I have this month?”** Beli can flag an unusual expense and help you review the subscriptions and bills you expect. Try a card freeze with owner approval in the simulator.

**Coming next.** Pay recurring bills on schedule and pause a live card automatically when a charge needs a closer look.

![Beli flags an unusual expense, lists saved bills and prepares a simulated card freeze for review](docs/media/beli-chat-spending-en.gif)

### 4. Stay in control of what gets paid

**“Prepare a quote to pay a 12 USDT bill to Servicios Demo.”** Beli prepares a quote so you can check the amount and destination before a payment goes out. Try this with a fictional merchant.

**Coming next.** Set a spending limit and ask for approval when a purchase would exceed it.

![Beli prepares a fictional merchant payment and sends it for owner review](docs/media/beli-chat-budget-en.gif)

### 5. See next month coming

**“How much will we spend next month?”** Beli follows recent spending trends and gives you one estimate in US dollars across currencies. Ask for a specific currency to see the estimate in that currency.

![Beli forecasts next month's spending in US dollars from a fictional account](docs/media/beli-chat-forecast-en.gif)

### 6. Find the subscriptions you can drop

**“Which subscriptions could I drop to save money?”** Beli compares similar subscriptions you have saved and shows how much you could keep each billing cycle. Tell it which services you use to decide which one is worth keeping.

![Beli compares the price of two saved streaming subscriptions and shows the possible savings](docs/media/beli-chat-savings-en.gif)

### 7. See how your savings hold up against the dollar

**“How much has my savings vault earned? How did its currency move against the dollar?”** Ask for the rate or earnings your vault reports when your account shares that information. Check the movement of supported currencies against USD in the dashboard.

**Coming next.** See the return of each vault in dollars, including what it earned and how its currency moved.

![Beli explains what a savings vault reports and checks a currency against USD](docs/media/beli-chat-vaults-en.gif)

## Your money at a glance

Open the dashboard when you want to review the full picture. Browse transactions, recurring bills and unusual charges, and see how your currencies moved against USD over the past month. [Mobile preview](docs/media/account-overview-mobile.webp)

![Beli's account overview and spending insights for a fictional account](docs/media/account-overview.webp)

![A tour of Beli's dashboard showing a fictional account's transactions, obligations, anomalies and saved alerts](docs/media/account-dashboard.gif)

## Try Beli with fictional money

The staging bot gives you two fictional accounts and a year of sample charges for streaming, delivery, phone and household bills. Run through a conversation, review a quote or send **`/beli`** to meet the animated 3D mascot. Real-account actions depend on the permissions belo grants. [Product pitch](docs/submission.md) · [Detailed use cases](docs/ARCHITECTURE.md#use-case-flows)

## Launch

From the project directory on a Mac with Docker Compose, initialize the settings.

```sh
python3 scripts/environment.py production setup
python3 scripts/environment.py staging setup
```

1. Set `HERMES_OPENAI_API_KEY` in the private `.env`. Add `OPENAI_TRANSCRIPTION_API_KEY` for voice. Both environments use these settings. On this project's Colima installation, select Docker with `export DOCKER_CONTEXT=colima-banca`.
2. Set `STAGING_TELEGRAM_BOT_TOKEN` in `.env.staging` to the dedicated bot's token. The default username is `BelocitoSTGBot`. For another staging bot, set `STAGING_TELEGRAM_USERNAME` there too.
3. Run `python3 scripts/environment.py staging up`. Send `/start` to [Beli on Telegram](https://t.me/BelocitoSTGBot), run `python3 scripts/environment.py staging link YOUR_TELEGRAM_ID` using the ID it returns, and send the invitation in that private chat. To review the activity in your browser, open the [staging dashboard on your Mac](http://127.0.0.1:18080) and enter `STAGING_OWNER_SECRET` from `.env.staging` in **Owner access key**.
4. To hear short audio replies, follow the [voice setup](docs/whatsapp.md#enable-spoken-replies). Explore a year of sample charges with `python3 -m scripts.recurring_demo history`.
5. For your real account, configure the production channel credentials in `.env`, run `python3 scripts/environment.py production up` and authorize the Mac connector. [Production setup](docs/whatsapp.md) · [Telegram pairing](docs/telegram.md) · [Authorize belo](docs/belo-local.md) · [Owner dashboard](http://127.0.0.1:8080) · [Architecture and staging scenarios](docs/ARCHITECTURE.md)
