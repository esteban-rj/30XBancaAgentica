<a name="belocito-architecture"></a>
<a name="ana-de-belo-architecture"></a>

# Beli architecture

**Beli** uses a linked belo account on WhatsApp or Telegram. In staging, Beli uses its own Telegram bot, Hermes service and fictional provider on the same Mac. Its [SOUL](../gateway/SOUL.md) defines how it explains balances, remembers obligations and helps the owner plan.

[Architecture diagram](#architecture-diagram) · [Use case flows](#use-case-flows) · [Integration tests](#integration-tests) · [Fixes](#fixes) · [Agent guidelines](../AGENTS.md) · [WhatsApp setup](whatsapp.md) · [Telegram setup](telegram.md) · [Connect your belo account](belo-local.md) · [Pitch](submission.md)

| Status | Scope |
| --- | --- |
| 🟢 DONE | The Mac pairs WhatsApp, interprets text and voice with Hermes, and delivers live belo balances. Spending requires an authenticated owner decision on a provider quote. |
| 🟢 DONE | Synthetic Telegram checks cover private pairing, text, voice, chat isolation and opted-in deposit notices. |
| 🟢 DONE | The paired Telegram bot answers text and voice requests and delivers balances from the live belo connector in the owner's private chat. |
| 🟢 DONE | Expanded authorization requests all 17 scopes published by belo. The connector reports the scopes granted to the account and the number of compatible chat tools. |
| 🟠 PENDING | Enable real vault funding and withdrawal once belo grants write access and exposes a compatible operation for owner approval. |
| 🟠 PENDING | Verify the Meta app-level default callback on the Mac. |
| 🟠 PENDING | Compare the Telegram balance with the owner's belo app and verify an opted-in notice for a settled deposit. |

<a name="run-belocito-on-your-mac"></a>
<a name="run-ana-de-belo-on-your-mac"></a>

## Run Beli on your Mac

Docker Compose on the Mac runs the payments service, WhatsApp gateway and Beli on Hermes. Start Docker on the Mac, open Terminal in this checkout and use the [local setup instructions](whatsapp.md). To read a personal balance, also [authorize the belo connector](belo-local.md). Keep the Mac awake while receiving WhatsApp messages.

Use the optional Compose profile to add a private Telegram chat alongside WhatsApp. The Telegram service polls the Bot API from the Mac and uses the same profile and running belo connector. [Telegram setup and pairing](telegram.md)

For a transfer, swap or Pix quote, open the review link on the Mac and sign in with the owner key from the private `.env`. The owner service stores its decision in SQLite. The connector submits only the reviewed quote.

### Select an environment

| | Production | Staging |
| --- | --- | --- |
| Chat and provider | Paired WhatsApp or Telegram, real OAuth grant | Dedicated Telegram bot, synthetic account Luna with Sol as counterparty |
| Owner page | `http://127.0.0.1:8080`, `BANK_OWNER_SECRET` | `http://127.0.0.1:18080`, `STAGING_OWNER_SECRET` |
| Compose project | `banca-30x-local` | `banca-30x-staging` |
| Private settings | `.env` | `.env.staging` for bot and simulator credentials, shared model settings from `.env` |
| Persistent state | Production wallet decisions, binding, memory and analytics volumes | Separate decisions, binding, memory, analytics, simulator ledger and sockets |

Run `python3 scripts/environment.py ENV setup`, configure credentials, then use `up`, `status` or `stop` with the same environment. On this Mac use `export DOCKER_CONTEXT=colima-banca`. The two environments can run together. Each Hermes instance uses the same configured model (default `gpt-6.1-terra`). The OpenAI voice adapter uses `gpt-transcribe`. In staging the provider has an internal network and the gateway uses Telegram long polling. It has no public webhook or real belo OAuth flow. The stage bot checks its Telegram username at startup. [Launch instructions](../README.md#launch)

## Hermes operating contract

The paired private chat selects one owner and one environment. In production, use only the tools returned by the real belo grant. Use Beli as your conversational name. Keep environment labels out of ordinary chat replies, including greetings, capabilities, balances and quotes. When the person asks whether this is staging or involves real money, answer directly from the active environment. Preserve account names, identifiers and links exactly as supplied. Use a vault preview when it is offered. Otherwise use the vault guide. Money can move only after an authenticated owner approves the specific proposal. Use the installed market reference for currency research. Use the owner's personal analytics tools for spending comparisons and anomalies. Save a spending alert only when the person requests one. A saved alert authorizes a notification, never a payment. Answer in the user's language.

## Architecture diagram

```mermaid
flowchart TB
    phone["Paired WhatsApp number"] <-->|"Messages and replies"| meta["Meta WhatsApp Cloud API"]
    tgchat["Paired Telegram private chat"] <-->|"Messages and replies"| tgapi["Telegram Bot API"]
    owner["Browser on the Mac"]
    subgraph mac["Mac · Docker Compose"]
        tunnel["Outbound HTTPS tunnel"] --> guard["Webhook route filter"]
        guard -->|"GET or POST /whatsapp/webhook"| gw["WhatsApp gateway"]
        gw <-->|"Chat request, reply or consented deposit check"| hermes["Beli · Hermes"]
        tg["Optional Telegram gateway"] <-->|"Chat request, reply or consented deposit check"| hermes
        hermes <-->|"Up to six exchanges from the past 30 minutes"| recent["Conversation in RAM"]
        hermes <-->|"Obligations, optional usage and deposit alerts"| memory[("SQLite · personal memory")]
        pay["Authenticated owner UI"]
        pay --> decisions[("SQLite · belo approval decisions")]
        gw --> binding[("SQLite · channel pairing and delivery state")]
        tg --> binding
        hermes <-->|"Scoped reads and quote requests over private socket"| con["belo connector"]
        pay -->|"Owner-approved decision over separate private socket"| con
    end
    hermes -->|"Requested or accepted market lookup"| fx["Frankfurter · daily reference rates"]
    pay -->|"USD and trailing month on request"| fx
    pay -->|"Read currency codes from linked balances"| con
    phone -.->|"Optional chart viewed by the user"| tv["TradingView"]
    meta -->|"Verify callback or deliver signed event"| tunnel
    gw -->|"Reply via Graph API"| meta
    tg <-->|"Outbound long polling and replies"| tgapi
    owner -->|"Loopback owner sign-in"| pay
    owner -->|"Loopback OAuth callback"| con
    con <-->|"PKCE consent, granted scopes and MCP tool discovery"| belo["belo OAuth and MCP"]
    gw -.->|"Optional voice transcription"| openai["OpenAI Transcriptions API"]
    tg -.->|"Optional voice transcription"| openai
    gw -.->|"Optional spoken replies"| solVoice["BuildSol · voice synthesis"]
    tg -.->|"Optional spoken replies"| solVoice
    hermes <-->|"Interpret the message, select a tool and choose assets"| model["OpenAI · GPT-6.1 Terra"]
```

| Boundary | Behavior |
| --- | --- |
| Public webhook | The tunnel exposes the exact webhook path. Meta verifies it with a challenge. The gateway authenticates deliveries with the Meta app secret before processing sender commands. |
| Mac owner | The browser opens the owner UI on loopback. The local owner key opens an HttpOnly session. Owner actions require its CSRF token. |
| Owner approval | The owner service checks the phone binding and exact provider quote, then records an authenticated decision. |
| WhatsApp and voice | The gateway checks the phone binding before downloading a voice note. Text is the default for typed and transcribed requests. With synthesis configured, the gateway sends eligible replies as audio when the person asks for it. Approval links use text. |
| Telegram and voice | The gateway checks the paired private chat and current owner binding. It uses the same text default and spoken reply opt-in as WhatsApp, and returns the 3D mascot for `/beli`. Staging configures its speech key separately. |
| Dashboard currency performance | The signed-in owner's request reads only positive balance currency codes over the owner socket. The outbound rate request contains USD and dates. The owner service checks the binding again before returning the comparison. |
| Hermes | Hermes loads the SOUL and offers Terra the tools available for the paired user. Terra writes the reply. Hermes inserts verified balance values on the Mac. User messages, transcripts and relevant obligation details can reach OpenAI. |
| belo | OAuth returns to Mac loopback. In an expanded session, the connector keeps the grant in memory and maps the granted scopes to validated account reads and quotes for Hermes. The separate loopback owner UI checks the current phone binding, safeguards the reviewed quote and submits approved movements. |

### Local storage

**SQLite stores each service’s state on the Mac.** The gateway volume holds channel pairings, delivery receipts and the Telegram polling position. The memory volume holds obligations, opt-in usage counters and deposit alert preferences. The owner volume retains authenticated quote decisions in `belo-decisions.sqlite3`. Compose reuses the volume named `wallet` so existing approval decisions stay available after upgrading. The running connector keeps the OAuth grant in memory.

### Environment and data flow

```mermaid
flowchart LR
    subgraph production["Production"]
        Pc["WhatsApp / Telegram"] <--> Pg["Paired gateway"] <--> Ph["Hermes · Beli"]
        Ph <--> Pgrant["Private connector"] <--> Pm["Real belo OAuth + MCP"]
        Po["Owner on :8080"] -->|Reviewed decision| Pgrant
        Pworker["History worker"] -->|Scoped reads| Pgrant
        Pworker --> Pdb[("Production analytics")]
        Po --> Pdb
        Ph <--> Pdb
    end
    subgraph staging["Staging"]
        Sc["Telegram · Beli"] <--> Sg["Paired gateway"] <--> Sh["Hermes · Beli"]
        Sh <-->|Tools and previews| Sim["Simulated belo provider"]
        So["Owner dashboard on 127.0.0.1:18080"] -->|Reviewed decision over the approval socket| Sim
        Sim <--> Ledger[("Luna and Sol ledger")]
        Fixtures["Isolated MCP clients"] <-->|Internal HTTP JSON-RPC| Sim
        Sw["History worker"] -->|Scoped reads| Sim
        Sw --> Sdb[("Staging analytics")]
        So --> Sdb
        Sh <--> Sdb
    end
    Sh <--> Ter["Configured model"]
    Ph <--> Ter
    Ph --> Mkt["Official FX rates and TradingView chart links"]
    Sh --> Mkt
    So -->|"Public USD reference rates"| Mkt
```

Both providers expose the same scoped tool-discovery, read and preview contract to Hermes over the private grant socket. The simulator also serves MCP JSON-RPC at `http://provider:8094/mcp` inside the staging network. Each fictional account has its own bearer credential. Initialize the session, list its tools, then call a tool with its advertised input schema. Pass `_meta.idempotencyKey` when requesting a mutation. The two accounts can receive arbitrary supported currency codes. The local authenticated owner service alone can approve a debit. Staging quotes use deterministic fixture exchange rates. The shared market tool uses dated Frankfurter reference rates and links to TradingView charts. An authenticated TradingView MCP is outside the current deployment.

The simulator covers the 17 published permission families with representative balance, history, contact, deposit, network, quote, payment, Pix, card, vault and end-user operations. The simulator publishes the staging scope and synthetic flag on every descriptor. Production discovers its actual provider catalog at authorization. A fictional collection link can be paid once by the other account after owner approval. It expires after 24 hours. Production collection links still require the real merchant service.

## Use case flows

The product walkthroughs in [English](../README.md#what-you-can-ask-beli) and [Spanish](../README.es.md#qué-puedes-pedirle-a-beli) present the same synthetic chat scenarios, localized media and planned next steps. The cases below describe the available tools and where owner approval applies.

### How Hermes and the Python gateway handle a message

The gateway authenticates Meta and checks the phone pairing. Hermes sends the message or transcript, recent context and available tools to Terra. Terra interprets the request and chooses whether to answer, ask for clarification or use a tool. The Mac verifies the tool, grant and arguments before reading an account. Local memory changes require explicit consent. Only the authenticated owner can approve a movement.

```mermaid
sequenceDiagram
    participant W as WhatsApp
    participant G as Python gateway
    participant H as Beli on Hermes
    participant T as OpenAI Terra
    participant C as Local belo connector
    participant M as Local memory
    W->>G: Signed text or voice message
    opt Voice note
        G->>G: Obtain transcript via OpenAI gpt-transcribe
    end
    G->>H: Text and private turn scope
    H->>H: Load recent exchanges for this pairing and account session
    opt Linked account with a current grant
        H->>C: Discover available capabilities
        C-->>H: Validated catalog for this grant
    end
    H->>T: SOUL, recent context, current request and scoped tools
    alt Identity or general help
        T-->>H: Compose a conversational answer
    else Real balance
        T-->>H: Select balance tool and requested assets or full portfolio
        H->>C: Call the authenticated balance tool
        C-->>H: Authoritative amounts from belo
        H->>T: Result status and display marker
        T-->>H: Compose the answer around the marker
        H->>H: Insert exact reported amount
    else Obligations and planning
        T-->>H: Select relevant memory tool
        alt Save request needs confirmation
            H-->>G: Preview validated terms and ask for yes or no
            G-->>W: Show the draft
            W->>G: Natural confirmation or rejection by text or voice
            G->>H: Decision from the same paired session
            alt Yes
                H->>M: Save the confirmed obligation
                M-->>H: Saved record
            else No
                H->>H: Discard the draft
            else Unclear or conditional
                H->>H: Keep the draft available for clarification
            end
        else Read or apply an explicit change
            H->>M: Read saved facts or apply the authorized change
            M-->>H: Profile-scoped result
            H->>T: Relevant tool results
            T-->>H: Explain next steps
        end
    else Operation preview
        T-->>H: Select a granted preview with exact terms
        H->>C: Prepare quote
        C-->>H: Quote and pending reference
    end
    H-->>G: Final answer
    G-->>W: Deliver text or requested eligible audio
```

### Read your belo balance from WhatsApp

Authorize `account:read` on the Mac and send the connector's pairing command from the linked phone. Beli verifies the provider's tool catalog for that grant. Ask **“¿Cómo ando de ether y bitcoin?”** by text or voice. Terra resolves the names and requests those assets in one read. The Mac inserts the exact values returned by belo into the reply. An unreported asset is identified separately from a reported zero. [Mac setup and verification](belo-local.md)

<a name="use-belocito-in-a-telegram-private-chat"></a>
<a name="use-ana-de-belo-in-a-telegram-private-chat"></a>

### Use Beli in a Telegram private chat

Pair your Telegram account from Mac Terminal and complete the invitation in the bot's private chat. With the belo connector authorized, ask **“¿Qué saldo tengo en USDC?”** by text or voice. Beli uses the same saved obligations and linked belo account as WhatsApp. Recent conversation context stays scoped to each chat. Review any payment quote in a browser on the Mac. [Telegram setup and verification](telegram.md)

### Use the expanded belo grant

Beli can list and inspect savings vaults when the grant includes vault reads. For deposits into a vault or withdrawals from one, the chat directs the owner to the vault in the belo app. Voice and text share the same recent context within the paired chat. Hermes keeps the vault topic and the guidance in memory for follow-ups and excludes the vault name and amount from that summary. [Managing savings vaults in belo](https://help.belo.app/es/articles/15588575-mis-alcancias)

On the Mac, run `python3 -m scripts.connect_telegram_belo --expanded` for an already paired Telegram chat. The WhatsApp connector also accepts `--expanded`. Both request the 17 scopes in belo’s published catalog. Terminal shows the granted scopes, any missing scopes and the number of tools available in chat. Depending on the grant and live MCP catalog, either paired chat can ask about balances, deposit addresses, transaction history and status, contacts, vaults, Pix recipient details and prices, and transfer networks. To request a transfer, swap or Pix quote, specify its terms. The owner reviews the resulting quote on the Mac before any debit. [Telegram setup](telegram.md) · [Permissions and approval steps](belo-local.md#expanded-belo-permissions)

```mermaid
sequenceDiagram
    participant W as Paired WhatsApp
    participant H as Beli on Hermes
    participant C as Local connector
    participant B as belo MCP
    participant O as Mac owner UI
    C->>B: Request expanded consent on Mac loopback
    B-->>C: Granted scopes and authenticated tool catalog
    W->>H: Request a quote by text or voice
    H->>C: Validate and request a preview
    C->>B: Preview the exact operation
    B-->>C: Terms, expiry and transaction ID
    C-->>W: Quote and local review link via gateway
    O->>C: Load the quote for the current binding
    alt Owner signs in, reviews and approves before expiry
        O->>O: Record the one-shot decision in SQLite
        O->>C: Submit the approval through the private socket
        C->>B: Confirm the original transaction once
        B-->>O: Status or separate approval in belo
    else Owner rejects or quote expires
        O->>O: Close the review
    end
```

### Remember obligations and plan

Try **“Recuerda mi arriendo de COP 800000 cada mes”**, then **“¿Qué me recomiendas para mis próximas obligaciones?”**. Beli can read the facts you saved, explain which payments to prepare for and identify missing dates. To inspect or erase them, ask **“¿Qué obligaciones guardaste?”** or **“Borra mi memoria”**. Usage learning is optional. Ask **“Activa el aprendizaje de mis patrones de uso”** to enable aggregate counts, then **“¿Qué patrones de uso observas?”**. Observed queries and user-declared obligations are separate from bank transaction history. The direct balance permission does not supply a statement of past spending.

For a request such as **“¿Me puedes registrar mi factura de energía por COP 72000 cada mes?”**, review the draft and reply in your own words. **“Sí, está bien”** saves it and **“Mejor no, descártala”** discards it. You can type or say your decision in the same chat. An ambiguous reply keeps the draft available for clarification. An unrelated follow-up closes it. Drafts expire after 30 minutes or when Hermes restarts. Confirmed obligations are saved in local SQLite.

### Follow up in the same chat

After a text or voice note, you can refer to something you just discussed. For example, say **“Estoy comparando los planes Cedro y Olivo”**, then ask **“¿Cómo se llamaba el segundo?”**. Hermes can send Terra up to six recent exchanges from the same linked session. Each exchange expires after 30 minutes. Hermes keeps the window in RAM and starts fresh after a restart or a change in account binding. It has no WhatsApp history to import when the window starts.

For a balance follow-up such as **“¿Y en ETH?”**, Hermes can remember the subject and fetch the current amount from belo. Exact balances returned by belo stay out of the conversation window. Saving or deleting an obligation requires an explicit instruction in the current message.

The gateway passes the current text or voice transcript to Hermes after screening it for credentials and private references. For later turns, Hermes summarizes exchanges that contain private details, including some amounts written or dictated by the user. For a vault movement, it retains the topic and its app instructions so a follow-up can refer to the request without resending its amount or vault name.

Send **“Olvida esta conversación”** to clear the window. Obligations you explicitly saved remain in local SQLite. **“Borra mi memoria”** clears both kinds of memory.

### Shared flow — identity and approval

The WhatsApp gateway verifies the Meta signature and checks the phone pairing. The optional Telegram gateway checks the sender against its paired private chat and uses the same current owner binding. Chat can request a quote. The Mac owner page verifies the binding again and shows the exact terms for approval.

### UC-01 · Pay a bill within budget

🟠 PENDING · Automatic bill settlement with a category budget. The current account tools can prepare transfers or Pix quotes with explicit terms and owner review.

### UC-02 · Save a share of income

With an expanded grant, send **“activa avisos de ingresos al 10%”** (or omit the percentage) in the paired chat where you want the notices. While the Mac and updated connector are online, the gateway checks about every two minutes. WhatsApp checks run inside its 24-hour service window, and the optional Telegram gateway can keep checking without that cutoff. A deposit question can also appear in an eligible reply. Send **“desactiva avisos de ingresos”** to stop. After a notice, reply **“sí”** to calculate the configured share, or send **“20%”** to use a different percentage. Beli rechecks the settled deposit and calculates the share in the deposit currency. The connector lists matching savings vaults when the grant allows it. If several match, choose one by name or number. [Telegram deposit notices](telegram.md#receive-deposit-notices)

```mermaid
flowchart LR
    A["Owner opts in"] --> B["Start at opt-in time"]
    B --> C["Poll linked deposits for the opted-in chat"]
    C --> D{"New successful deposit?"}
    D -->|Yes| E["Claim deposit once and ask about setting money aside"]
    E --> F["Recheck deposit and calculate the requested share"]
    F --> I["Offer matching vaults when available"]
    I --> J["Owner chooses a vault when there are several"]
    J -->|Staging quote requested| G["Prepare the simulated vault quote"]
    G --> H["Owner reviews exact terms on the Mac"]
    J -->|Real account| K["Owner confirms the vault deposit in belo"]
```

🟠 PENDING · Delivery after the 24-hour WhatsApp service window closes requires a suitable approved template. Open the chat again to resume checks. Funding a vault requires a provider write capability.

### UC-03 · Collect income and review an exchange

🟠 PENDING · Automatic belopay collection links. For the manual flow, ask Beli **how to create a belopay collection link**. It guides the owner to **belopay → Collect** in the mobile app. Enter the amount, currency and accepted methods, then share the link issued by belo. belopay documents a 24-hour lifetime. The personal connector catalog has no collection-link tool. [belopay collection guide](https://help.belo.app/en/articles/8441336-belopay-how-to-charge-your-customers-in-pesos-reais-or-cryptocurrencies)

Ask **“¿Cuál es la tasa de ARS/COP?”** or **“¿Cómo cambió USD/COP este mes?”**. Beli answers a specific request directly with the published rate or change, observation dates and source. When Beli suggests checking the market during an exchange discussion, it asks first. For crypto it offers an official TradingView chart that the user opens. A belo swap quote requires a separate request. [Market data and supported sources](market-data.md)

```mermaid
flowchart LR
    A["User asks for a rate or historical change"] --> D{"Covered by daily rates?"}
    S["Beli suggests checking the market"] --> B["Ask whether to check"]
    B -->|Decline| C["End lookup"]
    B -->|Accept| D
    D -->|Yes| E["Show dated rate or change"]
    D -->|No| F["Open TradingView chart on the phone"]
```

### UC-04 · Review recurring charges

Beli stores obligations the owner explicitly confirms. Say **“Necesito ahorrar”** to review overlapping saved video or music subscriptions. If their costs are comparable, Beli can recommend which one to drop given equal usage and state the expected savings per billing period.

Staging initializes sample monthly obligations once per fictional owner, preserving previously saved items. The simulator records matching streaming, delivery, cellular and household payments as synthetic statement history. Generate the same twelve complete months of Luna’s bills and linked payments with `python3 -m scripts.recurring_demo history`. Use `forecast` to estimate each next posting and `backtest` to evaluate prior estimates on later months. The forecast uses four or more consecutive monthly charges per merchant and currency. A calendar day rule handles shorter months. The amount is estimated from the last charge or a recent median, selected using earlier predictions.

🟠 PENDING · Forecasts from live activity, automatic matching, live card freezing and scheduled renewal notices.

### UC-05 · Practice a transfer or vault movement

In the staging chat, ask “¿Cuánto USDT tengo?” and request a transfer to `@sol`. Chat uses ordinary account terminology. The local owner page identifies the environment when you review a quote. For a vault, ask to create a named USDT vault, then fund it or withdraw from it. Hermes asks the simulator for a preview. Open the staging owner page on the Mac and review the terms. Approval settles the quoted movement in SQLite. Rejection or expiry releases the reservation. The counterparty can inspect its own matching receipt through its simulated MCP session. To test the other side in chat, run `python3 scripts/environment.py staging account sol` and pair Telegram again using the launch instructions. Switch back with `staging account luna`. Each account retains its own dashboard and saved preferences. Changing account revokes the prior chat pairing.

### UC-06 · Discover a new deposit

In staging, send **“Activa avisos de ingresos al 20%”** and then **“Simula un depósito de 100 USDT”**. The gateway checks the current binding and polls the provider for newly settled deposits. It delivers an opted-in prompt to the paired chat. A “sí” calculates the suggested share. The owner can choose a matching savings vault as the destination when several are available. A separate request prepares a vault funding or exchange quote. Both movements require authenticated owner approval. Transfers and daily fixture allowances are recorded separately from deposit events.

### UC-07 · Explore spending and teach a personal alert

Monthly spending answers lead with the requested total or comparison and offer a breakdown. The follow-up reads the same period and category in the active private chat. Subscription comparisons use settled charges classified as subscriptions.

When no original currency is specified, weekly and monthly summaries use USD. The local report converts settled expenses using historical reference rates for the date of each movement. The requests to rate providers contain asset codes and dates. Fiat uses Frankfurter rates and supported crypto uses Kraken daily closes. Multi-month fiat history is fetched in bounded date ranges so that each provider response fits the response limit. The summary reports unavailable currencies when a full conversion is unavailable. Explicit original-currency requests retain that denomination. Alerts stay scoped to their saved rules. [Frankfurter](https://frankfurter.dev/) · [Kraken daily prices](https://docs.kraken.com/api-reference/market-data/get-ohlc-data)

Ask **“¿Cuánto gastaremos el próximo mes?”** for a forecast in USD. Beli converts settled expenses at their historical rates and sums all currencies for each recent complete month. Holt's damped trend method forecasts the next calendar month using up to six complete months, with at least three required. The model uses fixed level, trend and damping factors of 0.60, 0.30 and 0.90. It projects two steps beyond the last complete month because the current month is in progress. If older exchange rates are unavailable, it uses the latest consecutive months with complete rates. When the person names a currency, the forecast uses settled expenses paid in that currency. Bills and recurring charges count in the monthly totals. Beli explains when transaction history or validated rates are insufficient for the estimate. The separate recurring-charge demo forecasts timing and amounts by merchant.

Monthly spending and anomaly reports use the reply language selected by Hermes for the current message or transcript. The chat and dashboard share Spanish and English category labels. The ledger groups movements by stable category codes and keeps each amount in its original currency.

The worker imports dated, settled activity into a separate SQLite database. A profile and its current provider binding select the history. The production worker initially requests the current month and six preceding months. In staging it imports the current month and twelve preceding months, including a one-time expansion for existing stage histories. Imports resume partially completed pages and overlap windows for late transactions. The production worker uses the expanded connector’s authorized transaction-history capability. After the first upgrade, restart the Mac connector and renew its authorization so the worker can use the history socket operation. The staging ledger generates daily fictional purchases against a separate prepaid card with a monthly allowance. A UTC watermark fills missed days once after a restart. Named recurring charges populate the synthetic statement and leave wallet balances available for approval demonstrations.

With a completed recent synthetic import, the staging chat can compare spending over the same elapsed part of two weeks in Bogotá. Spoken summaries report the direction and an approximate whole percentage, or say the change was less than one percent. On request, Beli can break out the result by original currency. Both weeks need comparable coverage. Live weekly spending remains pending verified history.

The monthly report compares the selected calendar month with the whole previous month in each original currency. The current month is month-to-date. Vault movements and swaps are excluded from spending. An outgoing transaction to an external destination can count as spending when its receipt does not identify the destination as another account of the same owner. With a zero previous total or missing prior history, the percentage is unavailable. An expense is unusual when it exceeds its category and currency's mean plus two population standard deviations across the preceding three months, using at least three observations. The earliest imported months can have a shorter baseline.

Ask **“Avísame si gasto un 15% más que el mes pasado”**, **“Avísame de gastos inusuales en USDT”** or **“Avísame si me llega un depósito mayor a 200 USDC”**. Hermes proposes a typed notification rule. Confirm or decline it by text or voice. The local service stores confirmed rules with the current account and delivery channel. The monthly threshold fires once per rule, currency and month. Income and unusual-expense rules deduplicate by movement. Review your rules in chat or the dashboard, and ask to remove one at any time. Skills can send notifications. Every money movement requires its own owner approval.

### UC-08 · Review the private dashboard

The application has one dashboard implementation in `banking/static/index.html`, with its existing scripts and styles. Both runtime environments serve that implementation at `/` on their configured loopback port. The Docker dashboard on port 18080 is the reference for design and verification. Add features to its existing views. Keep quote approval on `/belo/approve/<id>`. The project check enforces one dashboard template and one route for it.

Open the [staging dashboard](http://127.0.0.1:18080) on the Mac and enter `STAGING_OWNER_SECRET` from `.env.staging`. Docker publishes the owner service on loopback through its own bridge. The dashboard reads the paired owner's local reports. Overview shows the account summary. Transactions shows recent movements by direction or currency and includes merchant names for the synthetic recurring charges. Staging defaults to all original currencies in that view. Anomalies shows expenses that differ from past spending. Month and currency apply to those activity views. Obligations and Saved skills show the owner's saved items across months. Each section has a direct link that can be bookmarked. Analytics tool responses place a private placeholder in the model request and render spending amounts on the Mac.

The **Your currencies against USD** card in Overview shows changes during the trailing calendar month. It displays the actual observation dates and marks currencies with insufficient observations. The date selector for spending reports applies to account activity. [Dashboard rates](market-data.md#your-currencies-against-usd)

The dashboard uses [belo Colombia](https://www.belo.app/co) as its visual reference for color, typography and controls. The README, dashboard, approval page and browser tabs use the same 3D Beli logo. Telegram shows its animated version. Charts and transaction tables use tabular numbers.

The language selector is available before and after sign-in. The dashboard and quote review use the browser’s language preference until the owner chooses Spanish or English. The browser remembers the choice on the local site. View labels, dates and filters follow the selected language. Account names, currency codes and quoted terms keep their original values.

## Integration tests

All integration runs use isolated staging. Run `python3 scripts/environment.py staging test` to create a disposable Compose project with generated credentials, synthetic MCP accounts and offline model transport. It removes only its own containers, networks and volumes. To verify the WhatsApp ingress and pinned Hermes provider contract, run `python3 scripts/check_local_compose.py`. This creates another isolated staging project with synthetic Meta credentials. CI also runs the repository checks and the unit suite with `python3 scripts/check_project.py` and `python3 -B -m unittest discover -s tests`.

The historical register below includes previous owner acceptance observations from production. Rows concerning a live provider or Meta describe operational acceptance and are excluded from the automated integration suite. [Operator cutover reference](whatsapp.md#switch-the-meta-callback)

| ID | Scenario | Status |
| --- | --- | --- |
| IT-01 | Authenticate the owner and show the exact provider quote | 🟢 DONE |
| IT-02 | Reject a mismatched account or expired quote | 🟢 DONE |
| IT-03 | Keep concurrent and duplicate approval attempts idempotent | 🟢 DONE |
| IT-04 | Reconcile the original provider reference after an uncertain result | 🟢 DONE |
| IT-05 | Webhook signature, sender binding and disconnect with a simulated channel | 🟢 DONE |
| IT-06 | Route a paired text or transcribed voice request to Hermes | 🟢 DONE |
| IT-07 | Isolate deposit alerts by binding and ignore pre-existing history | 🟢 DONE |
| IT-08 | Guide the owner through belopay collection in the mobile app | 🟢 DONE |
| IT-09 | Ask for a yes or no before saving a recurring obligation | 🟢 DONE |
| IT-10 | Authorized belo OAuth and tool discovery in the local connector container | 🟢 DONE |
| IT-11 | Keep WhatsApp confirmation separate from provider approval | 🟢 DONE |
| IT-12 | Public WhatsApp verification challenge, signed empty event and rejection of an unsigned event | 🟢 DONE |
| IT-13 | Return account-linking instructions when a real account is unavailable | 🟢 DONE |
| IT-14 | Return the real account balance for a paired voice note | 🟢 DONE |
| IT-15 | Authorize belo on the Mac, opt in from the paired WhatsApp number and compare the reply to the same account in belo | 🟠 PENDING |
| IT-16 | Verify the Meta phone credential and app-secret proof, receive an unpaired sender through the test WABA override and deliver the pairing prompt | 🟢 DONE |
| IT-17 | Transcribe a synthetic Spanish balance request with OpenAI from the local gateway | 🟢 DONE |
| IT-18 | Recognize a spoken BTC balance request, read the linked belo account and deliver the BTC-only reply to the paired phone | 🟢 DONE |
| IT-19 | Interpret free-form text and a Spanish voice note with Hermes and OpenAI, and select the requested currency from a synthetic account | 🟢 DONE |
| IT-20 | Interpret requests from the paired phone by text and by voice, read from the live belo connector and deliver the replies through WhatsApp | 🟢 DONE |
| IT-21 | Introduce the assistant in the sender's language when a text or voice message asks who it is, without a balance lookup | 🟢 DONE |
| IT-22 | Load Beli's SOUL and use Terra to answer a text or transcribed voice message with the paired user's local memory | 🟢 DONE |
| IT-23 | Save a synthetic obligation, use it in a later planning conversation and erase it; isolate profiles and opt-in usage counts | 🟢 DONE |
| IT-24 | Discover the live read-only MCP capability directly from Hermes after loopback consent | 🟢 DONE |
| IT-25 | Read the linked account through the new Hermes MCP client and deliver Terra's answer to the paired WhatsApp phone | 🟢 DONE |
| IT-26 | Resolve a reference from a text message in a subsequent voice note and clear the recent conversation on request | 🟢 DONE |
| IT-27 | Select multiple assets by name in text and a different asset in a follow-up voice note through the authorized balance tool of a synthetic account | 🟢 DONE |
| IT-28 | Reject requests for retired wallet tools without returning a fabricated balance | 🟢 DONE |
| IT-29 | Prepare a monthly obligation, interpret natural decisions by text or voice, and preserve the draft when the reply changes its terms | 🟢 DONE |
| IT-30 | Discover granted belo capabilities and isolate the chat socket from the owner confirmation socket | 🟢 DONE |
| IT-31 | Review a synthetic belo quote, require authenticated owner approval and reconcile the original ID after an uncertain result | 🟢 DONE |
| IT-32 | Verify a live belo transfer, swap or Pix settlement after explicit owner approval | 🟠 PENDING |
| IT-33 | Return a requested market reference directly and wait for confirmation when the agent suggests a lookup | 🟢 DONE |
| IT-34 | Verify a new deposit and delivery against a real account after onboarding the updated connector | 🟠 PENDING |
| IT-35 | Issue a live belopay collection link from an authorized merchant integration | 🟠 PENDING |
| IT-36 | Poll opted-in deposits inside the signed WhatsApp service window with a synthetic provider and transport | 🟢 DONE |
| IT-37 | Route paired Telegram text and voice notes through the shared Hermes client contract, reuse the profile and isolate chat context with a synthetic transport | 🟢 DONE |
| IT-38 | Pair the live Telegram bot and receive text replies to typed requests and real voice notes in the paired private chat | 🟢 DONE |
| IT-39 | Move opted-in deposit notices from WhatsApp to Telegram, deliver once after the WhatsApp service window and block delivery if the pair changes during the check, using a synthetic provider and transport | 🟢 DONE |
| IT-40 | Verify a settled deposit and opted-in delivery to the paired Telegram chat with the live belo connector | 🟠 PENDING |
| IT-41 | Compare a balance returned in the paired Telegram chat with the same account in belo using the live connector | 🟠 PENDING |
| IT-42 | Authorize the expanded connector for the paired Telegram owner on the Mac and discover the granted read and proposal tools | 🟢 DONE |
| IT-43 | Follow a vault movement request by voice with a text acknowledgement in the same chat, preserving the topic and keeping the amount private | 🟢 DONE |
| IT-44 | Request the 17 published scopes, accept partial grants, report missing scopes and count compatible chat tools | 🟢 DONE |
| IT-45 | Discover the simulated catalog, settle or reject an owner-reviewed transfer and reconcile the counterparty receipt | 🟢 DONE |
| IT-46 | Create, fund and withdraw from a fictional vault and deliver a newly detected deposit prompt | 🟢 DONE |
| IT-47 | Compare original-currency monthly spending and detect a seeded expense above the standard deviation threshold | 🟢 DONE |
| IT-48 | Keep dashboards, owner sessions, obligations and transaction history isolated by environment and binding | 🟢 DONE |
| IT-49 | Accept or decline a personal spending alert and deliver it at most once for a matched event | 🟢 DONE |
| IT-50 | Generate daily fixture history across restarts and run concurrent deposits and transfers with replay | 🟢 DONE |
| IT-51 | Verify the existing dashboard’s currency card, owner session, localization, and insufficient data state using a synthetic account | 🟢 DONE |
| IT-52 | Recommend savings from confirmed subscriptions and choose a matching vault after a newly settled synthetic deposit | 🟢 DONE |
| IT-53 | Generate a year of sample obligations and linked payments and forecast recurring charges using chronological holdouts | 🟢 DONE |
| IT-54 | Exercise private Telegram mascot delivery, native audio replies and grounded weekly spending with synthetic services | 🟢 DONE |
| IT-55 | Verify BuildSol speech and the 3D mascot on paired devices using the configured bot | 🟠 PENDING |
| IT-56 | Compare the currency dashboard with a newly authorized real belo wallet | 🟠 PENDING |
| IT-57 | Preserve saved obligations while adding fictional subscriptions and phone bills and show their named charges across twelve complete months | 🟢 DONE |
| IT-58 | Default typed and transcribed requests to text, opt into voice for the current request and speak rounded comparisons with synthetic delivery | 🟢 DONE |
| IT-59 | Combine weekly and monthly settled expenses in USD from dated rates and retain explicitly requested currencies using synthetic accounts | 🟢 DONE |
| IT-60 | Forecast next month's spending with damped Holt in USD by default and in an explicitly requested currency using three to six complete months of scoped synthetic history | 🟢 DONE |

## Fixes

| Status | Work |
| --- | --- |
| 🟢 DONE | Direct vault movements to the belo app on the first request and carry that guidance into follow-ups. |
| 🟢 DONE | Scope financial approvals to the owner page or the provider-hosted quote. |
| 🟢 DONE | Use everyday wording in staging chat and identify fictional funds when the person asks. |
| 🟢 DONE | Distinguish provider catalog entries from authenticated MCP capabilities. |
| 🟢 DONE | Check the original operation reference when retrying an owner decision. |
| 🟢 DONE | Serve Meta's HTTPS verification challenge through the Mac's webhook-only tunnel. |
| 🟢 DONE | Transcribe a Spanish balance request with OpenAI and recognize punctuation in spoken balance queries. |
| 🟢 DONE | Deliver the live BTC balance to the paired phone after a spoken WhatsApp request. |
| 🟢 DONE | Use Hermes and OpenAI to interpret paired text and voice requests and select a reported currency by its code. |
| 🟢 DONE | Answer questions about the assistant's identity and capabilities in the user’s language. Greetings ask what the person needs. |
| 🟢 DONE | Load the Beli persona, discover authorized tools at runtime and let Terra compose ordinary WhatsApp replies. |
| 🟢 DONE | The Mac completes loopback consent with `account:read` and recognizes the read-only `belo_get_balances` tool in the authenticated catalog. |
| 🟢 DONE | Deliver live belo balances to the paired WhatsApp phone after a text request. |
| 🟢 DONE | Share recent context across text and voice for the same linked session and fetch fresh balances on follow-up. |
| 🟢 DONE | Let Terra select account reads and the requested assets from ordinary WhatsApp messages. Keep OAuth grants, validated proposal terms and payment approval in their respective services. |
| 🟢 DONE | Show an obligation draft and recognize ordinary confirmations and refusals by text or voice. |
| 🟢 DONE | Expose authorized belo reads and previews while routing all live debit confirmations through the local owner approval page. |
| 🟢 DONE | Verify private pairing and live text delivery through the optional Telegram gateway for typed requests and voice notes. |
| 🟠 PENDING | Restore live transfer-network and deposit-address lookups for USDT through the expanded connector. |

Use the [README skill](../.agents/skills/update-readme-for-pr/SKILL.md) when a PR changes the harness. Use the [payment flow skill](../.agents/skills/review-payment-flow/SKILL.md) for changes to identity, reservations or settlement.
