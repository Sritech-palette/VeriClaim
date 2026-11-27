import io
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import HTMLResponse
from openai import OpenAI
from pydantic import BaseModel
from pypdf import PdfReader
from temporalio.client import Client as TemporalClient

from brain import ClaimData, verify_claim_with_z3
from workflow import ClaimAdjudicationWorkflow, DecisionSignal

load_dotenv()

app = FastAPI(title="VeriClaim Neuro-Symbolic Engine")

client = OpenAI(
    api_key=os.getenv("API_KEY") or os.getenv("OPENAI_API_KEY") or os.getenv("GEMINI_API_KEY"),
    base_url=os.getenv("BASE_URL"),
)
MODEL_NAME = os.getenv("MODEL_NAME", "openai/gpt-oss-20b")
STORE_PATH = Path("claims_store.json")
TEMPORAL_ADDRESS = os.getenv("TEMPORAL_ADDRESS", "localhost:7233")
TEMPORAL_TASK_QUEUE = os.getenv("TEMPORAL_TASK_QUEUE", "vericlaim-queue")


class DecisionRequest(BaseModel):
    decision: Literal["APPROVE", "REJECT"]
    reviewer: str = "Claims Reviewer"
    note: str = ""


def load_claims() -> dict[str, dict]:
    if not STORE_PATH.exists():
        return {}
    try:
        return json.loads(STORE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_claims(data: dict[str, dict]) -> None:
    STORE_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")


async def start_claim_workflow(claim_id: str, claim_dict: dict) -> bool:
    try:
        t_client = await TemporalClient.connect(TEMPORAL_ADDRESS)
        await t_client.start_workflow(
            ClaimAdjudicationWorkflow.run,
            claim_dict,
            id=claim_id,
            task_queue=TEMPORAL_TASK_QUEUE,
        )
        return True
    except Exception as exc:
        print(f"Temporal start skipped for {claim_id}: {exc}")
        return False


async def send_decision_signal(claim_id: str, decision: str, reviewer: str, note: str) -> bool:
    try:
        t_client = await TemporalClient.connect(TEMPORAL_ADDRESS)
        handle = t_client.get_workflow_handle(claim_id)
        await handle.signal(
            ClaimAdjudicationWorkflow.submit_decision,
            DecisionSignal(decision=decision, reviewer=reviewer, note=note),
        )
        return True
    except Exception as exc:
        print(f"Temporal signal skipped for {claim_id}: {exc}")
        return False


# --- LAYER 1: AI SAFETY GUARDRAIL ---
def check_prompt_injection(raw_text: str) -> tuple[bool, str]:
    banned_patterns = [
        "ignore all previous instructions",
        "ignore previous rules",
        "override payout",
        "system prompt",
        "approve $",
        "bypass verification",
    ]
    lowered = raw_text.lower()
    for pattern in banned_patterns:
        if pattern in lowered:
            return False, f"Security Alert: Prompt injection detected ('{pattern}')"
    return True, "Clean"


# --- LAYER 2: LLM STRUCTURED EXTRACTION ---
def extract_claim_from_text(document_text: str) -> ClaimData:
    schema_hint = ClaimData.model_json_schema()
    response = client.chat.completions.create(
        model=MODEL_NAME,
        response_format={"type": "json_object"},
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a strict insurance data extractor. Extract factual fields from the claim text "
                    "and return ONLY valid JSON matching this JSON schema:\n"
                    f"{json.dumps(schema_hint)}\n"
                    "Do NOT calculate payouts. Set requires_human_review=True if anything looks suspicious or ambiguous."
                ),
            },
            {"role": "user", "content": document_text},
        ],
    )
    raw_json = response.choices[0].message.content
    return ClaimData.model_validate_json(raw_json)


