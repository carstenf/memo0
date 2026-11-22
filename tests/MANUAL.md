# Manual checks (Carsten, iPhone)

## A12 - passkey (PRF) unlock
Steps in `test_a12_passkey_prf_unlock` (tests/test_acceptance.py).

## End-to-end (PRD section 5)
On the test instance behind Caddy TLS, iPhone Safari + Claude app:
1. Unlock with the passphrase; lock; unlock with the passkey.
2. Upload one real-looking test PDF (Files -> Share -> Safari upload form) with title, type and dates.
3. In the chat, ask a question about the PDF; the answer names title and page.
4. Ask the chat for the page image (docs_page_image); the image is visible in the app.
5. Ask the chat to remove the document (docs_remove); confirm; docs_list no longer shows it.
6. Leave the instance alone for idle_minutes; the page and the chat then report "locked".
