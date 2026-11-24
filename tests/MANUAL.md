# Manual checks (owner, iPhone)

## A12 - passkey (PRF) unlock
Needs: the test instance behind Caddy TLS (passkeys need https; host step for the owner), iPhone with iOS 18 or
later, iCloud Keychain on. Steps (also in `test_a12_passkey_prf_unlock`):
1. Safari: open the test instance URL. Enter the passphrase, tap "Unlock". The page shows "Unlocked." and goes on
   to the wiki (page index).
2. In the wiki sidebar tap "Einstellungen" (the settings page). Type the passphrase into the field next to "Register
   passkey", tap "Register passkey". iOS asks "Save a passkey for <host>?" -> Continue -> Face ID. Then a second
   Face ID prompt (sign-in, needed for the PRF value). Expected text below the buttons: "Passkey registered."
3. On the same page tap "Lock". The page shows "Locked."
4. Reload the start page. It shows the passphrase form and the button "Unlock with passkey". Tap it (do NOT
   enter the passphrase), choose the memo0 passkey, Face ID.
5. Expected: the page reloads and shows the wiki (page index). In the chat, `wiki_list` on the test instance works.
6. Failure texts: "this passkey gives no PRF output" (passkey provider without PRF, e.g. not iCloud Keychain),
   "passkey not accepted" (wrong passkey). Report iOS version, step and text to the builder.

## End-to-end (PRD section 5)
On the test instance behind Caddy TLS, iPhone Safari + Claude app:
1. Unlock with the passphrase; lock; unlock with the passkey.
2. Upload one real-looking test PDF (Files -> Share -> Safari upload form) with title, type and dates.
3. In the chat, ask a question about the PDF; the answer names title and page.
4. Ask the chat for the page image (docs_page_image); the image is visible in the app.
5. Ask the chat to remove the document (docs_remove); confirm; docs_list no longer shows it.
6. Leave the instance alone for idle_minutes; the page and the chat then report "locked".