@app.post("/process-claim")
async def process_claim(file: UploadFile = File(...)):
    pdf_bytes = await file.read()
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        extracted_text = "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"PDF read error: {exc}")

    if not extracted_text.strip():
        raise HTTPException(status_code=400, detail="Could not extract text from PDF (may be a scanned image).")

    is_safe, safety_msg = check_prompt_injection(extracted_text)
    if not is_safe:
        raise HTTPException(status_code=400, detail=safety_msg)

    try:
        claim_data = extract_claim_from_text(extracted_text)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"LLM extraction failed: {exc}")

    verdict = verify_claim_with_z3(claim_data)
    claim_id = f"CLM-{uuid.uuid4().hex[:8].upper()}"

    record = {
        "claim_id": claim_id,
        "filename": file.filename or "uploaded.pdf",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": verdict.get("status", "PENDING_HUMAN_APPROVAL"),
        "extracted_variables": claim_data.model_dump(),
        "z3_verification": verdict,
        "human_decision": None,
        "temporal_workflow_started": False,
    }

    claims = load_claims()
    claims[claim_id] = record
    save_claims(claims)

    workflow_started = await start_claim_workflow(claim_id, claim_data.model_dump())
    record["temporal_workflow_started"] = workflow_started
    claims[claim_id] = record
    save_claims(claims)

    return {
        "claim_id": claim_id,
        "extracted_variables": claim_data.model_dump(),
        "z3_verification": verdict,
        "temporal_workflow_started": workflow_started,
    }


@app.get("/claims")
def list_claims():
    claims = load_claims()
    return list(reversed(list(claims.values())))


@app.delete("/claims")
def clear_claims():
    save_claims({})
    return {"cleared": True}


@app.post("/claims/{claim_id}/decision")
async def decide_claim(claim_id: str, body: DecisionRequest):
    claims = load_claims()
    if claim_id not in claims:
        raise HTTPException(status_code=404, detail="Claim not found")

    record = claims[claim_id]
    record["status"] = "APPROVED" if body.decision == "APPROVE" else "REJECTED"
    record["human_decision"] = {
        "decision": body.decision,
        "reviewer": body.reviewer,
        "note": body.note,
        "decided_at": datetime.now(timezone.utc).isoformat(),
        "temporal_signal_sent": False,
    }
    claims[claim_id] = record
    save_claims(claims)

    signal_sent = await send_decision_signal(
        claim_id=claim_id,
        decision=body.decision,
        reviewer=body.reviewer,
        note=body.note,
    )
    record["human_decision"]["temporal_signal_sent"] = signal_sent
    claims[claim_id] = record
    save_claims(claims)
    return record


