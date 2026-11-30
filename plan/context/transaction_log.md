# Reference Domain Profile — `transaction_log`

This is the canonical context used by the v4 built-in preset. It doubles as the acceptance
reference for semantic-model auto-discovery: discovery should produce an equivalent (or
better) field dictionary and value list from the live cluster.

---

## Domain Context

```text
Index: transaction_log

This index stores transaction lifecycle logs of a fintech application.

Transaction model:
- Each transaction involves a Sending Partner and a Receiving Partner.
- Unique identifiers:
  - transaction_id
  - partner_trans_id

Transaction lifecycle:
1. Starts with:
   - log request
2. Followed by a response.
3. If response is successful (error_code = S001), it proceeds to commit:
   - commit request
   - commit response

Lifecycle stage is stored in field: operation.

Transaction status:
- flag: latest transaction status (use this by default)
- Possible values: Success, Pending, Fail, Cancelled
- Cancelled means Sending Partner Cancelled the commit.

Error handling:
- error_code: latest error code
- error_message: textual description

Time fields (all UTC):
- transaction_datetime: PRIMARY time field (use this for date filters)
- @timestamp: ingestion/update time

Important fields and examples:
- sending_partner: "PARTNER1-UG"
- receiving_partner: "PARTNER1-RW"
- sending_partner_type / receiving_partner_type: BANK
- sending_country / receiving_country: RW
- currency_sending / currency_receiving: RWF, XOF
- send_amount: numeric
- receive_amount: numeric
- phone_number: end-user phone number
- operation: "commit response"
- flag: "Success"

Guidelines for interpreting status, flags, and operations:
- When a query mentions status, flag, or error code (e.g., "pending", "failed", "error code 503"):
    - Determine the correct operation type:
        - Terms like "pending commit", "failed commit", "error response" should always be interpreted as **response operations**.
        - Terms like "commit request", "log request" indicate **request operations**.
```

---

## Mapping Summary

```text
Elasticsearch mapping summary for index: transaction_log

Add mapping details of your-Index - below is a teamplete for reference.

DATE fields:


NUMERIC fields:


Identifiers:


Transaction status & errors:


Lifecycle:


Geography & currency:


Customer / account fields:


Other reference fields:


IMPORTANT RULES:
- Use .keyword fields for all exact matches, filters, terms aggregations.
- Do NOT aggregate or filter on the text field directly.
- error_code is STRING values, not numbers.
- Use transaction_datetime for all time-based queries unless explicitly instructed otherwise.
```

---

## Notes for the semantic model

- Primary time field: `transaction_datetime` (UTC).
- Status field: `flag.keyword`; possible values: `Success`, `Pending`, `Fail`, `Cancelled`.
- `error_code` is a keyword/string (e.g. `ER10000`), not numeric.
- `operation` values include `commit request`, `commit response`, `log request`; status questions should map to response operations.
- PII fields to mask in prompts/logs: `phone_number`, `bank_account`.
