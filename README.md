# 30X Agentic Banking

A freelancer asks whether they can pay their internet bill. The agent shows the amount left in the services budget, the account holder approves or rejects the proposal, and the wallet issues a receipt. The demo uses synthetic funds.

[Architecture diagram](#architecture-diagram) · [Use case flows](#use-case-flows) · [Integration tests](#integration-tests) · [Fixes](#fixes) · [Agent guidelines](AGENTS.md) · [WhatsApp setup](docs/whatsapp.md) · [Connect your belo account](docs/belo-local.md) · [Pitch](docs/submission.md)

| Status | Scope |
| --- | --- |
| 🟢 DONE | Four synthetic banking scenarios, owner approval page, signed WhatsApp webhook on AWS and the Meta `messages` field subscription. |
| 🟠 PENDING | Confirm a spoken balance query on WhatsApp, hosted owner sign-in, provider consent and live financial operations. |

## Run the demo

Use Python 3.9 or later from the repository root.

```sh
python3 -m banking.server
```

Open the one-time sign-in URL printed in the terminal. The service listens on `127.0.0.1:8080` and stores the synthetic wallet in `var/demo.sqlite3`. Each fixture covers one simulated monthly budget period. Use `--db PATH` for a separate wallet or `--port PORT` for a different listener. Restart the service to issue a fresh owner sign-in link.

1. Select **Check budget** for the default COP 95,000 internet bill. Review the fee and remaining budget.
2. Select **Approve payment** and open the receipt in **Activity**. The opening wallet holds COP 300,000. The monthly limit is COP 200,000 with COP 80,000 already spent.
3. Enter COP 40,000 as a second bill. Review the shortfall. Use **Monthly spending rule** to change the limit or **Savings, income and card controls** to try the other scenarios.

## Architecture diagram

```mermaid
flowchart TB
    user["Account holder"] -->|"Text or voice note"| meta["WhatsApp Cloud API"]
    gateway["WhatsApp gateway"]
    gateway <-->|"Voice note to text"| hermes["Hermes · Spanish speech recognition"]
    hermes -.->|"Optional recorded audio"| openai["OpenAI Transcriptions API"]
    hermes -.->|"Text intent"| bedrock["Amazon Bedrock"]
    gateway -.->|"Optional voice transcription"| sol["Sol AI"]
    gateway -->|"Authenticated read or proposal"| bank["Rules and payments service"]
    user -->|"One-time local sign-in"| ui["Owner approval page"]
    ui -->|"Review, approve or reject"| bank
    bank --> sqlite["SQLite synthetic wallet"]
    subgraph aws["AWS dev · us-east-2"]
        cluster["ECS cluster, ECR, logs, VPC and bounded roles"]
        api["Regional API Gateway HTTPS and VPC link"]
        tasks["Internal load balancer and Fargate services"]
        api --> tasks
        db["DynamoDB payments table"]
        cluster --> tasks
        tasks -.-> db
    end
    meta -->|"Verification and signed events"| api
    tasks -->|"/whatsapp/webhook"| gateway
    tasks -->|"Owner and payment routes"| bank
    bank -.->|"User OAuth and quote"| belo["belo MCP"]
    mac["Mac · local belo connector"] -->|"Outbound HTTPS poll and result"| api
    mac -->|"Read account balances"| belo
    user -.->|"Live quote and email code"| review["belo approval page"]
    review -.-> belo
    classDef done fill:#d7f3e4,stroke:#226749,color:#163826;
    classDef pending fill:#fff1dc,stroke:#aa5700,color:#392100;
    class gateway,hermes,bank,sqlite,ui,cluster,db,api,tasks done;
    class review,belo,sol,bedrock,openai pending;
```

| Boundary | Status |
| --- | --- |
| Wallet owner | 🟢 DONE · A single-use sign-in link opens a local HttpOnly session. Browser mutations require its CSRF token. The gateway can read and propose. Only the owner can decide. |
| Money and storage | 🟢 DONE · SQLite stores the local demo. The DynamoDB adapter supports conditional reservations and settlement across hosted replicas. A pending approval reserves budget. Rejection or expiry releases it. An uncertain outcome retains the reservation until reconciliation. |
| WhatsApp and voice | 🟢 DONE · Signed voice notes reach the paired gateway and WhatsApp delivers text replies. The gateway image includes local Spanish speech recognition. Payment proposals require written details. 🟠 PENDING · Confirm the spoken balance query on the paired phone and verify optional Sol voice replies. |
| AWS | 🟢 DONE · GitHub Actions assumes the dev Terraform role from the protected environment on main in Ohio. API Gateway routes HTTPS through a private VPC link and internal load balancer to the gateway and payments tasks on Fargate. ECS uses ECR images, scoped task roles, CloudWatch Logs and DynamoDB. 🟠 PENDING · Complete a hosted owner sign-in. |
| belo | 🟢 DONE · Read-only MCP discovery and owner OAuth with PKCE, a single-use session-bound callback and scoped token storage. 🟠 PENDING · Sandbox consent and authenticated discovery from Fargate, provider-supported quotes, approval and settlement. |
| Local belo connector | The Mac receives the OAuth callback and reads balances. The paired phone selects the connector in WhatsApp. 🟠 PENDING · Confirm a provider balance on the owner's phone. [Cloud and local flow](#read-your-belo-balance-from-whatsapp) |

The challenge accepts synthetic data and requires user-defined rules, human approval and a plain-language explanation. The submission includes a pitch, a complete operation and a public repository. [Challenge brief](https://hackradar.30x.com/recursos/banca-agentica) · [Event schedule](https://hackathon.30x.com/)

### Connect the gateway

The paired phone uses the synthetic wallet by default. To make `saldo` or `balance` read your belo account, authorize the local connector on your Mac and link it from your paired phone. [Connect your belo account](docs/belo-local.md)

Follow the [WhatsApp test-number setup](docs/whatsapp.md) for Meta registration and AWS deployment. Once the webhook is connected, [pair your phone and test text and voice](docs/whatsapp.md#pair-your-phone-and-test-text-and-voice).

Set the same `BANK_SERVICE_TOKEN` in both process environments before starting the services. The local demo uses a single linked wallet. Set the following variables for the gateway.

| Setting | Value |
| --- | --- |
| `GATEWAY_DB` | Persistent SQLite file for the paired sender, invitations and deliveries, e.g. `var/channel.sqlite3`. |
| `BANK_API_URL`, `BANK_PUBLIC_URL` | For a same-machine demo, `http://127.0.0.1:8080` for both. A phone requires its own reachable, authenticated approval surface. |
| `WHATSAPP_CLOUD_PHONE_NUMBER_ID`, `WHATSAPP_CLOUD_ACCESS_TOKEN` | Application's Meta phone ID and API access token. |
| `WHATSAPP_CLOUD_APP_SECRET`, `WHATSAPP_CLOUD_VERIFY_TOKEN`, `WHATSAPP_GRAPH_VERSION` | Meta signing secret, webhook verification token and configured Graph API version. |
| `HERMES_PYTHON`, `HERMES_SOURCE_ROOT` | Interpreter and trusted installed Hermes checkout. The gateway image includes the multilingual Whisper tiny model and a Spanish configuration for offline CPU transcription. |
| `HERMES_BEDROCK_MODEL` | Optional Bedrock model accessible to the Hermes runtime. |
| `GATEWAY_STT_PROVIDER`, `OPENAI_TRANSCRIPTION_API_KEY` | Select `openai` to have Hermes send a linked sender's voice note to OpenAI's `gpt-transcribe` with a Spanish language hint. A recognized balance request uses the wallet selected by the paired sender. |
| `GATEWAY_STT_PROVIDER`, `SOL_API_KEY` | For Sol transcription, select `sol`, install `ffmpeg` on PATH and run `python -m pip install buildsol==0.1.1` in a Python 3.10+ gateway environment. |

```sh
python3 -m gateway link WHATSAPP_SENDER_ID
python3 -m gateway serve
```

Send `link CODE` from the paired number. Send `pay Internet COP 95000`, `balance` or `status OPERATION_ID`. The gateway listens on `127.0.0.1:8081` by default. Meta uses `GET /whatsapp/webhook` for verification and signed `POST /whatsapp/webhook` for delivery. Revoke the binding with `python3 -m gateway disconnect`. [Meta webhooks](https://developers.facebook.com/docs/graph-api/webhooks/getting-started/) · [Hermes WhatsApp support](https://hermes-agent.nousresearch.com/docs/user-guide/messaging/whatsapp-cloud) · [Hermes on Bedrock](https://hermes-agent.nousresearch.com/docs/guides/aws-bedrock) · [Sol API](https://www.buildsol.ai/docs)

For Colombian Spanish, send `vincula CODE`, then `saldo` or `paga Energía Bogotá COP 95.000`. After a voice request, type the payee, amount and currency to create a proposal. Open the owner page to approve it.

### Discover belo capabilities

With an authorized read-only `BELO_ACCESS_TOKEN` in the payments process environment, run `python3 -m banking.belo`. The command initializes an MCP session at `https://b2b.belo.app/mcp`, lists tools and prints their names. The event guide lists balances, transactions, contacts, deposit addresses, savings pot lookup, conversions and transfers. Live utility payments, pot funding and card freezing require separate capability verification. [Event MCP guide](https://app.notion.com/p/belo/belo-para-agentes-c-mo-conectar-el-MCP-hackathon-27-11-424b23cb6b46819cb3b9edbc2057bb49) · [MCP tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)

A registered public client can run the same read-only consent flow locally with `python3 -m banking.belo_oauth --client-id CLIENT_ID`. Register the exact loopback redirect `http://127.0.0.1:8765/callback` for that client. If the sandbox administrator permits dynamic registration, `python3 -m banking.belo_oauth --register REDIRECT_URI` registers a public client and prints its ID. Confirm with belo which account and endpoint are approved for sandbox use. The current adapters use the published `b2b.belo.app` resource and `bifrost.belo.app` issuer.

### Plan the AWS foundation

The **payments** and **whatsapp** workflow modes use a regional API Gateway HTTP API, a private VPC link, an internal load balancer and Fargate. The internal load balancer uses AWS's defensive HTTP desync mitigation mode. AWS provides the phone-accessible HTTPS endpoint. The **images** mode publishes both containers to ECR. **foundation** manages the shared infrastructure. Use the deployed component set on later runs. The **whatsapp** mode includes payments. Image publishing and development secret initialization can occur before the Terraform plan.

The CloudFormation bootstrap grants the extra regional API Gateway permissions. An administrator can update the existing stack from a checkout of the current project in AWS CloudShell. Review the change set for the new API Gateway managed policy and its attachment to the dev deployment role, then execute it.

```sh
aws cloudformation deploy --region us-east-2 \
  --stack-name banca-30x-dev-deploy-role \
  --template-file infra/iam/terraform-deploy-role.json \
  --capabilities CAPABILITY_NAMED_IAM --no-execute-changeset
```

In the CloudFormation console, open **banca-30x-dev-deploy-role → Change sets**, select the newly created change set, review and choose **Execute**. Once it completes, use **Deploy AWS dev** with **payments** to provision the wallet. An authorized operator can retrieve the owner key from the `BANK_OWNER_SECRET` field of `30x-banca-dev-payments-runtime` in Ohio Secrets Manager. The gateway uses its own limited service credential.

For hosted belo consent, register the deployed URL followed by `/belo/callback` with the sandbox provider. Set the public `BELO_CLIENT_ID` as a GitHub dev variable, rerun the deployed component mode, sign in to the hosted wallet and choose **Connect belo**.

Choose **List tools** after consent. To check the documented `account.balances` operation, enter that exact name in the owner form. The service checks the current authenticated schema and read-only annotation before requesting a balance and displays confirmation only. [belo agent capabilities](https://www.belo.app/agentic)

Run **Deploy AWS dev** on `main` with **apply** cleared to inspect the Terraform plan. This initializes the remote state bucket. Select **apply** to provision the planned development resources. The workflow permits additive changes and retained ECS task revisions and blocks resource deletion. [Deployment workflow](.github/workflows/deploy-dev.yml)

Use the [deployment role template](infra/iam/terraform-deploy-role.json) and [Terraform root](infra/terraform) for the dedicated dev account in `us-east-2`. GitHub expects environment `dev`, branch `main` and variables `AWS_ROLE_ARN` and `AWS_REGION`. The [identity workflow](.github/workflows/verify-aws-access.yml) is manually dispatched. The state bootstrap creates or verifies the versioned S3 bucket and configures encryption and public-access blocking.

With an authorized AWS session, Terraform 1.10+ and `AWS_ACCOUNT_ID` set to the intended test account, the following commands prepare remote state and produce a plan:

```sh
state_bucket=$(bash infra/terraform/bootstrap-state.sh "$AWS_ACCOUNT_ID") || exit 1
backend_config=$(mktemp) || exit 1
trap 'rm -f "$backend_config"' EXIT
printf 'bucket = "%s"\nallowed_account_ids = ["%s"]\n' "$state_bucket" "$AWS_ACCOUNT_ID" > "$backend_config"
terraform -chdir=infra/terraform init -backend-config="$backend_config" &&
  TF_VAR_aws_account_id="$AWS_ACCOUNT_ID" terraform -chdir=infra/terraform plan
```

## Use case flows

### Read your belo balance from WhatsApp

The account holder completes consent in a browser on the same Mac as the connector. AWS receives a balance only after a linked WhatsApp sender asks for it. The Mac initiates both HTTPS calls to AWS. [Mac setup and verification](docs/belo-local.md)

```mermaid
sequenceDiagram
    actor Phone as Paired WhatsApp user
    participant AWS as AWS WhatsApp gateway
    participant Mac as Mac connector
    participant Browser as Browser on the Mac
    participant Belo as belo OAuth and MCP
    Mac->>Browser: Open read-only authorization
    Browser->>Belo: Sign in and approve account access
    Belo-->>Browser: Redirect to the loopback callback
    Browser->>Mac: Return the single-use code
    Mac->>Belo: Exchange code using PKCE
    Belo-->>Mac: Read-only access token
    Mac-->>Phone: Owner copies the pairing command from Terminal
    Phone->>AWS: Send conecta belo with the pairing digest
    Phone->>AWS: Send saldo by text or voice
    AWS->>AWS: Verify the sender and its connector binding
    alt Connector online and authorized
        Mac->>AWS: Poll for a balance request
        AWS-->>Mac: Request ID
        Mac->>Belo: Call belo_get_balances from the authenticated catalog
        Belo-->>Mac: Account balances
        Mac->>AWS: Return currency and amount for this request
        AWS-->>Phone: Send the belo balances by text
    else Connector offline or balance unavailable
        AWS-->>Phone: Report that the real balance is unavailable
    end
```

### Shared flow — identity and approval

🟢 DONE · Local owner sign-in, account binding, reservations, approval, rejection, expiry and synthetic reconciliation. 🟠 PENDING · Hosted owner sign-in verification, sandbox belo consent and settlement. Live quotes expire after 15 minutes. The user reviews the total, destination and fee and enters the email code on belo's approval page.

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
| IT-10 | Authorized belo OAuth and tool discovery from Fargate | 🟠 PENDING |
| IT-11 | Synthetic exchange and separately approved supplier invoice | 🟢 DONE |
| IT-12 | Public WhatsApp verification challenge, signed empty event and rejection of an unsigned event | 🟢 DONE |
| IT-13 | Pair a verified phone, read the synthetic balance by text and repeat the request with a WhatsApp voice note | 🟠 PENDING |
| IT-14 | Send a new WhatsApp voice note through OpenAI transcription and receive the demo balance | 🟠 PENDING |
| IT-15 | Authorize belo on the Mac, opt in from the paired WhatsApp number and compare the reply to the same account in belo | 🟠 PENDING |

## Fixes

| Status | Work |
| --- | --- |
| 🟢 DONE | Scope financial approvals to the owner page or the provider-hosted quote. |
| 🟢 DONE | Distinguish provider catalog entries from authenticated MCP capabilities. |
| 🟢 DONE | Use a shared operation reference for repeated proposals and receipts. |
| 🟢 DONE | Support Meta's HTTPS verification challenge through the private load balancer. |
| 🟢 DONE | Bundle the Spanish transcription runtime and recognize punctuation in spoken balance queries. |
| 🟠 PENDING | Verify a spoken balance reply on the paired phone and provider callbacks in the test environment. |
| 🟢 DONE | The Mac completes loopback consent with `account:read` and recognizes the read-only `belo_get_balances` tool in the authenticated catalog. |
| 🟠 PENDING | Confirm the live WhatsApp balance reply with the account holder. |

Use the [README skill](.agents/skills/update-readme-for-pr/SKILL.md) when a PR changes the harness. Use the [payment flow skill](.agents/skills/review-payment-flow/SKILL.md) for changes to identity, reservations or settlement.
