# clipmind threat model

clipmind keeps a searchable history of what you copy. The clipboard is one of the most sensitive streams on a PC: passwords, OTPs, card numbers and API keys all pass through it. This document says what clipmind protects, against whom, and where it stops. It was written before the code, and it is updated whenever a design decision changes.

## Assets

1. **Clip history**: the text of each stored item, its embedding (embeddings can be partly inverted back to text, so they count as content), and the time it was copied.
2. **Secrets that pass through the clipboard**: these must never become part of asset 1.
3. **Key material**: the X25519 private key that opens the history, and the Windows Hello key that unwraps it.

## Design in one paragraph

Every stored item is a *sealed box*: a fresh X25519 key pair per item, ECDH with clipmind's public key, HKDF-SHA256, then AES-256-GCM. The private key is wrapped with a key derived from a **Windows Hello signature** (TPM-backed where the device has a TPM) and stored in **Windows Credential Manager** (DPAPI-protected), never in a plain file. The background listener only ever needs the public key. **While clipmind is locked the process cannot read its own history.** Unlocking needs a Hello prompt (PIN, face or fingerprint). clipmind locks itself after 10 minutes without use, and whenever Windows locks, sleeps or an RDP session disconnects.

## Adversaries and what clipmind does about them

| # | Adversary or risk | In scope? | Mitigation | Residual risk |
|---|---|---|---|---|
| A1 | Someone gets the disk, a backup or a copy of `history.db` (stolen laptop, cloned drive, sync tool) | Yes | Only ciphertext reaches disk. The DB lives in `%LOCALAPPDATA%` (never Roaming). Decrypting needs a Hello signature from this device and this user. | Item count and approximate DB size are visible. Each row's expiry hour is plaintext so expiry can run while locked. |
| A2 | Another Windows user on the same PC | Yes | Per-user `%LOCALAPPDATA%` ACLs; the Credential Manager entry and Hello key are per-user. | An administrator is out of scope (see O2). |
| A3 | Someone at your unlocked, unattended PC | Yes | After idle or a Windows lock, history needs Hello. Reading the DB and Credential Manager directly with a script doesn't help: the wrapped key needs a Hello signature. | Within the 10-minute unlocked window they can open the popup. Make the idle timeout shorter if this matters to you. |
| A4 | Malware running as you **while clipmind is locked** | Partly | It can't decrypt stored history without Hello. | It still sees every *new* copy live, just as clipmind does. It can trigger a Hello prompt for clipmind's key and hope you approve it. **A Hello prompt you didn't cause by opening clipmind is an attack: cancel it.** |
| A5 | Secrets captured by accident | Yes | Layered, first match drops: (1) the formats password managers set (`ExcludeClipboardContentFromMonitorProcessing`, `Clipboard Viewer Ignore`, `CanIncludeInClipboardHistory=0`, `CanUploadToCloudClipboard=0`), probed *before* the text is read; (2) a blocklist of source apps (password managers, Phone Link's OTP "Copy code", desktop authenticators); (3) private browser windows and banking-site window titles; (4) content filters for private keys, JWTs, API keys, high-entropy tokens, passwords, OTPs, card numbers (Luhn), Aadhaar (Verhoeff) and PAN, run on NFKC-normalised text with zero-width characters stripped; (5) a 120-second RAM quarantine: if the clipboard is cleared within that window (password managers auto-clear), the item is discarded and never touches disk. | Content-only password detection has a hard ceiling: human-chosen passwords and passphrases look like ordinary text. Measured on 2026-11-10 (README, `eval/results/filters.json`): 96% of common human passwords and 100% of passphrases pass the content filter, as do 14% of OTP messages and 44% of detect-secrets' API-key fixtures (#11). The quarantine covers auto-clear delays up to 120 s; Bitwarden's 5-minute option needs `quarantine_seconds` raised to 300. Private-window detection was verified live on 2026-11-09: Edge puts `[InPrivate]` in the window title; Chrome's title says nothing, but its accessibility (MSAA) name ends in `(Incognito)`, so clipmind reads that name for Chromium browsers. Firefox and Brave markers come from their known titles and were **not** verified (not installed on the test machine). |
| A6 | clipmind itself leaking data | Yes | **No network code** in the capture process, the tray app and the popup: an AST test bans network modules and network DLLs from the package (one named exception: `ui_server.py`, see [The `ui` command](#the-ui-command-opt-in-local-web-ui)), a test asserts the runtime dependency closure contains no HTTP client, and the whole test suite runs with sockets blocked. No telemetry. Logs hold decisions and lengths only, never clip text; a test fuzzes the pipeline and checks every log record. Crash reports are told to skip heap memory (`WerSetFlags(WER_FAULT_REPORTING_FLAG_NOHEAP)`). Nothing is shown in toasts or tray tooltips. | A Python-level socket block can't see native code. Mitigation: every dependency loads from local files only, and clipmind ships no tokenizer or hub library (its WordPiece tokenizer is pure Python). |
| A7 | Recovering deleted items from disk | Partly | SQLite `secure_delete=ON` zeroes freed pages; `journal_mode=DELETE` (no WAL copies); rows are ciphertext anyway. **Wipe-all** deletes every row, runs VACUUM, then deletes the Credential Manager entry and the Hello key. That is crypto-shredding: old ciphertext left anywhere becomes undecryptable. | On SSDs, overwriting a page doesn't guarantee the old flash cells are erased. Per-item delete relies on encryption, not on the overwrite. |
| A8 | Supply chain | Partly | Small runtime closure (`cryptography`, `numpy`, pywinrt for Hello). CI installs from a hash-pinned lockfile; `pip-audit` and Dependabot run; GitHub Actions are pinned to commit SHAs; CI has read-only permissions. The model is fetched by a separate script (not part of the app) at a pinned revision and checked against a pinned SHA-256. | pywinrt is community-maintained native code. A compromised maintainer of any dependency is outside what clipmind can stop. |
| A9 | Paste-back re-exposing an item | Yes | Text clipmind writes back carries `ExcludeClipboardContentFromMonitorProcessing`, `CanIncludeInClipboardHistory=0` and `CanUploadToCloudClipboard=0`, so Windows' own history and cloud clipboard don't store it again. | Apps that ignore those formats can still read it. |

## The `ui` command (opt-in local web UI)

`clipmind ui` serves a history browser to your own browser. It is **network code** (an HTTP server), so the rule "clipmind has no network code" has one stated exception, and everything about it is below.

**What it is.** A separate process that you start by hand. The capture daemon never imports it (a test fails if any module other than the `ui` subcommand references it), and nothing starts it for you. Nothing listens until you run it, and it exits when you stop it or after the idle timeout.

**Controls.**

| Control | Detail |
|---|---|
| Loopback only | Binds `127.0.0.1` on a free port (or `--port`). Never `0.0.0.0`. |
| Token | `secrets.token_urlsafe(32)` per run, put in the URL fragment (which browsers don't send), kept by the page for that tab only, checked in constant time as the `X-Token` header on every API call. Missing or wrong: 403. |
| Host and Origin | Requests whose `Host` isn't `127.0.0.1:PORT` or `localhost:PORT` get 403 (DNS rebinding), as does any foreign `Origin`. No CORS headers are ever sent. State-changing calls are POST with a JSON body. |
| Browser hardening | CSP `default-src 'self'` (no inline script or style, no external fonts or images), `nosniff`, `Referrer-Policy: no-referrer`, `frame-ancestors 'none'`, and `Cache-Control: no-store` on every response. Clip text is put into the page with `textContent`, never as markup (a test checks that the script has no `innerHTML`). |
| Static files | Served from a fixed table built at startup from the package's `ui/` folder. There is no path arithmetic, so there is nothing to traverse. |
| Locked at start | The server starts locked. `GET /api/state` says `{"locked": true}` and every data endpoint answers 423 until `POST /api/unlock` succeeds through the same Windows Hello path as the popup. The private key is used to decrypt and then dropped; the server doesn't keep it. |
| Idle lock and exit | After `idle_lock_minutes` (default 10) without a data request the history is cleared from memory (embedding matrix zeroed, as on a popup lock) and the server exits 20 seconds later. The page's own status polling doesn't count as activity. A Lock button locks at once. |
| What leaves the process | List rows carry a one-line preview of at most 200 characters; the detail pane at most 8,000 characters. The full text goes only to the clipboard, written by the server with the same private-clipboard formats as paste (A9). Every row is re-checked by the content filters at unlock; a row they flag (for example one stored before a filter got stricter) is held back and never sent. |
| No logs of content | Request lines (which carry search text) aren't logged at all. |

**Demo mode.** `clipmind ui --demo`, or the "Try it with demo data" button (`POST /api/demo`, token required), switches the server to a store of made-up clips. It is a new folder from `tempfile.mkdtemp` with a new key pair generated in memory, so no Hello is needed and nothing secret is in it. It never opens the real `history.db` or Credential Manager entry, and the folder is deleted when the server exits. The real unlock path (`keys.unlock`) is unchanged and a test checks both. Deletes and copies in demo mode act on the temp store only. Switching to demo clears the real history from memory first.

**What a local malicious process can still do.**

- It can scan loopback ports and find the server. Without the token every API call is 403, and the static page holds no data.
- It can read the token if it can read your browser's command line, process memory or session storage. That is malware running as you (A4, O1), and `ui` doesn't change what it can do: with the token it can call `POST /api/unlock`, which shows a Hello prompt. **A Hello prompt you didn't cause is an attack: cancel it.** If you approve it, that process can read everything the API serves until the session locks, which is no worse than O1.
- While the session is unlocked, it can also copy and delete items through the API.
- Another Windows user can reach the port, but not the token, and still can't pass Hello.

**Trade-offs.**

- **Deleting in `ui` deletes the row on disk, but the running daemon doesn't know.** If the daemon is unlocked at the time, its in-memory copy stays searchable in the popup until it next locks. Delete from the popup if that matters.
- **No real Hello in CI.** The tests inject a stand-in unlocker through a Python argument that the CLI doesn't expose. Whether Hello's prompt appears correctly when raised from a console process was not tested by the automated suite.
- **The "no network code" test now has an allowlist.** `ui_server.py` may import exactly `http.server` and `urllib.parse` (string parsing only). Every other module is still held to the full ban, and the closure test still bans HTTP clients, so the package still can't make outbound requests through a dependency.

## Out of scope (stated plainly)

- **O1. Malware running as you while clipmind is unlocked.** It can read clipmind's process memory. No clipboard tool can defend against this.
- **O2. Administrators, kernel drivers, physical attacks on a running machine** (DMA, cold boot).
- **O3. Memory forensics.** Python strings can't be zeroed, so decrypted text may linger in RAM, the pagefile or `hiberfil.sys` until overwritten. On lock clipmind zeroes the embedding matrix and drops its references; that's all Python allows.
- **O4. Screen capture and shoulder surfing.**
- **O5. RDP and VM clipboard redirection.** Copies arriving through `rdpclip.exe` carry no sensitive-format flags; only the content filters apply.
- **O6. Pasting into elevated (admin) windows.** Windows' UIPI blocks the synthetic Ctrl+V. The item stays on the clipboard so you can paste it yourself.
- **O7. Expiry while clipmind isn't running.** Nothing deletes old rows if the app never starts. Expiry runs first at every start, before unlock or capture. Rows stay encrypted the whole time.
- **O8. Windows' own clipboard history (Win+V) and cloud clipboard.** They store everything you copy, unfiltered. clipmind warns at startup when they're on. Turning them off is up to you (Settings → System → Clipboard).
- **O9. The browser you open `ui` in.** Extensions with page access, the browser's own memory and its screenshots all see decrypted clips while the page is open. `ui` moves plaintext into a much bigger process than the popup. Use it in a browser profile you trust, or use the popup.

## Decisions that trade security for usability

- **10-minute idle lock** (configurable). Shorter is safer; every unlock costs a Hello prompt.
- **Whole-item drop.** If any part of a clip looks like a secret, the whole clip is dropped rather than redacted. Partial redaction is easy to get wrong.
- **Fail closed when Hello is missing.** clipmind refuses to start without Windows Hello instead of falling back to a weaker key.
- **Losing Hello loses history.** A PIN reset or TPM clear makes old history undecryptable. For a 7-day history that's acceptable, and arguably a feature.
