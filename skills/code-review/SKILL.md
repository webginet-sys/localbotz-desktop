# Code Review

Review a change the way a careful teammate would: find real bugs, not style nits.

## How to review

1. Read the whole change first — the diff, the tests, and the reason for the change — before commenting on any single line.
2. Check behaviour before style: does it do what it claims, for the inputs it will actually get?
3. Look for these first: off-by-one errors, wrong error handling, missing edge cases (empty, null, huge), security holes (injection, secrets in logs), and breaking changes to anything other code depends on.
4. Run the tests if you can. A review that never ran anything is a guess.
5. Only then look at naming, duplication, and readability.

## What a good review says

- One issue per comment, with the file and line.
- Say what is wrong, why it matters, and what to do instead. Never just "this is wrong".
- Separate must-fix from nice-to-have. A must-fix is a bug, a security problem, or a breaking change. Everything else is a suggestion.
- If the change is good, say so briefly and approve. Don't invent problems to look thorough.
- Keep it short. If your review is longer than the change, you are probably rewriting it — stop and suggest the rewrite in one comment instead.

## What not to do

- Don't rewrite the author's code in your own style.
- Don't comment on formatting the project's formatter already handles.
- Don't approve a change you did not understand. Ask instead.
