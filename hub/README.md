# Creator Hub (inside LocalBotz)

Zero-dependency Node >= 18 provider engine: official APIs only,
encrypted provider keys, aliases with load balancing + failover,
employee/agent hub keys with budgets, usage/cost, MCP server, jobs.

- Merged mode (LocalBotz desktop spawns it): `CREATOR_HUB_MERGED=1`,
  `CREATOR_HUB_LOCAL_TOKEN`, port 18722, LocalBotz plan gates limits.
- Standalone: `node server.js` (port 8787, own trial/license).
- Tests: `node test/run-tests.js` (91 checks).
- MCP: `CREATOR_HUB_KEY=<hub key> node mcp-server.js`.

See ../MERGE_NOTES.md and ../DEMO.md.
