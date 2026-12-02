# HB-02 — Risk indicator guide

> Fictional demo handbook written for AgentBank AI. The indicators, thresholds and weights are invented for this demo and are not any bank's rules.

## How indicators are scored
Each indicator carries a weight. Aggravating indicators add to the case score and mitigating factors subtract from it. A score of 60 or more suggests ESCALATE, 25 to 59 suggests REQUEST_INFORMATION and below 25 suggests CLOSE_NO_CONCERN. The score supports the investigator's judgement; it does not replace it.

## Unusual amount (AMT_SPIKE, weight 30)
A triggering outbound payment is at least five times the account's usual (median) outbound amount over the previous six months, and at least RM 5,000. Large one-off payments to long-standing payees are common, so check the payee history before drawing conclusions.

## New beneficiary (NEW_BENEFICIARY, weight 25) and first payment to payee (FIRST_PAYMENT_TO_PAYEE, weight 15)
A payee added less than 72 hours before the payment is a new beneficiary. A payment to a payee the account has never paid before is a first payment. Fraudsters usually add a fresh payee shortly before moving funds.

## New device (NEW_DEVICE, weight 20) and credential change (CREDENTIAL_CHANGE, weight 25)
A device first seen in the 72 hours before the activity, or a password reset or phone-number change in the same window. Combined with a new beneficiary, this is the classic account-takeover sequence.

## Foreign login (FOREIGN_LOGIN, weight 15)
A login or transaction from outside Malaysia in the 72 hours before the activity, for a customer who normally banks locally.

## Balance drain (BALANCE_DRAIN, weight 20)
The triggering outbound payments remove at least 70% of the funds that were available.

## Rapid pass-through (RAPID_PASS_THROUGH, weight 35) and many inbound sources (MANY_INBOUND_SOURCES, weight 20)
Money that arrives from other parties (salary excluded) is sent onwards quickly: at least 70% of it leaves within 48 hours of the last inbound payment. Many inbound sources means at least 8 distinct payers in the 10 days before the case, and at least three times the number the account usually has over 10 days.

## Profile mismatch (PROFILE_MISMATCH, weight 15)
Activity in the last 30 days (money in plus money out) is more than three times the expected monthly volume the customer declared.

## Dormant reactivation (DORMANT_REACTIVATION, weight 25)
Activity resumes after at least 300 days without transactions.

## Shared beneficiary (SHARED_BENEFICIARY, weight 25)
The payee is an individual who received money from two or more different customers of the bank in the last 30 days. This can indicate a collection account.

## Card indicators
CARD_NEW_DEVICE (weight 50): a disputed online card payment was made from a device never used for the card before. CARD_FOREIGN (weight 20): from a country the card has not been used in. CARD_NEW_MERCHANTS (weight 10): at merchants the card has never used. CARD_RAPID_SERIES (weight 15): three or more disputed payments within two hours.

## Mitigating factors
RECURRING_COUNTERPARTY (minus 25): every triggering payment went to a payee paid at least three times before. It does not apply when the concern is where the money came from (rapid pass-through or dormant reactivation). ESTABLISHED_INBOUND_PATTERN (minus 20): the account normally receives money from ten or more distinct payers a month. BRANCH_VERIFIED (minus 25): the account was reactivated at a branch with identity verification. CARD_USUAL_DEVICE (minus 20): all disputed card payments came from a device used at least three times before for the card. PRIOR_CASE_CLEARED (minus 10): a previous case was closed with no concern.
