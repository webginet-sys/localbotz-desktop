# Screenshot & feature audit — LocalBotz Desktop

Maintained by the Webginet Team. Reference screens were shared by the
product owner; LocalBotz follows their layout and information design
with original LocalBotz/Webginet branding, wording and artwork.

## Screen-by-screen

| # | Reference screen | Before | After this pass |
|---|---|---|---|
| 1 | Settings > General (Your machine, memory limits, status bar, theme, launch, updates, Hugging Face, unload idle) | Partial — machine card lived on Hub page; theme was a dropdown in Appearance; no HF row | **Match** — General rebuilt: Your machine card (GPU memory/RAM/Free disk stat blocks), Memory limits dropdown, STATUS card (loaded model, GPU bar, Weights/Context/Overhead legend), Theme System/Light/Dark segmented, Launch at login + Automatic updates toggles, Hugging Face sign-in status row (status only, token never stored), Unload idle models dropdown |
| 2 | Settings > Chat (model selector, thinking, system prompt, temperature, max tokens, advanced) | Partial — form buried in Hub machine card | **Match** — dedicated Chat settings page with model selector card + Standard settings card (Thinking Off/High segmented, system prompt, Temperature Precise–Creative slider, Max output tokens, Advanced collapsible) |
| 3 | Settings > Network (access toggle, address, API key, remote web, reachable-at) | Missing | **Match** — Network page wired to the hub: access toggle, address dropdown (all interfaces / this computer / LAN IPs), API key Regenerate + Require toggle + copy, remote web interface toggle + URL, Reachable-at OpenAI-compatible base URL. LAN warning shown; bind changes apply on next launch; keyless access is loopback-only |
| 4 | Settings > Usage (model filter, Today/All time, heatmap, token stats) | Match (analytics) + extra tables | **Match** — All models dropdown, Today/All time segmented, token-activity heatmap (months, Mon/Wed/Fri, Less–More, streak, past-year tokens), Input/Cached/Output, Requests/Generation speed/Time to first token |
| 5 | Settings > About (version, update error + retry, release channel, config path) | Partial | **Match** — version card first with update-error box + Check for updates retry, Release Latest/Beta dropdown with saved-in path note, then versions/data/links/licences |
| 6 | Models > Your models (tabs, machine line, downloaded, folders/search/sort/filter, model cards, Explore card) | Partial — tabs left, grid cards | **Match** — Your models (n)/Explore segmented top-right, machine summary line, downloaded count, search/sort/filter, single-column model cards (quant/context, size, Est. tok/s, Load, overflow menu), Explore-on-Hugging-Face card, model folders |
| 7 | Models > Explore (HF search, supported families, Picks, Popular tabs, fit verdicts, quant rows) | Match | **Match** — search/paste-link, Supported families, LocalBotz Picks ranked cards with fit bars + downloaded check, Popular/Uncensored/Finetunes tabs, downloads/mo, author, quants, Doesn't-fit verdicts, expandable quant rows with Best highlighted |
| 8 | Connections (installed section, Connect; not-installed list, Install) | Partial — plain rows | **Match** — "Installed on your machine" / "Not installed" sections, icon tiles, status dot (Connected/Not connected/Not installed), Connect button, Install ↗ links; connect preview + config backup kept |
| — | Settings left nav | 12 pages, no Chat/Storage/Network | **Match** — General/Chat/Storage/Network/Usage/About first with icons, remaining LocalBotz settings under "More" |
| — | Settings > Storage | Missing | **Added** — disk bar, free/total, app data + models sizes, folders, downloaded models list |
| — | Main rail | Models/Connections present among many | Kept, plus Video Kit / YouTube / Guide |

## Feature parity (reference feature list -> LocalBotz)

| Feature | LocalBotz status |
|---|---|
| Many accounts/keys per service | ✅ Multiple labeled keys per provider (official API keys only) |
| Automatic failover / load balancing | ✅ Alias routes with failover chains + cooldown |
| One local OpenAI-compatible API + MCP | ✅ Hub /v1 + MCP server |
| Usage stats / logs | ✅ Usage analytics, heatmap, per-key/per-provider, cost estimates |
| Per-agent keys with expiry + budgets | ✅ Employee/agent keys, roles, budgets, expiry |
| Hub Doctor + alerts | ✅ Doctor issues surfaced in Live Map alerts panel |
| Job queue | ✅ Persistent queue, retry, stall flag |
| Live Map dashboard | ✅ Providers → Hub aliases → Agents, live poll, feed + alerts |
| Agent Dashboard | ✅ Per-agent cards, budget bars, cost, resource queue, manager log, stall watcher |
| Video Kit (script → voiceover → mastering → render 1440p) | ✅ Core pipeline: ElevenLabs/ai33 with the user's own key, ffmpeg loudnorm −14 LUFS, 1440p render (NVENC when available), footage scoring heuristic (local-model scoring roadmap) |
| YouTube research (outliers/titles/transcripts/competitors/trends) | ✅ Official YouTube Data API with the user's own key + public caption transcripts; UI + MCP tools |
| Built-in system guide ("made to be changed") | ✅ Guide page: architecture, adding providers/pages/pipelines safely |
| Consumer-login pooling / proxy-per-account rotation | ❌ By design — official API keys and local models only (account safety, provider terms) |
| Encrypted keys on PC | ✅ AES-256-GCM vault; network key in OS secret store |
| Windows installer | ✅ NSIS .exe via GitHub Actions; code signing pending certificate |

## Honest limits

- Network bind changes need an app restart (the hub binds at launch).
- Video Kit footage scoring is a documented heuristic placeholder
  until local-model scoring lands; voiceover needs the user's own
  ElevenLabs/ai33 key; render needs ffmpeg (bundling roadmap).
- YouTube research needs the user's own YouTube Data API key;
  transcripts only where public captions exist.
- Rust/Tauri changes are not compiled in the Linux dev environment;
  the Windows Actions build is the compile test.
