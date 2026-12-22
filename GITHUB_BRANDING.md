# GitHub branding checklist — Webginet Enterprise Private Limited

Goal: repos that look like a serious product company (hero README, badges,
banner, social preview, topics), with original LocalBotz/Webginet branding.

## localbotz-desktop repo settings (Settings → General)
- **Description:** `LocalBotz — your private AI team on your own computer. Local GGUF models, smart routing with failover, employee/agent keys, budgets & usage tracking.`
- **Website (repo homepage):** `https://localbotz.io` — product site for this
  repo. Company website is `https://www.webginet.com` (use it on the
  org/profile page, not as this product repo's homepage).
- **Topics:** `ai` `local-llm` `llm` `agents` `ai-agents` `gguf` `llama-cpp`
  `ollama` `tauri` `desktop-app` `mcp` `local-first` `windows` `openai-compatible`
- **Social preview:** Settings → General → Social preview → Upload
  `assets/social-preview.png` (1280×640, in this repo).
- **Features:** enable Issues + Discussions; disable Wiki/Projects unless used.
- **Releases:** publish the first `LocalBotz-Setup.exe` release so the README
  Download badge lands on a real installer; keep Actions artifacts as backup.

## Profile (webginet-sys)
- Create repo `webginet-sys/webginet-sys` and copy `profile-README.md` in as
  `README.md` — it renders on the profile page.
- Profile settings: Name `Webginet Enterprise Private Limited`, website
  `https://www.webginet.com` (company site; product site `https://localbotz.io`
  belongs in the profile README / repo homepage), bio e.g.
  `Building LocalBotz — private AI on your own computer.`
- **Pin** `localbotz-desktop` and `localbotz` on the profile.

## Organisation (recommended, David's click)
For a company look, create a GitHub **organisation** (e.g. `webginet` or
`localbotz`) under Webginet Enterprise Private Limited, then transfer/keep
repos there with the company logo as avatar. Organisation profile:
  Name `Webginet Enterprise Private Limited`, website `https://www.webginet.com`. Creating an org and transferring
repos must be done by David in GitHub settings — Muse can prepare everything
else. Note: repo URLs change on transfer; GitHub redirects old links.

## Assets in this repo
- `assets/banner.svg` — README hero banner (original artwork)
- `assets/social-preview.png` — 1280×640 social/OpenGraph image
- `src-tauri/icons/` — app icons (installer/taskbar)

## Note on .github files
`.github/workflows/*`, issue templates and the PR template may need browser
upload: the Muse GitHub App lacks the `workflows` permission, so pushes
touching `.github/` can be rejected via the API. Upload those files through
the GitHub web UI on the target branch if a push fails.
