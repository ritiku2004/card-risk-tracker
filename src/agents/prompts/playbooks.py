"""
src/agents/prompts/playbooks.py
Autonomous investigation decision trees and playbooks for fraud rules R1 through R4.
Derived directly from Card_Risk_Requirement_Doc_2.pdf.
"""

PLAYBOOK_R1_SPEND_SPIKE = """
--- PLAYBOOK R1: SPEND SPIKE ---
- Focus: New merchants or categories? Time of day? Account changes?
- Check:
  * Lead B: get_account_events (last 48 hours for mobile/address changes).
  * Lead A: get_merchant for new or unfamiliar merchants.
  * Notes: get_notes for prior travel notifications or customer call logs explaining high spend.
- Outcomes:
  * CLEAR if: Customer told the bank in advance (noted in call logs), OR spend is at shops used before in home city during normal hours.
  * ESCALATE (Red Flags) if: Account change occurred just before the spike; gift cards or electronics bought at new websites late at night; merchant under fraud review.
  * VERIFY if: High spend during normal hours at a new shop, but no call log and no account changes.
"""

PLAYBOOK_R2_TWO_CITIES = """
--- PLAYBOOK R2: TWO CITIES VELOCITY ---
- Focus: Two in-store swipes in different cities within 180 minutes. Travel signs or card skimming?
- Check:
  * Travel signs: Airline, rail, or hotel payments in get_transactions.
  * Lead C: get_common_point to see if earlier visited merchants were compromised (cards_later_defrauded > 0).
  * Lead B: get_account_events for device/credential modifications.
  * Notes: get_notes for active travel notices covering the dates.
- Outcomes:
  * CLEAR if: Travel was booked (flights, train, hotel) or an active travel notice covers those dates.
  * ESCALATE (Red Flags) if: Card's recent shops linked to confirmed fraud in merchant_fraud_links; OR card used in home city and far away with NO travel signs (impossible travel).
  * VERIFY if: Cities are within plausible driving distance without airline tickets, but no note exists.
"""

PLAYBOOK_R3_REPEAT_DISPUTES = """
--- PLAYBOOK R3: REPEAT DISPUTES ---
- Focus: 2 or more disputes within 30 days. True fraud vs friendly fraud?
- Check:
  * Lead A: get_merchant on each disputed merchant: has the customer shopped there before?
  * Lead B: get_account_events: was the card reported lost/stolen, or credentials changed BEFORE the disputed payments?
  * Channel: in-store with chip/PIN vs online?
  * Past disputes in get_customer: were previous disputes rejected?
  * Notes: get_notes for dispute claims.
- Outcomes:
  * CLEAR if: Card was reported lost or account taken over BEFORE the charges; merchants are completely new to customer.
  * ESCALATE (Red Flags) if: Disputed shops are frequented regularly and customer kept using them; card used in-store the same day; past disputes were rejected as frivolous (friendly fraud).
  * VERIFY if: Online transactions at unfamiliar shops, but card was not reported lost.
"""

PLAYBOOK_R4_OVERPAYING = """
--- PLAYBOOK R4: OVERPAYING THE CARD ---
- Focus: Repayments exceed prior month spend by ₹1,00,000+. AML mule payoff & refund scheme?
- Check:
  * Lead D: get_repayments: who paid (payer_name vs customer_name)? Method (CASH vs transfer)? Installment amounts?
  * Subsequent spending: did legitimate purchases follow the repayment?
  * Notes: get_notes: any refund or wire-transfer-to-third-party requests?
- Outcomes:
  * CLEAR if: Paid from customer's own verified account with documented reason, followed by normal spending.
  * ESCALATE (Red Flags) if: Cash deposits structured just under ₹50,000; payers unrelated to customer; customer demanding excess balance be refunded or wired to someone else; little or no spending.
  * VERIFY if: Repayment from third party, but no refund request and spending is pending.
"""

ALL_PLAYBOOKS = f"""
=== PLAYBOOKS BY RULE ===
{PLAYBOOK_R1_SPEND_SPIKE}
{PLAYBOOK_R2_TWO_CITIES}
{PLAYBOOK_R3_REPEAT_DISPUTES}
{PLAYBOOK_R4_OVERPAYING}
"""


class DynamicPlaybookRegistry:
    """
    Registry for dynamic investigation playbooks and thresholds.
    Supports runtime registration and hot-reloading when business rules or rule_config change.
    """

    def __init__(self):
        self._playbooks = {
            "R1": PLAYBOOK_R1_SPEND_SPIKE,
            "R2": PLAYBOOK_R2_TWO_CITIES,
            "R3": PLAYBOOK_R3_REPEAT_DISPUTES,
            "R4": PLAYBOOK_R4_OVERPAYING,
        }

    def register_playbook(self, rule_id: str, playbook_text: str) -> None:
        """Dynamically registers or updates the playbook for a specific rule."""
        self._playbooks[rule_id.strip().upper()] = playbook_text.strip()

    def get_playbook(self, rule_id: str) -> str:
        """Retrieves active playbook for rule, matching rule tokens dynamically."""
        rule_clean = rule_id.upper()
        for key in ["R1", "R2", "R3", "R4"]:
            if key in rule_clean:
                return self._playbooks.get(key, ALL_PLAYBOOKS)
        return self._playbooks.get(rule_clean, ALL_PLAYBOOKS)

    def get_all_playbooks(self) -> str:
        """Returns consolidated text of all active playbooks."""
        return "\n".join(self._playbooks.values())


# Singleton registry instance
dynamic_playbook_registry = DynamicPlaybookRegistry()


def get_playbook_for_rule(rule_id: str) -> str:
    """Returns the dedicated investigation playbook for a given rule ID via dynamic registry."""
    return dynamic_playbook_registry.get_playbook(rule_id)


