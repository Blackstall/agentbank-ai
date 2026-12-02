# HB-03 — Account takeover cases

> Fictional demo handbook written for AgentBank AI. It is not the policy of any bank.

## Typical pattern
An attacker obtains the customer's credentials, resets the password or registers a new device, adds a new beneficiary and transfers most of the available balance within a few hours. Transfers are often split into several smaller payments.

## What to check
Check the login events for password resets, device registrations and foreign logins before the transfers. Check whether the payee was added in the same session. Check the payee's network: an individual receiving money from several unrelated customers is a strong warning sign. Compare the transfer amounts with the customer's usual payments.

## Benign look-alikes
Customers change phones. A new device followed only by payments to long-standing payees at normal amounts is usually the customer. Such cases can be closed with no concern when no other indicator is present.

## Recommended handling
When the takeover sequence is present, recommend ESCALATE so the investigations team can contact the customer through the registered phone number and consider protective steps. The investigator must not block the account or recall the payment from the case file.
