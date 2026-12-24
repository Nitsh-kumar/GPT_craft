---
name: Work package
about: One agent, one branch, one pull request
labels: needs-triage
---
## Goal
<One sentence: what a user or another component can do afterwards.>
## Context
<Files to read first, with paths. The ADR or contract that governs this.>
## Owned paths
<Globs, one per line. Nothing else may change.>
## Interface
Consumes: <contract name and version>
Exposes: <function, command, message or file>
## Acceptance
- [ ] `<command>` -> <expected result>
- [ ] New test `<name>` fails without the change
## Platforms
macOS: <local | CI | not needed>   Windows: <CI | real PC | not needed>
## Out of scope
<Tempting neighbours to leave alone.>
## Stop and ask if
<Conditions specific to this task, plus the standard list.>
