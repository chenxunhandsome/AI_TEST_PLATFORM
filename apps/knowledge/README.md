# Knowledge app boundary

This app owns source ingestion, immutable artifact revisions, parsing/chunking,
embedding/retrieval adapters, evidence references, and knowledge graph
projection. WP-101 intentionally provides only package boundaries and a
configuration-only health endpoint.

Ownership by later work packages:

- WP-102: shared UID, object manifest, SecretRef, and Outbox foundations.
- WP-201: Source/Artifact/Revision/Chunk/Job models and upload parsing.
- WP-202: dense/sparse/reranking and Qdrant retrieval.
- WP-203: Confluence connector.
- WP-204: Jira core connector.
- WP-205: SynapseRT read-only connector.
- WP-301/302/303: Neo4j, extraction, and GraphRAG.

Rules:

1. Feature flags are disabled by default.
2. Connector code cannot read arbitrary projects/spaces without an allowlist.
3. No credential value belongs in models, API responses, fixtures, or logs.
4. External provider calls require explicit timeout, retry, audit, and scope.
5. This app does not import UI automation implementation modules.
