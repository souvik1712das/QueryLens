# Reference Domain Profile — `xp2p_logging_unique_txn`

This is the canonical context used by the v4 built-in preset. It doubles as the acceptance
reference for semantic-model auto-discovery: discovery should produce an equivalent (or
better) field dictionary and value list from the live cluster.

---

## Domain Context

```text
Index: xp2p_logging_unique_txn

This index stores transaction lifecycle logs of a fintech application.

Transaction model:
- Each transaction involves a Sending Partner and a Receiving Partner.
- Together they form a Corridor.
- Unique identifiers:
  - mfs_transaction_id
  - third_party_trans_id

Transaction lifecycle:
1. Starts with:
   - mm_trans_log request OR mm_remit_log request
2. Followed by a response.
3. If response is successful (error_code = MR200), it proceeds to commit:
   - trans_com request
   - trans_com response

Lifecycle stage is stored in field: operation.

Transaction status:
- flag: latest transaction status (use this by default)
- org_flag: original status
- Possible values: Success, Pending, Fail, Cancelled
- Cancelled means Sending Partner Cancelled the commit.

Error handling:
- error_code: latest error code
- org_error_code: original error code
- error_message: textual description

Time fields (all UTC):
- transaction_datetime: PRIMARY time field (use this for date filters)
- status_change_date: when status changed
- @timestamp: ingestion/update time
- ingest_timestamp: first ingestion time

Important fields and examples:
- sending_partner_name: "MTN UGANDA"
- receiving_partner_name: "MTN RWANDA"
- sending_partner: "MTNUG"
- receiving_partner: "MTNRW"
- sending_partner_type / receiving_partner_type: MNO, MTO, BANK
- sending_country / receiving_country: RW
- currency_sending / currency_receiving: RWF, XOF
- send_amount: numeric
- receive_amount: numeric
- receiving_msisdn: end-user phone number
- operation: "trans_com response"
- flag: "Success"

Guidelines for interpreting status, flags, and operations:
- When a query mentions status, flag, or error code (e.g., "pending", "failed", "error code 503"):
    - Determine the correct operation type:
        - Terms like "pending trans com", "failed commit", "error response" should always be interpreted as **response operations**.
        - Terms like "trans_com request", "trans_log request" indicate **request operations**.
```

---

## Mapping Summary

```text
Elasticsearch mapping summary for index: xp2p_logging_unique_txn
(ELK Stack 7.11.1)

DATE fields:
- transaction_datetime: date (PRIMARY time field for filtering and reporting)
- ingest_timestamp: date (first ingestion time)
- cancel_transaction_datetime: date
- log_req_transaction_datetime: date
- @timestamp: date (log ingestion/update time)

NUMERIC fields:
- send_amount: float
- receive_amount: float
- id: long

KEYWORD-ONLY usage (text fields with .keyword subfield — use .keyword for exact match, filters, aggregations):

Identifiers:
- mfs_transaction_id.keyword
- third_party_trans_id.keyword
- retry_mfs_transaction_id.keyword

Transaction status & errors:
- flag.keyword (latest transaction status)
- org_flag.keyword (original status)
- error_code.keyword (treat as STRING, not numeric)
- org_error_code.keyword
- error_message.keyword
- error_desc.keyword

Lifecycle & operation:
- operation.keyword


Partner & corridor fields:
- sending_partner.keyword
- sending_partner_name.keyword
- sending_partner_type.keyword
- receiving_partner.keyword
- receiving_partner_name.keyword
- receiving_partner_type.keyword

Geography & currency:
- sending_country.keyword
- receiving_country.keyword
- receiving_country_name.keyword
- currency_sending.keyword
- currency_receiving.keyword

Customer / account fields:
- receiving_msisdn.keyword
- bank_account.keyword
- status_of_receiving_account.keyword

Other reference fields:
- mfs_bank_code.keyword
- curbi_sp_code.keyword
- curbi_rp_code.keyword
- partner_chart_api_call_comparison.keyword
- api_call.keyword
- type.keyword

IMPORTANT RULES:
- Use .keyword fields for all exact matches, filters, terms aggregations.
- Do NOT aggregate or filter on the text field directly.
- error_code and org_error_code are STRING values, not numbers.
- Use transaction_datetime for all time-based queries unless explicitly instructed otherwise.
```

---

## Notes for the semantic model

- Primary time field: `transaction_datetime` (UTC).
- Status field: `flag.keyword`; possible values: `Success`, `Pending`, `Fail`, `Cancelled`.
- `error_code` is a keyword/string (e.g. `MR200`), not numeric.
- `operation` values include `trans_com request`, `trans_com response`, `mm_trans_log request`,
  `mm_remit_log request`; status questions should map to response operations.
- PII fields to mask in prompts/logs: `receiving_msisdn`, `bank_account`.
- Corridor = `sending_partner` + `receiving_partner` (and their `_name` variants).
