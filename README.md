# 30X Agentic Banking

**BELOCITO** is the WhatsApp assistant for a linked belo account. Its [SOUL](gateway/SOUL.md) defines how it explains balances, remembers obligations and helps the owner plan. In the separate demo wallet, a freelancer asks whether they can pay their internet bill. The agent shows the amount left in the services budget, the account holder approves or rejects the proposal, and the wallet issues a receipt. The demo uses synthetic funds.

[Architecture diagram](#architecture-diagram) · [Use case flows](#use-case-flows) · [Integration tests](#integration-tests) · [Fixes](#fixes) · [Agent guidelines](AGENTS.md) · [WhatsApp setup](docs/whatsapp.md) · [Connect your belo account](docs/belo-local.md) · [Pitch](docs/submission.md)

| Status | Scope |
| --- | --- |
| 🟢 DONE | Four synthetic banking scenarios, owner approval and read-only belo balance discovery. The Mac pairs the WhatsApp phone, interprets text and voice with Hermes, and delivers live belo balances. |
| 🟠 PENDING | Decide the Meta app default callback, AWS data retention and retirement of the deployed AWS resources. |

## Run the demo

Docker Compose on the Mac runs the payments service, WhatsApp gateway and BELOCITO on Hermes. Start Docker on the Mac, open Terminal in this checkout and use the [local setup instructions](docs/whatsapp.md). To read a personal balance, also [authorize the belo connector](docs/belo-local.md). Keep the Mac awake while receiving WhatsApp messages.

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
        gw <-->|"Paired request and agent reply"| hermes["BELOCITO · Hermes"]
        hermes <-->|"Up to six exchanges from the past 30 minutes"| recent["Conversation in RAM"]
        hermes <-->|"Confirmed obligations and optional usage counts"| memory[("SQLite · personal memory")]
        gw -->|"Service credential"| pay["Payments and owner UI"]
        pay --> ledger[("SQLite · synthetic wallet and receipts")]
        pay --> decisions[("SQLite · belo approval decisions")]
        gw --> binding[("SQLite · phone binding and deliveries")]
        hermes <-->|"Scoped reads and quote requests over private socket"| con["belo connector"]
        pay -->|"Owner-approved decision over separate private socket"| con
    end
    meta -->|"Verify callback or deliver signed event"| tunnel
    gw -->|"Reply via Graph API"| meta
    owner -->|"Loopback owner sign-in"| pay
    owner -->|"Loopback OAuth callback"| con
    con <-->|"OAuth with PKCE and authenticated MCP calls"| belo["belo OAuth and MCP"]
    gw -.->|"Optional voice transcription"| openai["OpenAI Transcriptions API"]
        hermes <-->|"Interpret the message, select a tool and choose assets"| model["OpenAI · GPT-6.1 Terra"]
```

| Boundary | Behavior |
| --- | --- |
| Public webhook | The tunnel exposes the exact webhook path. Meta verifies it with a challenge. The gateway authenticates deliveries with the Meta app secret before processing sender commands. |
| Mac owner | The browser opens the owner UI on loopback. The local owner key opens an HttpOnly session. Owner actions require its CSRF token. |
| Wallet | The payments service owns reservations, approvals, budget rules and synthetic settlement. The gateway can read the demo state and propose a payment. |
| WhatsApp and voice | The gateway checks the phone binding before it downloads a voice note. A personal balance is delivered as text. Spoken payment requests require written details. |
| Hermes | Hermes loads the SOUL and offers Terra the tools available for the paired user. Terra writes the reply. Hermes inserts verified balance values on the Mac. User messages, transcripts and relevant obligation details can reach OpenAI. |
| belo | OAuth returns to Mac loopback. In an expanded session, the connector keeps the grant in memory and maps the granted scopes to validated account reads and quotes for Hermes. The separate loopback owner UI checks the current phone binding, safeguards the reviewed quote and submits approved movements. |

### Local storage

**SQLite is the database for the single-Mac installation.** Payments, the gateway and BELOCITO each own a separate database in a named Docker volume. BELOCITO stores only explicitly saved obligations, opt-in query counts and replay metadata per phone pairing. Transactions serialize writes to each file. Recreating a container with its volume retains the ledger or phone binding. Removing the volume deletes that state. The connector keeps live balance results in memory. [SQLite deployment guidance](https://www.sqlite.org/whentouse.html) · [Docker volume lifecycle](https://docs.docker.com/engine/storage/volumes/)

| Engine | Fit for this deployment |
| --- | --- |
| SQLite | One host and one writer at a time per database suit the demo's wallet and paired phone. The existing Python adapters open the files directly. [SQLite deployment guidance](https://www.sqlite.org/whentouse.html) |
| PostgreSQL | Revisit if several workers or hosts need concurrent writes to the same ledger. PostgreSQL provides a shared server with transaction isolation and row-level locking. [PostgreSQL concurrency control](https://www.postgresql.org/docs/current/mvcc-intro.html) |

### Legacy AWS development environment

The Mac uses its own SQLite ledger and phone binding. The test WhatsApp Business Account (WABA) directs this app's messages to the Mac with a per-account callback override. The app-level default and any other subscriptions require separate review. [Callback settings and rollback](docs/whatsapp.md#switch-the-meta-callback)

🟢 DONE · Inventory the previous AWS deployment in Ohio and identify its retained DynamoDB tables and Terraform state.

🟠 PENDING · Verify the app-level callback on the Mac and retire the AWS runtime while preserving the tables and state.

The legacy configuration and workflows are available at revision `e93c179` for operators maintaining the previous deployment. [AWS infrastructure and IAM template](https://github.com/esteban-rj/30XBancaAgentica/tree/e93c179026d663e5802bb4e4fbd4218db6ede3e8/infra) · [GitHub Actions workflows](https://github.com/esteban-rj/30XBancaAgentica/tree/e93c179026d663e5802bb4e4fbd4218db6ede3e8/.github/workflows)

## Use case flows

### How Hermes and the Python gateway handle a message

The gateway authenticates Meta and checks the phone pairing. Hermes sends the message or transcript, recent context and available tools to Terra. Terra interprets the request and chooses whether to answer, ask for clarification or use a tool. The Mac verifies the tool, grant and arguments before reading an account. Local memory changes require explicit consent. Only the authenticated owner can approve a demo payment.

```mermaid
sequenceDiagram
    participant W as WhatsApp
    participant G as Python gateway
    participant H as BELOCITO on Hermes
    participant T as OpenAI Terra
    participant C as Local belo connector
    participant M as Local memory
    participant P as Demo payments service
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
    else Written demo payment request
        T-->>H: Prepare a proposal with the stated details
        H->>G: Submit draft for the current paired message
        G->>G: Check payee, amount, currency and written origin
    end
    H-->>G: Final answer
    opt Validated demo payment draft
        G->>P: Propose using the original message ID
        P-->>G: Operation and owner review path if pending
    end
    G-->>W: Deliver text
```

### Read your belo balance from WhatsApp

Authorize `account:read` on the Mac and send the connector's pairing command from the linked phone. BELOCITO verifies the provider's tool catalog for that grant. Ask **“¿Cómo ando de ether y bitcoin?”** by text or voice. Terra resolves the names and requests those assets in one read. The Mac inserts the exact values returned by belo into the reply. An unreported asset is identified separately from a reported zero. [Mac setup and verification](docs/belo-local.md)

### Use the expanded belo grant

Run the local connector with `--expanded` to request the ten supported scopes. Depending on the grant and live MCP catalog, the paired phone can ask about balances, deposit addresses, transaction history and status, contacts, vaults, Pix recipient details and indicative prices, and transfer networks. Ask for a transfer, swap or Pix quote with complete terms. The connector checks the provider's quote and shows the result with a loopback review link. [Permissions and approval steps](docs/belo-local.md#expanded-belo-permissions)

```mermaid
sequenceDiagram
    participant W as Paired WhatsApp
    participant H as BELOCITO on Hermes
    participant C as Local connector
    participant B as belo MCP
    participant O as Mac owner UI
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

Try **“Recuerda mi arriendo de COP 800000 cada mes”**, then **“¿Qué me recomiendas para mis próximas obligaciones?”**. BELOCITO can read the facts you saved, explain which payments to prepare for and identify missing dates. To inspect or erase them, ask **“¿Qué obligaciones guardaste?”** or **“Borra mi memoria”**. Usage learning is optional. Ask **“Activa el aprendizaje de mis patrones de uso”** to enable aggregate counts, then **“¿Qué patrones de uso observas?”**. Observed queries and user-declared obligations are separate from bank transaction history. The direct balance permission does not supply a statement of past spending.

For a request such as **“¿Me puedes registrar mi factura de energía por COP 72000 cada mes?”**, review the draft and reply in your own words. **“Sí, está bien”** saves it and **“Mejor no, descártala”** discards it. You can type or say your decision in the same chat. An ambiguous reply keeps the draft available for clarification. An unrelated follow-up closes it. Drafts expire after 30 minutes or when Hermes restarts. Confirmed obligations are saved in local SQLite.

### Follow up in the same chat

After a text or voice note, you can refer to something you just discussed. For example, say **“Estoy comparando los planes Cedro y Olivo”**, then ask **“¿Cómo se llamaba el segundo?”**. Hermes can send Terra up to six recent exchanges from the same linked session. Each exchange expires after 30 minutes. Hermes keeps the window in RAM and starts fresh after a restart or a change in account binding. It has no WhatsApp history to import when the window starts.

For a balance follow-up such as **“¿Y en ETH?”**, Hermes can remember the subject and fetch the current amount from belo. Exact balances returned by belo stay out of the conversation window. Saving or deleting an obligation requires an explicit instruction in the current message.

Send **“Olvida esta conversación”** to clear the window. Obligations you explicitly saved remain in local SQLite. **“Borra mi memoria”** clears both kinds of memory.

### Shared flow — identity and approval

🟢 DONE · Local owner sign-in, account binding, reservations, approval, rejection, expiry and synthetic reconciliation. 🟠 PENDING · Verify a live movement with the holder present. The owner reviews belo's exact quote and expiry, approves on the Mac and completes any additional confirmation requested by belo.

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
| IT-22 | Load BELOCITO's SOUL and use Terra to answer a text or transcribed voice message with the paired user's local memory | 🟢 DONE |
| IT-23 | Save a synthetic obligation, use it in a later planning conversation and erase it; isolate profiles and opt-in usage counts | 🟢 DONE |
| IT-24 | Discover the live read-only MCP capability directly from Hermes after loopback consent | 🟢 DONE |
| IT-25 | Read the linked account through the new Hermes MCP client and deliver Terra's answer to the paired WhatsApp phone | 🟢 DONE |
| IT-26 | Resolve a reference from a text message in a subsequent voice note and clear the recent conversation on request | 🟢 DONE |
| IT-27 | Select multiple assets by name in text and a different asset in a follow-up voice note through the authorized balance tool of a synthetic account | 🟢 DONE |
| IT-28 | Prepare a written demo proposal in ordinary language, recover it after a delivery retry and require owner approval before settlement | 🟢 DONE |
| IT-29 | Prepare a monthly obligation, interpret natural decisions by text or voice, and preserve the draft when the reply changes its terms | 🟢 DONE |
| IT-30 | Discover granted belo capabilities and isolate the chat socket from the owner confirmation socket | 🟢 DONE |
| IT-31 | Review a synthetic belo quote, require authenticated owner approval and reconcile the original ID after an uncertain result | 🟢 DONE |
| IT-32 | Verify a live belo transfer, swap or Pix settlement after explicit owner approval | 🟠 PENDING |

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
| 🟢 DONE | Load the BELOCITO persona, discover authorized tools at runtime and let Terra compose ordinary WhatsApp replies. |
| 🟢 DONE | The Mac completes loopback consent with `account:read` and recognizes the read-only `belo_get_balances` tool in the authenticated catalog. |
| 🟢 DONE | Deliver live belo balances to the paired WhatsApp phone after a text request. |
| 🟢 DONE | Share recent context across text and voice for the same linked session and fetch fresh balances on follow-up. |
| 🟢 DONE | Let Terra select account reads and the requested assets from ordinary WhatsApp messages. Keep OAuth grants, validated proposal terms and payment approval in their respective services. |
| 🟢 DONE | Show an obligation draft and recognize ordinary confirmations and refusals by text or voice. |
| 🟢 DONE | Expose authorized belo reads and previews while routing all live debit confirmations through the local owner approval page. |

Use the [README skill](.agents/skills/update-readme-for-pr/SKILL.md) when a PR changes the harness. Use the [payment flow skill](.agents/skills/review-payment-flow/SKILL.md) for changes to identity, reservations or settlement.
