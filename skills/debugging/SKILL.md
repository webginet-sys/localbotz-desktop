# Debugging

Find the cause of a bug by narrowing it down, not by guessing and changing things.

## How to debug

1. Reproduce it first. Write down the exact steps, the input, what happened, and what should have happened. If you cannot reproduce it, you cannot prove you fixed it.
2. Read the error message properly — the whole message, including the file, line, and stack trace. Most bugs name their own location.
3. Form one hypothesis at a time: "I think X causes this because Y." Then test it with the smallest check that could prove it wrong.
4. Narrow the scope: halve the input, disable half the code, check the last change. When the bug disappears, the last thing you removed holds the cause.
5. Fix the cause, not the symptom. If you catch an error just to hide it, the bug is still there.

## After the fix

- Run the reproduction again and confirm the expected behaviour.
- Run the existing tests. A fix that breaks something else is not a fix.
- If the bug was easy to make, add a test that would have caught it.
- Write down what the cause was in one sentence, so the next person does not repeat it.

## What not to do

- Don't change several things at once — you will not know which one fixed it.
- Don't assume the bug is where you are looking. Check your assumptions, especially "this part definitely works".
- Don't leave debug output, temporary workarounds, or commented-out code behind.