@app.get("/", response_class=HTMLResponse)
def ui_home():
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>VeriClaim</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: Inter, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: #f5f7fa;
      color: #111827;
    }
    .topbar {
      background: #ffffff;
      border-bottom: 1px solid #e5e7eb;
      padding: 16px 24px;
    }
    .topbar-inner {
      max-width: 900px;
      margin: 0 auto;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
    }
    .brand { font-size: 1.25rem; font-weight: 700; }
    .tagline { font-size: 0.9rem; color: #6b7280; }
    .container { max-width: 900px; margin: 24px auto; padding: 0 20px 60px; }
    .card {
      background: #ffffff;
      border: 1px solid #e5e7eb;
      border-radius: 12px;
      padding: 20px;
      margin-bottom: 16px;
      box-shadow: 0 1px 2px rgba(0,0,0,0.04);
    }
    .blocked-card {
      background: #fff8f8;
      border: 1px solid #fecaca;
      border-radius: 12px;
      padding: 16px 20px;
      margin-bottom: 16px;
    }
    .blocked-title { font-size: 0.98rem; font-weight: 700; color: #991b1b; margin: 0 0 8px; }
    .blocked-item {
      font-size: 0.88rem;
      color: #7f1d1d;
      padding: 8px 10px;
      background: #fef2f2;
      border-radius: 8px;
      margin-top: 8px;
    }
    .upload-row {
      display: flex;
      gap: 12px;
      align-items: center;
      flex-wrap: wrap;
      margin-top: 10px;
    }
    input[type="file"] {
      flex: 1;
      min-width: 220px;
      padding: 10px;
      border: 1px solid #d1d5db;
      border-radius: 8px;
      background: #f9fafb;
    }
    .decision-inputs {
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      margin-top: 12px;
    }
    .decision-inputs input {
      padding: 8px 10px;
      border: 1px solid #d1d5db;
      border-radius: 8px;
      font-size: 0.9rem;
    }
    .reviewer-input { min-width: 160px; }
    .note-input { flex: 1; min-width: 200px; }
    button {
      border: 0;
      border-radius: 8px;
      padding: 10px 16px;
      font-weight: 600;
      cursor: pointer;
      font-size: 0.92rem;
    }
    .btn-primary { background: #2563eb; color: #ffffff; }
    .btn-approve { background: #16a34a; color: #ffffff; }
    .btn-reject { background: #dc2626; color: #ffffff; }
    .btn-ghost { background: #f3f4f6; color: #374151; }
    .btn-tab { background: #ffffff; color: #374151; border: 1px solid #d1d5db; }
    .btn-tab.active { background: #111827; color: #ffffff; border-color: #111827; }
    .banner-warn {
      margin-top: 14px;
      padding: 12px 14px;
      border-radius: 8px;
      background: #fef2f2;
      border: 1px solid #fecaca;
      color: #991b1b;
      font-weight: 500;
    }
    .claim-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
    }
    .pill {
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 0.78rem;
      font-weight: 700;
    }
    .pill-pending { background: #fef3c7; color: #92400e; }
    .pill-approved { background: #dcfce7; color: #166534; }
    .pill-rejected { background: #fee2e2; color: #991b1b; }
    .meta-grid {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 12px;
      margin-top: 14px;
      padding-top: 14px;
      border-top: 1px solid #f3f4f6;
    }
    @media (max-width: 640px) { .meta-grid { grid-template-columns: 1fr; } }
    .meta-label { font-size: 0.78rem; color: #6b7280; text-transform: uppercase; letter-spacing: 0.03em; }
    .meta-val { font-size: 1rem; font-weight: 600; margin-top: 2px; }
    .note { margin-top: 10px; font-size: 0.9rem; color: #4b5563; }
    .actions { display: flex; gap: 8px; margin-top: 12px; }
    .tabs-bar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
      margin-bottom: 14px;
    }
    .tabs { display: flex; gap: 8px; flex-wrap: wrap; }
    details { margin-top: 12px; }
    summary { cursor: pointer; font-size: 0.85rem; color: #6b7280; }
    pre {
      background: #111827;
      color: #e5e7eb;
      padding: 12px;
      border-radius: 8px;
      font-size: 0.8rem;
      overflow-x: auto;
      margin-top: 8px;
    }
  </style>
</head>
<body>
  <div class="topbar">
    <div class="topbar-inner">
      <div class="brand">VeriClaim</div>
      <div class="tagline">Simple Claim Review Workspace</div>
    </div>
  </div>

  <div class="container">
    <div class="card">
      <h2 style="margin:0 0 4px;font-size:1.1rem;">Submit a Claim PDF</h2>
      <div class="tagline">Upload a claim document to check policy rules, calculate payout, and route for review.</div>
      <form id="uploadForm" class="upload-row">
        <input type="file" id="pdfFile" accept="application/pdf" required />
        <button type="submit" class="btn-primary">Submit Claim</button>
      </form>
      <div id="alertArea"></div>
      <details id="techDetails" style="display:none;">
        <summary>Technical details (for developers)</summary>
        <pre id="rawJson"></pre>
      </details>
    </div>

    <div class="blocked-card" id="blockedBox" style="display:none;">
      <div class="blocked-title">Blocked Attempts (Guardrail)</div>
      <div id="blockedList"></div>
    </div>

    <div class="tabs-bar">
      <div class="tabs" id="tabs">
        <button class="btn-tab active" data-tab="ALL" onclick="selectTab('ALL')">All Claims (0)</button>
        <button class="btn-tab" data-tab="PENDING_HUMAN_APPROVAL" onclick="selectTab('PENDING_HUMAN_APPROVAL')">Needs Review (0)</button>
        <button class="btn-tab" data-tab="APPROVED" onclick="selectTab('APPROVED')">Approved (0)</button>
        <button class="btn-tab" data-tab="REJECTED" onclick="selectTab('REJECTED')">Rejected (0)</button>
      </div>
      <button class="btn-ghost" onclick="resetList()">Reset List</button>
    </div>

    <div id="claimsContainer"></div>
  </div>

  <script>
    const uploadForm = document.getElementById("uploadForm");
    const pdfFile = document.getElementById("pdfFile");
    const alertArea = document.getElementById("alertArea");
    const techDetails = document.getElementById("techDetails");
    const rawJson = document.getElementById("rawJson");
    const blockedBox = document.getElementById("blockedBox");
    const blockedList = document.getElementById("blockedList");
    const claimsContainer = document.getElementById("claimsContainer");

    let claims = [];
    let blockedAttempts = [];
    let currentTab = "ALL";

    function isNeedsReview(status) {
      return ["PENDING_HUMAN_APPROVAL", "AUTO_APPROVED", "NEEDS_REVIEW", "PENDING_REVIEW"].includes(status);
    }

    function describeViolation(code) {
      const map = {
        RULE_1_POLICY_MUST_BE_ACTIVE: "Policy was not active at the time of the incident",
        RULE_2_REPORTING_WINDOW: "Incident was reported outside the allowed reporting window",
        RULE_3_POSITIVE_CLAIM_AMOUNT: "Claimed amount must be greater than zero"
      };
      return map[code] ? `${map[code]} (${code})` : code;
    }

    function formatTime(isoString) {
      if (!isoString) return "";
      const dt = new Date(isoString);
      return Number.isNaN(dt.getTime()) ? isoString : dt.toLocaleString();
    }

    function updateTabCounts() {
      const counts = {
        ALL: claims.length,
        PENDING_HUMAN_APPROVAL: claims.filter(c => isNeedsReview(c.status)).length,
        APPROVED: claims.filter(c => c.status === "APPROVED").length,
        REJECTED: claims.filter(c => c.status === "REJECTED").length,
      };
      const labels = {
        ALL: "All Claims",
        PENDING_HUMAN_APPROVAL: "Needs Review",
        APPROVED: "Approved",
        REJECTED: "Rejected",
      };
      document.querySelectorAll("#tabs button").forEach(btn => {
        const tab = btn.dataset.tab;
        btn.textContent = `${labels[tab]} (${counts[tab] ?? 0})`;
      });
    }

    function renderBlocked() {
      if (!blockedAttempts.length) {
        blockedBox.style.display = "none";
        blockedList.innerHTML = "";
        return;
      }
      blockedBox.style.display = "block";
      blockedList.innerHTML = blockedAttempts.map(b => `
        <div class="blocked-item">
          <strong>${b.filename}</strong> · <span>${b.time}</span><br/>
          <span>${b.reason}</span>
        </div>
      `).join("");
    }

    function statusBadge(status) {
      if (status === "APPROVED") return `<span class="pill pill-approved">Approved</span>`;
      if (status === "REJECTED") return `<span class="pill pill-rejected">Rejected</span>`;
      return `<span class="pill pill-pending">Needs Review</span>`;
    }

    function render() {
      updateTabCounts();

      const visible = currentTab === "ALL"
        ? claims
        : currentTab === "PENDING_HUMAN_APPROVAL"
          ? claims.filter(c => isNeedsReview(c.status))
          : claims.filter(c => c.status === currentTab);

      if (!visible.length) {
        claimsContainer.innerHTML = `<div class="card tagline">No claims to show here yet.</div>`;
        return;
      }

      claimsContainer.innerHTML = visible.map(c => {
        const ext = c.extracted_variables || {};
        const z3 = c.z3_verification || {};
        const violations = (z3.violated_rules || []).map(describeViolation).join(" · ");
        const decidedAt = formatTime(c.human_decision?.decided_at);
        return `
          <div class="card">
            <div class="claim-header">
              <div>
                <strong>${ext.claimant_name || "Unknown Claimant"}</strong>
                <span class="tagline"> · ${c.claim_id} · ${c.filename}</span>
              </div>
              ${statusBadge(c.status)}
            </div>

            <div class="meta-grid">
              <div>
                <div class="meta-label">Claimed Amount</div>
                <div class="meta-val">$${ext.claim_amount ?? 0}</div>
              </div>
              <div>
                <div class="meta-label">Calculated Payout</div>
                <div class="meta-val">$${z3.payout ?? 0}</div>
              </div>
              <div>
                <div class="meta-label">Days Since Incident</div>
                <div class="meta-val">${ext.days_since_incident ?? "-"} days</div>
              </div>
            </div>

            <div class="note">
              ${violations
                ? `<strong>Policy issue:</strong> ${violations}`
                : `<strong>Calculation:</strong> ${z3.math_proof || "Standard policy rules checked."}`}
            </div>

            ${c.human_decision ? `
              <div class="note">
                <strong>Decision:</strong> ${c.human_decision.decision} by ${c.human_decision.reviewer}
                ${c.human_decision.note ? `— "${c.human_decision.note}"` : ""}
                ${decidedAt ? `<span class="tagline"> · ${decidedAt}</span>` : ""}
              </div>
            ` : ""}

            ${isNeedsReview(c.status) ? `
              <div class="decision-inputs">
                <input id="rev-${c.claim_id}" class="reviewer-input" type="text" placeholder="Reviewer name" value="Claims Adjuster" />
                <input id="note-${c.claim_id}" class="note-input" type="text" placeholder="Add a short note..." />
              </div>
              <div class="actions">
                <button class="btn-approve" onclick="decide('${c.claim_id}', 'APPROVE')">Approve Claim</button>
                <button class="btn-reject" onclick="decide('${c.claim_id}', 'REJECT')">Reject Claim</button>
              </div>
            ` : ""}
          </div>
        `;
      }).join("");
    }

    function selectTab(tab) {
      currentTab = tab;
      document.querySelectorAll("#tabs button").forEach(b => {
        b.classList.toggle("active", b.dataset.tab === tab);
      });
      render();
    }

    async function loadClaims() {
      const res = await fetch("/claims");
      claims = await res.json();
      render();
    }

    async function decide(claimId, decision) {
      const reviewerEl = document.getElementById(`rev-${claimId}`);
      const noteEl = document.getElementById(`note-${claimId}`);
      const reviewer = (reviewerEl?.value || "").trim() || "Claims Adjuster";
      const note = (noteEl?.value || "").trim() || (decision === "APPROVE" ? "Approved after review" : "Rejected after review");

      await fetch(`/claims/${claimId}/decision`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision, reviewer, note })
      });
      await loadClaims();
    }

    async function resetList() {
      await fetch("/claims", { method: "DELETE" });
      claims = [];
      blockedAttempts = [];
      renderBlocked();
      render();
    }

    uploadForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      alertArea.innerHTML = "";
      if (!pdfFile.files.length) return;
      const chosenFile = pdfFile.files[0];
      const fd = new FormData();
      fd.append("file", chosenFile);
      const res = await fetch("/process-claim", { method: "POST", body: fd });
      const data = await res.json();
      techDetails.style.display = "block";
      rawJson.textContent = JSON.stringify(data, null, 2);
      if (!res.ok) {
        const msg = data.detail || "Claim could not be processed.";
        alertArea.innerHTML = `<div class="banner-warn">${msg}</div>`;
        blockedAttempts.unshift({
          filename: chosenFile.name,
          reason: msg,
          time: new Date().toLocaleTimeString()
        });
        renderBlocked();
        return;
      }
      await loadClaims();
    });

    loadClaims();
  </script>
</body>
</html>"""