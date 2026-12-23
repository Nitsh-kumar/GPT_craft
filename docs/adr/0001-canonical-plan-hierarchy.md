# Canonical Plan Hierarchy (`free`, `super`, `hyper`)

**Status:** Accepted for the hosted version only. The desktop app has no plans or quotas, see [ADR 0005](0005-installed-app-instead-of-hosted-service.md).

We decided to standardize all user subscription plans across the backend database, schemas, and frontend interfaces on three canonical plan types: `free`, `super`, and `hyper`. Legacy references to `pro` are mapped to paid plans, ensuring consistent model gating and quota accounting across all branches and services.
