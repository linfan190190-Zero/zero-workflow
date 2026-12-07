# Product Architecture Contract, Anti-Demo Gate & Repo Hygiene

Zero Workflow enforces maintainable, modular software engineering rather than throwaway Demo scripts.

## 1. Living Architecture Skeleton (`ARCHITECTURE.md`)

- **Cold-start friendly**: Starts as a concise 20-line skeleton defining 4-6 top-level shelves (e.g., `src/`, `tests/`, `docs/`, `scripts/`, `config/`, `_scratch/`), dependency direction rules, and a module registry table.
- **Modular Lego discipline**: Every non-trivial capability must belong to a registered module with clear input/output boundaries. Register new top-level modules BEFORE adding files to them.
- **Drift enforcement**: `python <cli> --root <repo> hygiene-check` compares actual top-level directories against the registered shelves in `ARCHITECTURE.md` and flags unregistered directories immediately.

## 2. Two-Zone Policy (Formal Code vs. `_scratch/`)

| Zone | Purpose | Rules |
| --- | --- | --- |
| **Formal Zone** (`src/`, `modules/`, `adapters/`, `scripts/`, etc.) | Production-grade, long-term maintainable code | Full Anti-Demo Gate enforced; reviewed by read-only `reviewer`; committed to Git |
| **Scratch Zone** (`_scratch/`, mandatory in `.gitignore`) | Short-lived spikes, API probes, one-off experiments | Never imported by formal modules; must either be promoted via proper modular rewrite into Formal Zone or deleted after exploration |

## 3. Anti-Demo Production Gate (Enforced by `builder` & `reviewer`)

A `Product-Build` delivery MUST fail review (`MUST-FIX`) if any of the following exist in Formal Zone code:

1. **Fake / Mock Masquerading**: Placeholder values, hardcoded mock arrays, or stubbed return values pretending to complete a real integration outside `tests/`.
2. **Hardcoded Environment Hacks**: Machine-specific absolute paths (`C:\Users\...`), embedded secrets/API keys/tokens, or undocumented magic constants instead of config/env templates.
3. **Silent Error Swallowing**: Bare `except: pass`, swallowed failures, or fake success messages when an underlying operation fails.
4. **Monolith Dumping**: Cramming unrelated responsibilities (UI + IO + business logic + CLI parsing) into one sprawling script instead of cohesive, testable modules.
5. **Unverified Claims**: Declaring functionality complete without concrete test/verification output exercising the changed behavior.

## 4. Repo Hygiene Gate (`hygiene-check`)

Run before `checkpoint` / `finish` on `Product-Build` tasks:

- Detects unregistered stray files at repository root (temporary `.log`, `.tmp`, `.bak`, stray test scripts).
- Detects unregistered top-level directories absent from `ARCHITECTURE.md`.
- Verifies `_scratch/` and `.zero-workflow/hosts/` are present in `.gitignore`.
- Verifies single status authority (no competing `PROJECT_STATUS.md` + `CODEX_STATE.md` / `STATE.md` conflict unless explicitly marked read-only legacy).
