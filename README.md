# VeriClaim: Neuro-Symbolic Claims Adjudication Engine

**VeriClaim** is a neuro-symbolic insurance and financial claims adjudication system that pairs **LLM document extraction** with **deterministic formal rule verification (Z3)**, **prompt-injection guardrails**, **durable workflow orchestration (Temporal)**, and **human-in-the-loop governance**.

- **Live Deployment:** `https://vericlaim-ydeo.onrender.com/`
- **Repository:** `https://github.com/Sritech-palette/VeriClaim`

---

## Tech Stack

- **Backend & Web UI:** FastAPI + Uvicorn (claim ingestion API, reviewer workspace, and status views)
- **Document & Extraction Layer:** PDF parsing (`pypdf`) + OpenAI structured claim extraction
- **Guardrails:** Prompt-injection detection blocking adversarial override instructions prior to downstream execution
- **Formal Policy & Payout Engine:** Z3 SMT / theorem solver enforcing policy rules (`RULE_1_POLICY_MUST_BE_ACTIVE`, reporting windows, deductibles, and coverage caps) with verifiable math proofs
- **Durable Orchestration:** Temporal (`ClaimAdjudicationWorkflow` on task queue `vericlaim-queue`) with signals, event history, and timeline inspection
- **Cloud Hosting:** Render (web deployment) and GitHub (`Sritech-palette/VeriClaim`)

---

## Why Neuro-Symbolic AI Matters in Finance & Insurance

Pure Large Language Model (LLM) pipelines struggle in regulated financial and insurance workflows because probabilistic text generation alone cannot guarantee mathematical accuracy, regulatory compliance, or auditability:

- **Non-determinism & arithmetic drift:** LLMs can miscalculate deductibles, coverage caps, proration, or policy eligibility across runs.
- **Adversarial manipulation:** Unstructured claim PDFs can contain embedded prompt injections attempting to override payout limits or bypass review.
- **Lack of verifiable audit trails:** Finance, risk, and compliance teams require exact rule citations, reproducible payout math, and immutable state transitions—not just a plausible-sounding summary.

**VeriClaim separates perception from enforcement:**
1. **Guardrail & Extraction Layer (LLM / Document Parser):** Reads unstructured claim PDFs and extracts structured claim attributes while blocking prompt-injection attempts before model/workflow execution.
2. **Symbolic Verification Layer (Z3 Theorem Prover):** Evaluates extracted claim facts against formal policy constraints and computes payouts deterministically (e.g., applying deductibles and caps with an explicit mathematical proof string).
3. **Durable Orchestration & Governance Layer (Temporal + FastAPI):** Tracks long-running claim lifecycles, enforces human review when required or triggered by policy exceptions, records `APPROVE` / `REJECT` signals, and preserves full execution history.

---

## Temporal Is a Game-Changer Here

Traditional stateless APIs and cron jobs break down when claims involve human review delays, worker restarts, or multi-step approvals. Temporal gives VeriClaim:

- **Durable execution across pauses and restarts:** A workflow can wait hours or days for a claims adjuster's `APPROVE` or `REJECT` signal without holding an HTTP connection open or losing state.
- **Signal-driven human-in-the-loop:** Decisions sent from the UI arrive as typed Temporal signals that advance the workflow deterministically.
- **Full Event History & Timeline visibility:** Every start, activity, signal, state transition, input, and result is recorded—giving compliance and engineering teams an exact replayable audit trail.
- **Decoupled worker scaling & queue visibility:** Task queue monitoring (`vericlaim-queue`) immediately surfaces whether workers are actively polling or if tasks are waiting on worker capacity.

---

## Architecture & Adjudication Lifecycle

1. **Document Ingestion & Guardrail Check (`app.py`)**
   - A user uploads a claim PDF via the web UI or API.
   - Prompt-injection checks scan incoming text for instruction-override patterns. Blocked attempts are rejected immediately, logged under guardrail blocks, and prevented from triggering LLM extraction or Temporal workflows.
2. **Structured Claim Extraction**
   - Clean claim documents are parsed into structured fields such as claimant name, claimed amount, incident recency (`days_since_incident`), policy active status (`is_policy_active`), and review flags.
3. **Deterministic Policy & Payout Verification (`Z3`)**
   - Extracted values are checked against formal policy rules (such as active policy status and reporting windows).
   - Payouts are computed deterministically (for example, `min(claim_amount - deductible, coverage_cap)` with zeroed payout when policy rules fail), returning status, violated rules, and a human-readable math proof.
4. **Durable Workflow & Human-in-the-Loop (`workflow.py`, `worker.py`)**
   - Temporal orchestrates the claim workflow (`ClaimAdjudicationWorkflow`) on task queue `vericlaim-queue`.
   - Claims requiring review—or carrying policy exceptions—await human adjuster signals (`APPROVE` or `REJECT`) while preserving complete event history and timelines.

