# AI orchestration app boundary

This app owns durable AIRun state, ContextBundle/RetrievalTrace references,
versioned prompts and schemas, internal GPT gateway adapters, deterministic
validation, and workflow/evaluation orchestration. WP-101 intentionally
provides no model calls and no database tables.

Ownership by later work packages:

- WP-102: shared SecretRef and Outbox foundations.
- WP-103: AIRun, ContextBundle, PromptVersion, schemas, and model gateway.
- WP-401/402: requirement analysis, CoverageMatrix, generator/reviewer flows.
- WP-601: TestIntentIR and compiler orchestration.
- WP-701: exploration charter orchestration.

Rules:

1. Feature flags are disabled by default.
2. Model output is data; deterministic validators gate all side effects.
3. Generator and reviewer runs have isolated prompts and context.
4. Provider credentials are never returned by health or API endpoints.
5. No workflow relies on chat history as its only checkpoint.
