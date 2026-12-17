# GitHub Copilot Instructions

Read and follow `AGENTS.md` in the repository root for architecture, privacy invariants, commands, and extension rules.
Core requirements: Python 3.11+ stdlib only (Windows ARM64 native), no hardcoded domain plugins inside core, all ambient data redacted before storage or cloud routing, and verify changes with `python -m unittest discover -s tests -v`.
