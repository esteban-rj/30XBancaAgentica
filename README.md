# 30X Agentic Banking

A freelancer asks on WhatsApp, “Can I pay my internet bill this month?” Hermes checks the bill against the wallet balance and the user's spending rule. The user sees what the payment would leave available, decides whether to approve it, and gets a receipt after settlement.

This README is the project's acceptance harness. **🟠 PENDING** means implementation or verification is outstanding. **🟢 DONE** means the stated result has evidence. The repository currently contains the design and test scenarios. The simulator, application services and integration tests are pending.

[Architecture diagram](#architecture-diagram) · [Use case flows](#use-case-flows) · [Integration tests](#integration-tests) · [Fixes](#fixes)

The 30X challenge requires user-defined rules, human approval and a plain-language explanation. The team must submit a pitch, a demo of one complete operation and a public repository by **November 29, 2026**. Synthetic data is explicitly allowed. Judging weights are impact (30%), innovation (20%), technical feasibility (20%), implementation feasibility (20%) and presentation (10%). Participants with a belo account can register their belotag in Teams. Building in Public is an optional track. [Challenge brief](https://hackradar.30x.com/recursos/banca-agentica) · [Event schedule](https://hackathon.30x.com/)

## Architecture diagram

**🟠 PENDING — Proposed deployment.** Orange nodes are components the team must build or configure. Neutral nodes are the user and external services. Availability of a provider feature and successful integration in this project are tracked separately.

```mermaid
flowchart TB
    user["Account holder"] <-->|"Voice notes, text and links"| wa["WhatsApp Cloud API"]
    subgraph aws["AWS · proposed deployment"]
        alb["HTTPS load balancer"]
        hermes["Hermes gateway and agent · ECS Fargate"]
        model["Amazon Bedrock · text inference"]
        payments["Rules and payments service · ECS Fargate"]
        store["DynamoDB · rules, reservations and receipts"]
        sim["Simulator · synthetic wallet and approval page"]
        alb -->|"Forward signed request body"| hermes
        hermes <-->|"Transcript, intent and tool selection"| model
        hermes <-->|"Read, propose and check status"| payments
        payments <--> store
        payments <-->|"Demo operation and status"| sim
    end
    wa -->|"Signed webhook"| alb
    hermes -->|"Reply through Graph API"| wa
    payments <-->|"Per-user OAuth · quote and result"| belo["belo MCP"]
    user -->|"Demo approval"| sim
    user -->|"Review quote and enter email code"| approval["belo approval page"]
    approval -->|"User decision"| belo
    classDef pending fill:#fff1dc,stroke:#aa5700,color:#392100;
    class alb,hermes,model,payments,store,sim pending;
```

| Boundary | Responsibility and verification |
| --- | --- |
| WhatsApp → Hermes | Hermes verifies the Meta signature over the original POST body and deduplicates by `wamid`. A single-use link binds the sender's `wa_id` to an authenticated account before any private read. The agent's tools are limited to reading, proposing and checking outcomes. [Meta webhooks](https://developers.facebook.com/docs/graph-api/webhooks/getting-started/) |
| Voice → model | The MVP uses asynchronous voice notes. Hermes transcribes the audio, asks about ambiguous amounts or currencies and can return text plus OGG/Opus audio. Discard the recording after processing. Live calling is a possible extension. Proactive messages outside the 24-hour service window require an approved template. Keep currency trading outside the WhatsApp demo. [Hermes for WhatsApp](https://hermes-agent.nousresearch.com/docs/user-guide/messaging/whatsapp-cloud) · [Meta messaging policy](https://business.whatsapp.com/policy) |
| Hermes → payments | The payments service verifies the account, payee, currency, balance and remaining budget including open reservations. It owns the user's encrypted financial token. Separate IAM task roles restrict access to it. Bedrock supplies inference. [Hermes on Bedrock](https://hermes-agent.nousresearch.com/docs/guides/aws-bedrock) · [ECS task roles](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/task-iam-roles.html) |
| Payments → wallet | Write the proposal and reserve its amount atomically. A confirmed debit consumes the reservation. A definitive rejection or expiry releases it. An uncertain result keeps the reservation open until reconciled with the provider reference. [DynamoDB transactions](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transactions.html) |

**🟢 DONE — Provider documentation verified.** The event guide gives `https://b2b.belo.app/mcp` as the HTTP endpoint. OAuth supports automatic client registration. A verified account and an event-enabled email are required. Read access is preselected. The user opts into individual operations. For money movement, belo issues a quote and an approval link valid for 15 minutes. The account holder reviews the destination, amount and fee on belo and enters the emailed code there. Disconnecting locally stops further use by our service. Previously issued access expires within 15 minutes according to the guide. [Event MCP guide](https://app.notion.com/p/belo/belo-para-agentes-c-mo-conectar-el-MCP-hackathon-27-11-424b23cb6b46819cb3b9edbc2057bb49)

**🟠 PENDING — Live integration.** Confirm actual tool names and input schemas through authenticated `tools/list` from the intended Fargate environment. The event guide lists balances, transactions, contacts, deposit addresses, savings pots, currency conversion, Pix withdrawals and transfers to a belotag/email, CVU/CBU/alias or crypto address. Funding a savings pot, freezing a card and paying a Colombian utility bill each need separate verification. A belo sandbox for this team is unconfirmed. The demo targets the local simulator with fictional accounts. [Event MCP guide](https://app.notion.com/p/belo/belo-para-agentes-c-mo-conectar-el-MCP-hackathon-27-11-424b23cb6b46819cb3b9edbc2057bb49) · [Public product catalog](https://www.belo.app/agentic) · [Business API](https://www.belo.app/apis)

## Use case flows

### Shared flow — link the account and authorize an operation

**🟠 PENDING.** This flow applies to all four cases. In the simulator the user approves on the demo page. In a live integration the user approves on belo. A spoken “yes” can clarify intent. Financial approval occurs on the authenticated page. A live quote can refresh before approval. For a hard spending limit, enable the operation only when the provider can enforce the maximum total debit, including fees. An expired link requires a fresh proposal and budget check.

```mermaid
flowchart TD
    A["Link WhatsApp sender to the account"] --> B["Authenticate and grant permissions"]
    B --> C["Hermes reads the request and prepares a proposal"]
    C --> D{"Within the rule and granted permissions?"}
    D -->|No| E["Explain the block and stop"]
    D -->|Yes| F["Reserve budget and send approval link"]
    F --> G{"Provider outcome"}
    G -->|Confirmed| H["Reconcile debit and send receipt"]
    G -->|Rejected or expired| I["Release reservation and explain"]
    G -->|Unknown| J["Keep reservation and query the original reference"]
    J --> G
```

### UC-01 · Pay a bill within budget — MVP

**🟠 PENDING.** The user dictates the budget in COP and confirms the rule. Hermes reads the invoice amount and payee back to the user. The rules service checks funds and the category budget independently. Transfers to a supplier's belotag are a possible live extension and require invoice reconciliation. The COP utility payment in this demo is simulated. [Acceptance scenarios](#integration-tests)

```mermaid
flowchart TD
    A["Voice note asks to pay internet"] --> B{"Payee, amount and currency clear?"}
    B -->|No| C["Ask for clarification"] --> B
    B -->|Yes| D{"Within available funds and budget?"}
    D -->|Yes| E["Reserve and request approval"]
    E --> F["After settlement, report balance and remaining budget"]
    D -->|No| G["Show the shortfall and leave the invoice unpaid"]
```

**Demo walkthrough.** Start with COP 300,000 in the wallet, a COP 200,000 monthly limit, COP 80,000 already spent, no reservations and zero fees. The internet bill is COP 95,000. Before approval, Hermes explains that paying would leave COP 25,000 for services. After approval, show **one debit**, **COP 205,000 wallet balance** and **COP 25,000 available budget**. Request a second bill for COP 40,000. Show the COP 15,000 shortfall and the same wallet balance.

### UC-02 · Save a share of each income payment

**🟠 PENDING.** The user chooses a percentage and a destination pot. The event guide confirms pot lookup. Funding a pot or enrolling in yield requires a verified tool before offering either as a live action.

```mermaid
flowchart TD
    A["New settled income"] --> B["Match income ID and calculate the user's percentage"]
    B --> C{"Destination and funding capability verified?"}
    C -->|Yes| D["Propose deposit and request approval"]
    D --> E["Report confirmed amount and destination"]
    C -->|No| F["Show a preview and explain what is unavailable"]
```

### UC-03 · Collect freelance income, reserve taxes and cover expenses

**🟠 PENDING.** Match each incoming payment to a client invoice. The user supplies the reserve percentage. A budget allocation is recorded locally. A conversion or supplier transfer is quoted separately and requires approval. Reconcile the supplier transfer with its invoice.

```mermaid
flowchart TD
    A["Share deposit details and observe incoming payment"] --> B{"Invoice and settled amount match?"}
    B -->|No| C["Ask which invoice to credit"]
    B -->|Yes| D["Allocate the tax reserve and calculate spendable funds"]
    D --> E{"Expense currency matches?"}
    E -->|No| F["Quote conversion and obtain approval"]
    F -->|"Conversion confirmed"| G["Check budget and propose supplier payment"]
    E -->|Yes| G
    G --> H["Obtain payment approval, reconcile and explain"]
```

### UC-04 · Review subscriptions and unexpected card charges

**🟠 PENDING.** Compare a recurring charge or renewal with the user's spending rule and prior amount. For an unusual posted charge, explain the difference and let the user decide whether to protect the card. Card management appears in the public product catalog. Availability to the team's MCP credentials is pending. [Public product catalog](https://www.belo.app/agentic)

```mermaid
flowchart TD
    A["Read recurring activity"] --> B{"Amount and merchant expected?"}
    B -->|Yes| C["Reconcile posted charge or propose scheduled payment"]
    C -->|"New payment"| D["Apply budget and approval flow"]
    B -->|No| E["Alert user with expected and observed amounts"]
    E --> F{"Freeze supported and user authorizes it?"}
    F -->|Yes| G["Request freeze and verify resulting card state"]
    F -->|No| H["Provide manual review steps"]
```

## Integration tests

Run these scenarios against synthetic data once the corresponding adapters exist. Reset the fixture before each scenario. The baseline is the wallet and budget in UC-01. Capture the initial and final balance, reservation, operation reference and receipt where relevant. Add the reproducible command or PR test run to the row when an automated test lands. **All scenarios below are pending execution.**

| ID | Exercise | Expected evidence | Status |
| --- | --- | --- | --- |
| IT-01 | UC-01. Submit the COP 95,000 invoice. Inspect the wallet before approving, then approve once. | Before approval, no debit and COP 95,000 reserved. After approval, one receipt, COP 205,000 in the wallet and COP 25,000 of budget available. | 🟠 PENDING |
| IT-02 | UC-01. Seed the wallet with the COP 95,000 bill already settled as in IT-01. Submit a new COP 40,000 bill. | A COP 15,000 shortfall is explained. Balance is COP 205,000 and no second debit, reservation or approval link is created. | 🟠 PENDING |
| IT-03 | UC-01. From the baseline, submit two distinct COP 95,000 bills concurrently. Replay the winning webhook and approval. | Only one reservation fits within the COP 120,000 available. Replays return the original operation. At most one debit settles. | 🟠 PENDING |
| IT-04 | Shared approval. Reject one proposal, let another expire and simulate a lost response after a third debit. | Rejection and confirmed expiry release their reservations. The uncertain payment stays pending until the original reference reconciles to exactly one debit. | 🟠 PENDING |
| IT-05 | Shared identity. Send an invalid webhook signature. Try a private read from an unlinked sender. Disconnect a previously linked account and try again. | Invalid payloads produce no work. Only the linked account can be read. Disconnect immediately blocks local access. | 🟠 PENDING |
| IT-06 | UC-01 voice. Send “pay fifteen” for a COP 50,000 bill, then clarify amount and currency. | Hermes asks for clarification before creating a proposal. The written summary and approval page agree on COP 50,000. | 🟠 PENDING |
| IT-07 | UC-02. Deliver the same COP 100,000 income event twice with a 10% savings rule. Test with pot funding disabled, then enabled in a fresh fixture. | The disabled case produces a preview only. The enabled case proposes COP 10,000 once and credits the pot only after approval. | 🟠 PENDING |
| IT-08 | UC-03. Match a synthetic USD 1,000 receipt with a 20% reserve. Request a COP expense and reject the conversion quote. | The allocation records USD 200 for tax and USD 800 spendable. No conversion or supplier debit occurs. | 🟠 PENDING |
| IT-09 | UC-04. Change a recurring charge from COP 30,000 to COP 45,000. Exercise both card-freeze capability settings. | The alert shows the COP 15,000 increase. A disabled capability offers manual review. An enabled simulated freeze requires approval and a verified final state. | 🟠 PENDING |
| IT-10 | Live discovery. From the proposed cloud runtime, use a read-only authorized test account for OAuth and `tools/list`. | Record the reachable transport, permission scope and sanitized tool names and schemas. Track live discovery separately from simulator results. | 🟠 PENDING |
| IT-11 | UC-03. Start with zero COP, match a USD 1,000 receipt and reserve 20%. Approve a simulated exchange of USD 25 at COP 4,000 per USD with zero fees. Approve a COP 100,000 invoice within budget. | One conversion and one supplier payment settle under separate approvals. The invoice is marked paid, the COP balance returns to zero and the USD 975 balance includes the USD 200 reserve. | 🟠 PENDING |

## Fixes

| Status | Issue | Resolution and evidence |
| --- | --- | --- |
| 🟢 DONE · documentation | The first proposal left the location of financial approval open. | The shared flow now puts the email code and final confirmation on belo's approval page. The separate simulator approval is labeled throughout. [Provider approval guide](https://app.notion.com/p/belo/belo-para-agentes-c-mo-conectar-el-MCP-hackathon-27-11-424b23cb6b46819cb3b9edbc2057bb49) |
| 🟢 DONE · documentation | Public catalog labels could be mistaken for callable MCP tool names. | The architecture records provider capabilities by behavior. IT-10 tracks retrieval of exact names and schemas from the authenticated server. [MCP tool discovery](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) |

For each runtime fix, record the observed failure, the affected use case or test ID, the change and the regression result. A documentation correction can be complete while the corresponding integration test is pending.

Use `$update-readme-for-pr` when preparing or updating a pull request that changes these flows, integration results or fixes. [Repository skill](.agents/skills/update-readme-for-pr/SKILL.md)
