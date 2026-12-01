"""Built-in index presets.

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
"""


TRANSACTION_LOG_PRESET = Preset(
    key="TRANSACTION_LOG_PRESET",
    label="transaction_log (built-in)",
    index="transaction_log",
    time_field="transaction_datetime",
    domain=TRANSACTION_LOG_DOMAIN_CONTEXT,
    mapping=TRANSACTION_LOG_MAPPING_SUMMARY,
)

PRESETS: dict[str, Preset] = {TRANSACTION_LOG_PRESET.key: TRANSACTION_LOG_PRESET}
