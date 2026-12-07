# Release & Deployment Safety (On-Demand Reference)

Load this reference ONLY when an authorized task involves releasing or deploying to production/staging. Ordinary local development does not need these checks.

## 1. Three-Authority Separation

Always keep these three layers strictly separate:

1. **Source & Configuration Authority**: Selected Git commit/ref and versioned config templates.
2. **Runtime Artifact Authority**: Immutable build bundle or container image digest built cleanly from the selected commit.
3. **Business Data Authority**: Live databases, uploads, user content, and persistent volumes. Never overwrite or copy live business data as part of a source deployment.

## 2. Select the Minimal Deployable Unit

Deploy the smallest independently buildable and reversible unit — not loose individual files:

| Change Type | Typical Deployable Unit |
| --- | --- |
| Single frontend app | Versioned static bundle + atomic pointer switch |
| Backend / shared runtime | Immutable service image / versioned package |
| Reverse proxy / infra config | Validated config syntax check + targeted service reload |
| Database schema | Explicit forward migration + verified pre-migration backup |
| Business data change | Separate authorized data operation, never bundled in source deploy |

## 3. Mandatory Preflight Checklist

Before executing any authorized release:

- **Explicit Authorization**: Local build/maintenance instructions do NOT implicitly authorize production deployment, publication, or destructive actions.
- **Reproducible Clean Input**: Build from an identified commit or immutable artifact isolated from unrelated dirty worktree changes.
- **Baseline & Drift Check**: Verify the live runtime version/digest matches expectations; reconcile material drift before deploying over it.
- **Usable Rollback Point**: Record exact previous image/release tag or backup identifier and verify rollback steps before switching traffic.
- **Post-Deploy Verification**: Run minimal smoke/health verification and record release identity + rollback pointer in the project's release record (not duplicated across status and personal memory).
