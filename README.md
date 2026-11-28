# 30X Agentic Banking

A freelancer asks whether they can pay their internet bill. The agent shows the amount left in the services budget, the account holder approves or rejects the proposal, and the wallet issues a receipt. The demo uses synthetic funds.

[Architecture diagram](#architecture-diagram) · [Use case flows](#use-case-flows) · [Integration tests](#integration-tests) · [Fixes](#fixes) · [Agent guidelines](AGENTS.md) · [WhatsApp setup](docs/whatsapp.md) · [Connect your belo account](docs/belo-local.md) · [Pitch](docs/submission.md)

| Status | Scope |
| --- | --- |
| 🟢 DONE | Four synthetic banking scenarios, owner approval and read-only belo balance discovery. The Mac pairs the WhatsApp phone, interprets text and voice with Hermes, and delivers live belo balances. |
| 🟠 PENDING | Decide the Meta app default callback, AWS data retention and retirement of the deployed AWS resources. |

## Run the demo

Docker Compose on the Mac runs the payments service, WhatsApp gateway and Hermes interpreter. Start Docker on the Mac, open Terminal in this checkout and use the [local setup instructions](docs/whatsapp.md). To read a personal balance, also [authorize the belo connector](docs/belo-local.md). Keep the Mac awake while receiving WhatsApp messages.

Open the Compose owner UI on the Mac at `http://127.0.0.1:8080` and sign in with the owner key from the private `.env`. Choose **Check budget** to compare the COP 95,000 internet bill with the synthetic services budget. **Approve payment** issues a receipt. A second bill for COP 40,000 exceeds the remaining monthly limit.

For a standalone synthetic wallet, run `python3 -m banking.server` from the repository root with Python 3.9 or later and open the one-time sign-in URL printed in Terminal. Its ledger is `var/demo.sqlite3`. The Compose installation uses Docker volumes.

## Architecture diagram

```mermaid
flowchart TB
    phone["Paired WhatsApp number"] <-->|"Messages and replies"| meta["Meta WhatsApp Cloud API"]
    owner["Browser on the Mac"]
    subgraph mac["Mac · Docker Compose"]
        tunnel["Outbound HTTPS tunnel"] --> guard["Webhook route filter"]
        guard -->|"GET or POST /whatsapp/webhook"| gw["WhatsApp gateway"]
        gw <-->|"Request text and structured intent"| hermes["Hermes Agent"]
        gw -->|"Service credential"| pay["Payments and owner UI"]
        pay --> ledger[("SQLite · synthetic wallet and receipts")]
        gw --> binding[("SQLite · phone binding and deliveries")]
        con["belo connector"] -->|"Poll and return balance"| gw
    end
    meta -->|"Verify callback or deliver signed event"| tunnel
    gw -->|"Reply via Graph API"| meta
    owner -->|"Loopback owner sign-in"| pay
    owner -->|"Loopback OAuth callback"| con
    con -->|"OAuth PKCE and read-only balance"| belo["belo OAuth and MCP"]
    gw -.->|"Optional voice transcription"| openai["OpenAI Transcriptions API"]
    hermes -->|"Interpret the request"| model["OpenAI · gpt-5.4-mini"]
```

| Boundary | Behavior |
| --- | --- |
| Public webhook | The tunnel exposes the exact webhook path. Meta verifies it with a challenge. The gateway authenticates deliveries with the Meta app secret before processing sender commands. |
| Mac owner | The browser opens the owner UI on loopback. The local owner key opens an HttpOnly session. Owner actions require its CSRF token. |
| Wallet | The payments service owns reservations, approvals, budget rules and synthetic settlement. The gateway can read the demo state and propose a payment. |
| WhatsApp and voice | The gateway checks the phone binding before it downloads a voice note. A personal balance is delivered as text. Spoken payment requests require written details. |
| Hermes | For ordinary requests from the paired phone, Hermes sends the message text or voice transcript to OpenAI. The gateway validates the returned action, currency, language and operation reference. It looks up the actual amounts and formats the reply locally. |
| belo | OAuth begins in the Mac browser. The connector receives a loopback callback, keeps the token in memory and reads the authenticated balance tool. Its private connection to the gateway carries request IDs and currency amounts. |

### Local storage

**SQLite is the database for the single-Mac installation.** The payments service and the gateway each own a separate database in a named Docker volume. Transactions serialize writes to each file. Recreating a container with its volume retains the ledger or phone binding. Removing the volume deletes that state. The connector keeps live balance results in memory. [SQLite deployment guidance](https://www.sqlite.org/whentouse.html) · [Docker volume lifecycle](https://docs.docker.com/engine/storage/volumes/)

| Engine | Fit for this deployment |
| --- | --- |
| SQLite | One host and one writer at a time per database suit the demo's wallet and paired phone. The existing Python adapters open the files directly. [SQLite deployment guidance](https://www.sqlite.org/whentouse.html) |
| PostgreSQL | Revisit if several workers or hosts need concurrent writes to the same ledger. PostgreSQL provides a shared server with transaction isolation and row-level locking. [PostgreSQL concurrency control](https://www.postgresql.org/docs/current/mvcc-intro.html) |

### Legacy AWS development environment

The Mac uses its own SQLite ledger and phone binding. The test WhatsApp Business Account (WABA) directs this app's messages to the Mac with a per-account callback override. The app-level default and any other subscriptions require separate review. [Callback settings and rollback](docs/whatsapp.md#switch-the-meta-callback)

🟠 PENDING · Before retiring the previous AWS deployment, verify where the app-level default points, decide which AWS data to retain, verify any required backup and inventory the remaining resources in Ohio. Repository cleanup and live decommissioning have separate completion checks.

The legacy configuration and workflows are available at revision `e93c179` for operators maintaining the previous deployment. [AWS infrastructure and IAM template](https://github.com/esteban-rj/30XBancaAgentica/tree/e93c179026d663e5802bb4e4fbd4218db6ede3e8/infra) · [GitHub Actions workflows](https://github.com/esteban-rj/30XBancaAgentica/tree/e93c179026d663e5802bb4e4fbd4218db6ede3e8/.github/workflows)

## Use case flows

### How Hermes and the Python gateway handle a message

The gateway verifies Meta's signature and the sender's pairing. It handles pairing codes and explicit written payment proposals locally. For ordinary messages from the paired phone, Hermes returns a structured intent. The gateway chooses the reply and reads account data only when the validated action calls for it.

```mermaid
sequenceDiagram
    participant W as WhatsApp
    participant G as Python gateway on the Mac
    participant H as Private Hermes service
    participant O as OpenAI
    participant B as belo via local connector
    W->>G: Signed message from paired phone
    opt Voice note
        G->>O: Transcribe audio with gpt-transcribe
        O-->>G: Transcript
    end
    G->>H: Send text or transcript
    H->>O: Interpret with gpt-5.4-mini
    O-->>H: Action, language and optional currency or reference
    H-->>G: Structured intent
    G->>G: Validate intent
    alt Who are you? (help)
        G-->>W: Introduce the 30X assistant in the sender's language
    else How much BTC do I hold? (asset_balance)
        G->>B: Request balances for the linked account
        B-->>G: Available balances by currency
        G-->>W: Return the reported BTC balance or its availability
    end
```

### Read your belo balance from WhatsApp

Start the connector and authorize `account:read` in a browser on the Mac. The paired phone selects this connector by sending the command printed in its Terminal. Each `saldo` requests a fresh balance. [Mac setup and verification](docs/belo-local.md)

Ask **“¿Qué monedas tengo en la cuenta?”** for all balances or **“¿Cuánto ether me queda en belo?”** for a single asset. Hermes interprets either typed text or a voice transcript. The gateway uses the exact currency code returned by belo and distinguishes a reported zero from a missing currency or an unavailable account.

```mermaid
sequenceDiagram
    actor Phone as Paired WhatsApp user
    participant Meta as Meta WhatsApp API
    participant Gateway as Mac gateway
    participant Hermes as Hermes with OpenAI
    participant Connector as Mac connector
    participant Browser as Mac browser
    participant Belo as belo OAuth and MCP
    Connector-->>Browser: Open consent link
    Browser->>Belo: Review and authorize account read access
    Belo-->>Browser: Redirect to loopback
    Browser->>Connector: Return single-use authorization code
    Connector->>Belo: Exchange code using PKCE
    Belo-->>Connector: Read-only token
    Phone->>Meta: Send conecta belo with the printed digest
    Meta->>Gateway: Signed message through the webhook tunnel
    Gateway->>Gateway: Bind this connector to the paired phone
    Phone->>Meta: Ask for all balances or one asset by text or voice
    Meta->>Gateway: Signed balance request
    Gateway->>Hermes: Interpret paired sender's text or transcript
    Hermes-->>Gateway: Balance intent and optional asset code
    alt Connector available and authorized
        Connector->>Gateway: Poll over the private connection
        Gateway-->>Connector: Balance request ID
        Connector->>Belo: Read the authenticated balance tool
        Belo-->>Connector: Available balances by currency
        Connector->>Gateway: Return amounts for this request
        Gateway->>Meta: Return the requested balances as text
    else Offline, expired or unreadable balance
        Gateway->>Meta: Report that the balance is unavailable
    end
    Meta-->>Phone: Deliver the reply
```

### Shared flow — identity and approval

🟢 DONE · Local owner sign-in, account binding, reservations, approval, rejection, expiry and synthetic reconciliation. 🟠 PENDING · Live payment quotes and settlement. Live quotes expire after 15 minutes. The user reviews the total, destination and fee and enters the email code on belo's approval page.

```mermaid
flowchart LR
    A["Link sender"] --> B["Read request"]
    B --> C{"Funds and rule allow it?"}
    C -->|No| D["Explain shortfall"]
    C -->|Yes| E["Reserve and show proposal"]
    E --> F{"Owner or provider outcome"}
    F -->|Confirmed| G["Settle once and issue receipt"]
    F -->|Rejected or expired| H["Release reservation"]
    F -->|Unknown| I["Reconcile original reference"]
    I --> F
```

### UC-01 · Pay a bill within budget

🟢 DONE · Synthetic COP bill, editable monthly rule, zero-fee approval, receipt and shortfall. 🟠 PENDING · Live provider bill payment and invoice settlement.

```mermaid
flowchart LR
    A["Request payment"] --> B{"Payee, currency and amount clear?"}
    B -->|No| C["Ask for written details"]
    C --> B
    B -->|Yes| D{"Available funds and budget?"}
    D -->|Yes| E["Reserve and request approval"]
    E --> F["Issue receipt on settlement"]
    D -->|No| G["Show shortfall"]
```

### UC-02 · Save a share of income

🟢 DONE · Match a synthetic income event, calculate its share, preview or request a savings deposit and credit the pot after approval. 🟠 PENDING · Live pot funding.

```mermaid
flowchart LR
    A["Income event"] --> B["Match event ID and calculate share"]
    B --> C{"Pot funding enabled?"}
    C -->|No| D["Preview allocation"]
    C -->|Yes| E["Propose deposit"] --> F["Approve and credit pot"]
```

### UC-03 · Collect income, reserve taxes and cover expenses

🟢 DONE · Match synthetic USD receipts to invoices, allocate the tax reserve, approve an exchange and pay a COP supplier. 🟠 PENDING · Live income events, conversion quotes and supplier reconciliation.

```mermaid
flowchart LR
    A["Receive income"] --> B{"Invoice matches?"}
    B -->|No| C["Request invoice review"]
    B -->|Yes| D["Allocate tax reserve"]
    D --> E["Propose and approve exchange"]
    E --> F["Propose and approve supplier payment"]
    F --> G["Reconcile invoice and issue receipt"]
```

### UC-04 · Review recurring charges

🟢 DONE · Compare a posted charge, show its difference and request owner approval for a simulated freeze when enabled. 🟠 PENDING · Live card controls and scheduled renewals.

```mermaid
flowchart LR
    A["Read posted charge"] --> B{"Amount matches?"}
    B -->|Yes| C["Match charge"]
    B -->|No| D{"Card freeze enabled?"}
    D -->|No| E["Show manual review"]
    D -->|Yes| F["Request owner decision"] --> G["Update card state"]
```

## Integration tests

Run the local scenarios with `python3 -B -m unittest discover -s tests`. Run project guardrails with `python3 scripts/check_project.py`.

Run `python3 scripts/check_local_compose.py` with the project's Docker context to exercise the private Hermes service, payments and signed webhook delivery in an isolated Compose project using synthetic credentials.

After rotating Meta credentials, run `docker compose exec -T gateway python -m gateway verify-meta` to check the configured number, access token and app secret against Meta. [Cutover steps](docs/whatsapp.md#switch-the-meta-callback)

| ID | Scenario | Status |
| --- | --- | --- |
| IT-01 | Local bill proposal, owner approval and receipt | 🟢 DONE |
| IT-02 | A second bill exceeds the remaining budget | 🟢 DONE |
| IT-03 | Concurrent proposals and duplicate approvals | 🟢 DONE |
| IT-04 | Rejection, expiration and reconciliation of an uncertain simulator outcome | 🟢 DONE |
| IT-05 | Webhook signature, sender binding and disconnect with a simulated channel | 🟢 DONE |
| IT-06 | Offline Spanish voice fixture, punctuated balance query and written clarification for payments | 🟢 DONE |
| IT-07 | Income replay, pot preview and approved synthetic funding | 🟢 DONE |
| IT-08 | Synthetic invoice allocation and rejected exchange | 🟢 DONE |
| IT-09 | Recurring-charge review and optional simulated freeze | 🟢 DONE |
| IT-10 | Authorized belo OAuth and tool discovery in the local connector container | 🟢 DONE |
| IT-11 | Synthetic exchange and separately approved supplier invoice | 🟢 DONE |
| IT-12 | Public WhatsApp verification challenge, signed empty event and rejection of an unsigned event | 🟢 DONE |
| IT-13 | Pair a verified phone, read the synthetic balance by text and repeat the request with a WhatsApp voice note | 🟠 PENDING |
| IT-14 | Send a new WhatsApp voice note through OpenAI transcription and receive the demo balance | 🟠 PENDING |
| IT-15 | Authorize belo on the Mac, opt in from the paired WhatsApp number and compare the reply to the same account in belo | 🟠 PENDING |
| IT-16 | Verify the Meta phone credential and app-secret proof, receive an unpaired sender through the test WABA override and deliver the pairing prompt | 🟢 DONE |
| IT-17 | Transcribe a synthetic Spanish balance request with OpenAI from the local gateway | 🟢 DONE |
| IT-18 | Recognize a spoken BTC balance request, read the linked belo account and deliver the BTC-only reply to the paired phone | 🟢 DONE |
| IT-19 | Interpret free-form text and a Spanish voice note with Hermes and OpenAI, and select the requested currency from a synthetic account | 🟢 DONE |
| IT-20 | Interpret requests from the paired phone by text and by voice, read from the live belo connector and deliver the replies through WhatsApp | 🟢 DONE |
| IT-21 | Introduce the assistant in the sender's language when a text or voice message asks who it is, without a balance lookup | 🟢 DONE |

## Fixes

| Status | Work |
| --- | --- |
| 🟢 DONE | Scope financial approvals to the owner page or the provider-hosted quote. |
| 🟢 DONE | Distinguish provider catalog entries from authenticated MCP capabilities. |
| 🟢 DONE | Use a shared operation reference for repeated proposals and receipts. |
| 🟢 DONE | Serve Meta's HTTPS verification challenge through the Mac's webhook-only tunnel. |
| 🟢 DONE | Transcribe a Spanish balance request with OpenAI and recognize punctuation in spoken balance queries. |
| 🟢 DONE | Deliver the live BTC balance to the paired phone after a spoken WhatsApp request. |
| 🟢 DONE | Use Hermes and OpenAI to interpret paired text and voice requests and select a reported currency by its code. |
| 🟢 DONE | Answer questions about the assistant's identity and capabilities with a 30X introduction. |
| 🟢 DONE | The Mac completes loopback consent with `account:read` and recognizes the read-only `belo_get_balances` tool in the authenticated catalog. |
| 🟢 DONE | Deliver live belo balances to the paired WhatsApp phone after a text request. |

Use the [README skill](.agents/skills/update-readme-for-pr/SKILL.md) when a PR changes the harness. Use the [payment flow skill](.agents/skills/review-payment-flow/SKILL.md) for changes to identity, reservations or settlement.