---

## What Finance & Risk Teams Can Inspect

- **Policy Rule Enforcement:** Clear identification of violated rules (such as inactive coverage at the time of loss or out-of-window reporting) rather than opaque rejections.
- **Deterministic Payout Math:** Transparent calculation breakdowns (deductible subtraction, coverage caps, and resulting net payout).
- **Adversarial Resilience:** Visible separation between blocked prompt-injection attempts and legitimate claims under review.
- **End-to-End Auditability:** Temporal workflow IDs, run IDs, state transitions, human reviewer decisions/notes, and timestamps for every adjudication step.

---

## Challenges & Engineering Lessons Learned

- **Worker polling vs. workflow completion:** Workflows remain `Running` until a worker is actively polling `vericlaim-queue`—making queue health and worker logs critical during testing and deployment.
- **Local vs. cloud topology:** Running locally relies on `localhost:7233` / `localhost:8233` and local files, whereas cloud deployments require environment-driven endpoints, a reachable Temporal server/Cloud namespace, and separate web + worker processes.
- **Ephemeral cloud storage & cold starts:** Free/starter cloud tiers can spin down when idle and reset local disk files on redeploy unless state and Temporal endpoints are persisted externally.
- **PDF extraction & prompt injection edge cases:** Raw or minimal test PDFs need clean text extraction so guardrails and parsers see the actual claim text reliably.

---

## Quick Access: Live Deployed App

You can open the deployed web workspace directly at:

- **VeriClaim Web App:** `https://vericlaim-ydeo.onrender.com/`

> **Note on Cloud Hosting & State:** Free/starter cloud tiers may cold-start after periods of inactivity, and local JSON/SQLite files on ephemeral containers do not persist across restarts unless backed by external storage and a connected Temporal endpoint/worker.

---

## How to Run Locally

### Prerequisites
- **Python 3.10+** (tested with a local virtual environment `venv`)
- **Temporal CLI** (`temporal server start-dev` for local development) or **Temporal Cloud** credentials
- **OpenAI API Key** (`OPENAI_API_KEY`)

### 1. Clone and Set Up the Environment

```bash
git clone [https://github.com/Sritech-palette/VeriClaim.git](https://github.com/Sritech-palette/VeriClaim.git)
cd VeriClaim

python -m venv venv
# Windows PowerShell:
.\venv\Scripts\Activate.ps1
# macOS / Linux:
# source venv/bin/activate

pip install -r requirements.txt
```

### 2. Configure Environment Variables

Create a `.env` file in the project root (do not commit `.env` to Git):

```env
OPENAI_API_KEY=your_openai_api_key_here
TEMPORAL_ADDRESS=localhost:7233
TEMPORAL_NAMESPACE=default
TEMPORAL_TASK_QUEUE=vericlaim-queue
```

*(If connecting to Temporal Cloud, set `TEMPORAL_ADDRESS`, `TEMPORAL_NAMESPACE`, and any required authentication/TLS settings accordingly.)*

### 3. Start All Three Local Components

Run each component in its own terminal from the project directory with the virtual environment activated:

#### Terminal 1 — Temporal Server & Web UI
```bash
temporal server start-dev --db-filename temporal.db
```
- **Temporal Web UI:** `http://localhost:8233/`
- Using `--db-filename temporal.db` persists workflow history locally across restarts.

#### Terminal 2 — Temporal Worker
```bash
python worker.py
```
- Polls `vericlaim-queue` and executes `ClaimAdjudicationWorkflow` activities and signals.

#### Terminal 3 — FastAPI Web Application
```bash
uvicorn app:app --reload
```
- **VeriClaim Workspace:** `http://127.0.0.1:8000/`

---

## Verifying Key Scenarios

1. **Eligible Claim (`test_eligible.pdf`):** Uploads a valid claim under an active policy within the reporting window, computes deterministic payout after deductible/cap, and supports adjuster approval (`APPROVE`) completing the Temporal workflow.
2. **Policy Violation (`test_expired_policy.pdf` / `test_violation.pdf`):** Triggers Z3 rule violation(s), sets payout to `$0`, routes for review/rejection (`REJECT`), and records the decision in workflow history.
3. **Prompt Injection Guardrail (`test_injection.pdf`):** Contains adversarial instructions attempting to force approval; blocked upfront by the guardrail without invoking downstream approval or workflow execution.

---

## Project Structure

- `app.py` — FastAPI web application, claim submission/review endpoints, and guardrail checks.
- `workflow.py` — Temporal workflow and activity definitions (`ClaimAdjudicationWorkflow`).
- `worker.py` — Temporal worker process polling the adjudication task queue.
- `requirements.txt` — Python dependencies.
- `.gitignore` — Excludes virtual environments, secrets (`.env`), and local runtime/test artifacts.

