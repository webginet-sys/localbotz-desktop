#!/usr/bin/env node
/*
 * LocalBotz CLI entry point — intentionally thin; all logic lives in
 * ../lib. Built by the Webginet Team (www.webginet.com).
 * Requires Node >= 18. Keys come from the environment only.
 */
import { run } from '../lib/cli.js';

run(process.argv.slice(2)).then(
  (code) => {
    process.exitCode = code;
  },
  (err) => {
    console.error(`Error: ${err?.message || String(err)}`);
    process.exitCode = 1;
  },
);
