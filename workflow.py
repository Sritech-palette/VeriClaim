from dataclasses import dataclass
from datetime import timedelta

from temporalio import activity, workflow

from brain import ClaimData, verify_claim_with_z3


@dataclass
class DecisionSignal:
    decision: str  # "APPROVE" or "REJECT"
    reviewer: str
    note: str


@activity.defn
def run_z3_verification_activity(claim_dict: dict) -> dict:
    """Activity: runs deterministic Z3 rules and payout math outside workflow replay."""
    claim_data = ClaimData.model_validate(claim_dict)
    return verify_claim_with_z3(claim_data)


@workflow.defn
class ClaimAdjudicationWorkflow:
    def __init__(self) -> None:
        self.status: str = "STARTED"
        self.z3_verification: dict | None = None
        self.human_decision: dict | None = None

    @workflow.signal
    async def submit_decision(self, payload: DecisionSignal) -> None:
        """Signal handler: receives human approval or rejection from FastAPI."""
        self.human_decision = {
            "decision": payload.decision,
            "reviewer": payload.reviewer,
            "note": payload.note,
        }
        self.status = "APPROVED" if payload.decision == "APPROVE" else "REJECTED"

    @workflow.query
    def get_state(self) -> dict:
        """Query handler: lets FastAPI or a UI read current workflow state anytime."""
        return {
            "status": self.status,
            "z3_verification": self.z3_verification,
            "human_decision": self.human_decision,
        }

    @workflow.run
    async def run(self, claim_dict: dict) -> dict:
        # Step 1: Run Z3 verification as an Activity
        self.z3_verification = await workflow.execute_activity(
            run_z3_verification_activity,
            claim_dict,
            start_to_close_timeout=timedelta(seconds=30),
        )

        # Step 2: Pause and wait for a human reviewer signal
        self.status = self.z3_verification.get("status", "PENDING_HUMAN_APPROVAL")
        await workflow.wait_condition(lambda: self.human_decision is not None)

        return self.get_state()
    