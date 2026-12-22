# Contributing to LocalBotz

Thanks for helping build LocalBotz. The project is developed by the
Webginet Team at Webginet Enterprise Private Limited; issues,
ideas and pull requests are welcome.

## Before you start
- Search existing issues first; open one to discuss bigger changes.
- Keep changes focused: one fix or feature per pull request.
- Never commit secrets, API keys, license keys or personal data.

## Development setup
- Node.js LTS, Python 3.11+, Rust stable (for the Tauri shell).
- `npm ci` then `npm run dev` for the frontend.
- Hub tests: `npm run test:hub` · Sidecar tests: `npm run test:sidecar`
- Frontend build check: `npm run build`
- Developer details: [docs/developer-guide.md](docs/developer-guide.md),
  [MERGE_NOTES.md](MERGE_NOTES.md), [BUILD_EXE.md](BUILD_EXE.md).

## Commit messages
We follow [Conventional Commits](https://www.conventionalcommits.org):
`feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:` — for
example `feat(models): add quant fit rating to Explore`.

## Pull requests
- Describe what changed and how you tested it.
- Update docs/README when behaviour or screens change.
- Match existing code style; no unrelated refactors.
- By contributing, you agree your contribution is licensed under the
  project's [MIT License](LICENSE).
