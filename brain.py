from pydantic import BaseModel, Field
from z3 import Int, Real, Bool, Solver, If, sat

# 1. Define the strict structure for a claim
class ClaimData(BaseModel):
    claimant_name: str = Field(description="Full name of the person filing the claim")
    claim_amount: float = Field(description="Total dollar amount requested in the invoice")
    days_since_incident: int = Field(description="Number of days between incident date and filing date")
    is_policy_active: bool = Field(description="Whether the insurance policy is currently active")
    requires_human_review: bool = Field(default=False, description="True if invoice has handwritten notes or unclear items")

# 2. The Deterministic Z3 Math & Policy Engine
def verify_claim_with_z3(claim: ClaimData):
    solver = Solver()
    solver.set(unsat_core=True)  # Tracks WHICH rule fails if rejected

    # Define Z3 symbolic variables
    payout = Real('payout')
    claimed = Real('claimed')
    deductible = Real('deductible')
    max_cap = Real('max_cap')
    days = Int('days')
    active = Bool('active')

    # Feed claim facts into Z3
    solver.add(claimed == claim.claim_amount)
    solver.add(days == claim.days_since_incident)
    solver.add(active == claim.is_policy_active)
    solver.add(deductible == 500)
    solver.add(max_cap == 5000)

    # Hard Policy Rules (Named so Z3 can report exact violations)
    solver.assert_and_track(active == True, "RULE_1_POLICY_MUST_BE_ACTIVE")
    solver.assert_and_track(days <= 30, "RULE_2_FILED_WITHIN_30_DAYS")
    solver.assert_and_track(claimed > deductible, "RULE_3_AMOUNT_EXCEEDS_500_DEDUCTIBLE")

    # Payout formula: min(claimed - deductible, 5000)
    net_claim = claimed - deductible
    solver.add(payout == If(net_claim < max_cap, net_claim, max_cap))

    # Solve!
    if solver.check() == sat:
        model = solver.model()
        final_payout = float(model[payout].as_decimal(2).replace('?', ''))
        
        # Human-in-the-Loop (HITL) trigger: payouts over $2,000 pause for a human
        needs_hitl = (final_payout > 2000) or claim.requires_human_review
        
        return {
            "status": "PENDING_HUMAN_APPROVAL" if needs_hitl else "AUTO_APPROVED",
            "payout": final_payout,
            "math_proof": f"min(${claim.claim_amount} - $500 deductible, $5000 cap) = ${final_payout}",
            "violated_rules": []
        }
    else:
        broken_rules = [str(rule) for rule in solver.unsat_core()]
        return {
            "status": "REJECTED",
            "payout": 0.0,
            "math_proof": "Constraint check failed.",
            "violated_rules": broken_rules
        }

# Quick test when running this file directly
if __name__ == "__main__":
    test_claim = ClaimData(
        claimant_name="Sarah Jenkins",
        claim_amount=3200.0,
        days_since_incident=10,
        is_policy_active=True
    )
    print(verify_claim_with_z3(test_claim))