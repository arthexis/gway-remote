# Mail receipt recovery

Build group-mail-replay.py using the offline Box release tool. The logical
owner gway-mail is implemented by gway_remote.mail_service.MailService.
Use a standalone SQLite snapshot under an owner reservation. Compare
independently obtained evidence from capture and isolated restore.

A reviewed hold maps the SHA-256 of the compact JSON pair [principal,
request_id] to the SHA-256 of [key, state, created] using Python ASCII JSON
encoding. Supply the exact independent hold set for attempting and uncertain
receipts. Reject stale or missing review. The generic pending field means
held for reconciliation only. No queue, automatic retry, SMTP or private
message data is involved. Keep all evidence private.
