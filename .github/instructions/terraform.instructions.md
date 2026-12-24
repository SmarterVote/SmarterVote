---
applyTo: "infra/**/*.tf"
---

# Terraform Conventions

## Project Context

- GCP project: `smartervote`, environment: `dev`
- State stored remotely in GCS; never run `terraform apply` locally without confirming you're not overwriting shared state
- Race pipeline execution belongs in `google_cloud_run_v2_job.pipeline`; the local Docker worker is a permanent alternative and must remain compatible

## Naming & Structure

- Resources named `{service}-{env}` (e.g., `pipeline-job-dev`, `races-api-dev`)
- Variables declared in `variables.tf`, values in `terraform.tfvars` (never secrets in `.tfvars`)
- Secrets go in `secrets.tfvars` — this file is `.gitignore`d; see `secrets.tfvars.example` for shape
- Outputs in `outputs.tf`; module-specific resources in their own `.tf` file (e.g., `bucket.tf`, `secrets.tf`)

## Cloud Run Rules

- Container images come from Artifact Registry: `us-central1-docker.pkg.dev/smartervote/smartervote-dev/{service}:{commit SHA}`; `variables.tf` rejects `latest`
- Always set `min_instances = 0` for cost control unless explicitly overriding
- Auth0 env vars (`AUTH0_DOMAIN`, `AUTH0_AUDIENCE`) come from plain Terraform variables; API keys come from Secret Manager

## Deployment

Every push to `main` auto-deploys via CD workflow. For manual deploys see `docs/deployment-guide.md`.

Validate before committing:

```bash
cd infra && terraform fmt -recursive && terraform init -backend=false && terraform validate
```
