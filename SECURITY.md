# Security Policy

LocalBotz is local-first: prompts, files and API keys stay on the user's PC.
Provider keys are entered inside the app and stored encrypted/keychain-backed;
they are never sent to Webginet servers.

## Reporting a vulnerability
Please do **not** open a public issue for security problems. Use GitHub's
private vulnerability reporting on this repository
(Security → Report a vulnerability), or contact us via
[localbotz.io](https://localbotz.io).

Include: affected version, steps to reproduce, impact, and any proof of
concept. We aim to acknowledge reports within a few business days.

## Scope notes
- The Hub binds to localhost by default; LAN exposure is an explicit user
  setting and always requires a hub key.
- Connections writes coding-tool configs only after user preview/consent,
  with timestamped backups.
- Model downloads happen only on user click; gated models are never bypassed.
