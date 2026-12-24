# Bundled llama.cpp and local models first, cloud only by choice

**Status:** Accepted, 24 December 2026. Not built yet. The shipped code still uses Groq only.

## Context
A private assistant should not send anything away unless the person asks for it. Asking people to install a model server first would break the promise of a simple setup.

## Decision
1. Ship `llama-server` from llama.cpp inside the app. It listens on this computer only and needs a random key that changes at every launch. It is the one exception to the rule that the app opens no port.
2. The app checks the computer, recommends one model, downloads it and chooses the settings. A person can pick another model.
3. Use a cloud model only after the person chooses it. If the local model fails, report that. Never switch to the cloud silently.
4. Recommend the most capable model whose first reply is expected within 60 seconds. Rank models by our own tests, not by size or published scores.

## Evidence
- The current agent ran with a 0.5 GB test model through an OpenAI-compatible local server. Told which tool to use, it used the file tool in 10 of 10 runs and answered correctly in 9.
- A 16 GB model passed 38 of 40 agent test runs on an Apple silicon Mac, but through a different model server (oMLX).
- **Not known:** none of the models we may offer had been tested in llama.cpp on 23 December 2026. Ordinary laptops may turn out to need the cloud.

## What would change it
- No model passes the chat test and gives a first reply within 60 seconds on a 16 GB computer without a separate graphics card.
- Foundry Local gives equal results with less to ship.
