# AWS deployment baseline

> **Torn down on 2026-12-06:** All Comunio project resources in AWS were
> removed, including RDS and its backups, ECS/API, schedule, CloudFront,
> networking, ECR, Secrets Manager entries, and the versioned Terraform state.
> The AWS account remains; this does not assert that unrelated account
> resources or costs are absent. The instructions and status below describe the
> former deployment only. The Terraform backend now uses local state.
>
> **Historical/optional alternative:** New features default to the Ubuntu/Linux
> VPS documented in [infra/vps/README.md](../vps/README.md). Use these AWS
> instructions only when a task explicitly requests AWS. Status statements
> below are historical evidence and must not be treated as a verified current
> AWS deployment state.

Infrastructure-Version: v0.5.4
Historischer Infrastrukturstand: 2026-10-12
Abbaustatus: 2026-12-06

## AP-14.1: HTTPS CloudFront ingress

When `api_enabled = true`, the API is exposed through a CloudFront distribution.
Use its `api_cloudfront_domain_name` output as the API base URL in the Vercel
server-side proxy. CloudFront redirects viewer HTTP requests to HTTPS, disables
caching for all paths (including `/auth/*` and `/api/*`), and forwards cookies,
`Authorization`, `Content-Type`, `Origin`, and query strings to the API. The
CloudFront-generated `CloudFront-Viewer-Address` is also forwarded for per-viewer
login throttling. Authorization is
included in a zero-TTL cache policy because CloudFront requires this to forward
that header; it is never cached. The ALB is internal (private subnets) and is reached only through a CloudFront
VPC origin over HTTP inside AWS's network. Its security group allows TCP/80 only
from the CloudFront-managed VPC-origin security group.

Historical note: AP-14.1 was deployed before the 2026-12-06 teardown. Do not
send session cookies, authorization headers, or other credentials to the
legacy HTTP ALB endpoint.

For a new API deployment, provision these inputs:

1. `auth_secret_arn` and `api_proxy_secret_arn` (see the secret sections below).
1. Set `api_allowed_origins` to the exact production Vercel origin; the Terraform
   default permits only localhost and is not suitable for production login.
1. At least two private subnets (created by `create_network = true`) for the
   internal ALB, in different availability zones.

No custom domain or ACM certificate is needed. Viewers use CloudFront's default
`*.cloudfront.net` certificate. CloudFront reaches the internal ALB through a
CloudFront VPC origin (`aws_cloudfront_vpc_origin`) over HTTP; the traffic stays on
AWS's private network and is not exposed to the internet. Do not add public ALB
listeners or a `0.0.0.0/0` ingress rule. If you later want end-to-end TLS to the
ALB, add a domain, an ACM certificate and an HTTPS listener.

Existing ALB CloudWatch alarms continue to cover API latency and 4xx/5xx rates.
CloudFront distributions have standard request/error/latency metrics in
CloudWatch. The distribution uses `PriceClass_100`; CloudFront request and
data-transfer charges can apply outside any eligible Free Tier quotas, and the
ALB remains a separately billed resource.
## Historical API deployment status

As of 2026-10-12, AP-14.1 was deployed. The then-enabled CloudFront distribution
`d3cp6i4ssmrz6o.cloudfront.net` forwarded HTTPS requests through its VPC origin
to the internal ALB. The `comunio-prod-api` ECS service ran one task
(task-definition revision 5), the RDS instance was available, and the daily
snapshot schedule (`cron(0 6 * * ? *)`) was enabled. On that date, database
migrations and a manual snapshot both completed successfully, and
`https://d3cp6i4ssmrz6o.cloudfront.net/health/ready` and the deployed Vercel
proxy at `/api/proxy/health/ready` both returned HTTP 200.

At that time, the CloudFront hostname was the API base URL in the Vercel
server-side proxy. Do not use the legacy ALB hostname for API requests or
credentials.

The API requires both the AP-13.a proxy bearer token and the AP-14 login session.
Configure the proxy token as
`API_PROXY_SECRET` in Vercel and as the AWS Secrets Manager secret referenced by
`api_proxy_secret_arn`.

The legacy HTTP API endpoint from the earlier deployment is not the production
API endpoint and must not be used:

```text
http://comunio-prod-api-1413412868.eu-central-1.elb.amazonaws.com
```

Historical endpoint checks from before AP-14 (not a current status check):

- `/health/live` -> HTTP 200
- `/health/ready` -> HTTP 200 with database connectivity
- `/api/v1/players?limit=1` -> HTTP 200

The endpoint above is not HTTPS and must not be used for authentication
credentials. The former API endpoint was the HTTPS CloudFront hostname above.

The earlier MVP used `assign_public_ip=true`, an HTTP listener, Vercel CORS for
`https://comunio-data-website.vercel.app`, a mandatory proxy bearer token, and a
separate PostgreSQL read-only user/secret. AP-14.1 replaces direct access to that
HTTP endpoint with CloudFront in front of an internal ALB. The Vercel
server-side proxy must call the CloudFront hostname, never the ALB hostname.
CloudFront is the low-operations ingress choice instead of a separate
ECS/Fargate proxy or API Gateway. AWS WAF and NAT remain future hardening options.
The AWS PowerShell scripts set `AWS_CLI_CONNECT_TIMEOUT=10` and
`AWS_CLI_READ_TIMEOUT=30` and verify `aws sts get-caller-identity` before running.
Expired credentials therefore fail fast instead of leaving an AWS CLI process
waiting indefinitely.

## AP-14.2: authentication secret lifecycle

The API login secret is separate from the Comunio credentials, database URL, and
AP-13.a proxy-token secrets. Create it from an authenticated operator session;
the helper prompts for the username and password without putting credentials in
shell history or command-line arguments:

```powershell
python scripts/aws/manage-auth-secret.py create
```

The helper stores only `username`, a bcrypt Cost-12 `passwordHash`, and a
cryptographically random `jwtSecret` in `comunio/auth`. It prints the secret ARN,
not secret contents. Pass that ARN as `auth_secret_arn` in the protected
Terraform input file; Terraform does not create or read the secret value.

Rotate the login password (existing JWT sessions remain valid):

```powershell
python scripts/aws/manage-auth-secret.py rotate-password
```

Rotate the JWT signing key to revoke all existing sessions:

```powershell
python scripts/aws/manage-auth-secret.py rotate-jwt
```

After either operation, deploy a new API task revision or force a new ECS
deployment so every process discards its cached secret and reads the new
Secrets Manager version. Verify the service is healthy and that login works
before ending the operator session. Do not print, copy into Terraform variables,
or commit the secret JSON or generated values. The task role is granted
`secretsmanager:GetSecretValue` only for the configured auth-secret ARN.

### Emergency API pause

Scale the API service to zero tasks to stop API processing:

```powershell
aws ecs update-service --cluster comunio-prod-cluster --service comunio-prod-api --desired-count 0
```

The CloudFront distribution remains enabled, but requests will not reach a
running API task. Resume using the sequence in “Pause and resume (cost saving)”.

## API database access

The public API service uses a separate PostgreSQL role with `SELECT`-only
permissions and a separate Secrets Manager secret. It must not reuse the ingest
`DATABASE_URL` secret or the Comunio credentials.

Provision the role and raw DSN secret manually from an authenticated operator session:

```powershell
$env:MASTER_DATABASE_URL_SECRET_ARN = "arn:aws:secretsmanager:<region>:<account>:secret:<ingest-database-secret>"
$env:API_DATABASE_URL_SECRET_NAME = "comunio-prod/api-database-url"
$env:API_DATABASE_ROLE = "comunio_api_readonly"
python scripts/aws/provision-api-readonly-user.py
```

The script never prints the password or DSN. The resulting secret contains the raw
`DATABASE_URL` value expected by ECS secret injection. Set the future API task's
`api_database_url_secret_arn` to that secret; the ingest task continues using
`database_url_secret_arn` with its write-capable role.

This repository now includes a lean AWS baseline for the backend ingest job:

- Docker image build from `backend/Dockerfile`
- ECR repository for image storage
- ECS Fargate scheduled task for the manual snapshot runner
- CloudWatch log group for task output
- EventBridge schedule trigger
- Login-retry safeguard (AP-9.2): the container retries a failed Comunio login up to `login_retry_attempts` times (default 3), 5 minutes apart (`login_retry_wait_seconds`, default 300s), before ending the run
- CloudWatch Logs metric filter and alarm (`login-retries-exhausted`) that fires when all login retries are exhausted; optionally notifies `alert_sns_topic_arn`
- Optional managed VPC with public and private subnets
- Optional managed PostgreSQL on RDS with generated `DATABASE_URL` secret
- Low-cost API observability through native ALB CloudWatch alarms for P95, 4xx and 5xx rates

The Terraform now supports two operating modes:

1. Existing infrastructure mode
   Provide existing VPC, subnets, security groups, and Secrets Manager ARNs via variables.

1. Managed MVP mode
   Set `create_network=true` and `create_database=true` to let Terraform create the VPC, subnets, ECS security group, PostgreSQL instance, and a `DATABASE_URL` secret for you.

For a first AWS validation without live Comunio credentials, set `comunio_snapshot_file=/app/tests/sample_snapshot.json`. In that mode the ECS task uses the bundled fixture snapshot instead of live login.

## Expected secrets

Create these secrets before applying Terraform:

1. `database_url_secret_arn`
   Plain string secret containing the full PostgreSQL connection string, for example:

```text
postgresql://user:password@db-host:5432/comunio?sslmode=require
```

1. `comunio_credentials_secret_arn`
   JSON secret consumed by the current backend code:

```json
{
  "username": "user@example.com",
  "password": "super-secret"
}
```

## Deployment flow

1. Build and push the immutable image tag.
1. Confirm the SNS subscription if email alerting is required.
1. Apply Terraform.
1. Run migrations once with an ECS command override.
1. Enable the schedule for recurring snapshots.

When `create_database=true`, Terraform creates the database URL secret automatically and you do not need to provide `database_url_secret_arn`.
When `comunio_snapshot_file` is set, you do not need `comunio_credentials_secret_arn` for the first infrastructure validation.

## Remote Terraform state (AP-10a)

Local state (`terraform.tfstate`) is git-ignored but has no locking, durability, or shared access. The active backend uses a versioned/encrypted S3 bucket with Terraform's native S3 lockfile (`use_lockfile = true`). The existing DynamoDB table is retained as a legacy managed resource and is not used by the active backend. Backend activation changes where live production state lives, so it must be run deliberately, not as part of routine `terraform apply`:

```powershell
aws configure export-credentials --format powershell | Invoke-Expression
terraform init
terraform apply `
  -target=aws_s3_bucket.tfstate `
  -target=aws_s3_bucket_versioning.tfstate `
  -target=aws_s3_bucket_server_side_encryption_configuration.tfstate `
  -target=aws_s3_bucket_public_access_block.tfstate `
  -target=aws_s3_bucket_lifecycle_configuration.tfstate `

# then enable/reconfigure the backend "s3" block in backend.tf
terraform init -migrate-state   # only if the state is still local
terraform init -reconfigure     # use when the state is already in S3
terraform plan                  # verify no unexpected diff
```

Rotation note: `git ls-files`/`git log` confirm `terraform.tfstate*` and `terraform.tfvars` were never committed, so there is no Git/GitHub exposure vector for the RDS master password stored in state. Rotation is therefore treated as a scheduled P2 hardening step (documented in [historical AWS architecture notes](../../docs/architecture/aws-legacy-notes.md) §5.2), not an immediate P1 gate.

## Build and push

```powershell
Set-Location backend
docker build -t comunio-backend-aws:<immutable-tag> .
aws ecr get-login-password --region <region> |
  docker login --username AWS --password-stdin <account>.dkr.ecr.<region>.amazonaws.com
docker tag comunio-backend-aws:<immutable-tag> <account>.dkr.ecr.<region>.amazonaws.com/comunio-backend-ingest:<immutable-tag>
docker push <account>.dkr.ecr.<region>.amazonaws.com/comunio-backend-ingest:<immutable-tag>
```

Windows helper:

```powershell
./scripts/aws/push-image.ps1 -Region eu-central-1
```

## Terraform apply

```powershell
Set-Location infra/aws/terraform
terraform init
Copy-Item terraform.tfvars.example terraform.tfvars
terraform apply
```

Windows helper:

```powershell
./scripts/aws/apply-infra.ps1
```

For an MVP with fully managed networking and database, the example file is already set up for:

- a dedicated VPC
- public ECS subnets with public IP assignment for outbound access
- private RDS subnets
- generated `DATABASE_URL` secret from the created PostgreSQL instance

For the example file, the first deploy path is fixture-based and does not require live Comunio credentials.
For restricted or free-tier AWS accounts, the example also pins `db_backup_retention_days = 1` to satisfy RDS account limits.

## One-time migration run

Use the generated cluster, task definition, and subnets from Terraform outputs.
Override the default snapshot command with the migration runner:

```powershell
aws ecs run-task \
  --cluster <cluster-name> \
  --launch-type FARGATE \
  --task-definition <task-definition-arn> \
  --network-configuration "awsvpcConfiguration={subnets=[subnet-1,subnet-2],securityGroups=[sg-1],assignPublicIp=DISABLED}" \
  --overrides '{"containerOverrides":[{"name":"ingest-runner","command":["python","-m","migrations.runner"]}]}'
```

Windows helper:

```powershell
./scripts/aws/run-migrations.ps1 -AssignPublicIp
```

## Pause and resume (cost saving)

Pause everything that bills per hour. Data, secrets and the CloudFront distribution stay in place.

```powershell
aws events disable-rule --name comunio-prod-snapshot-schedule
aws ecs update-service --cluster comunio-prod-cluster --service comunio-prod-api --desired-count 0
aws rds stop-db-instance --db-instance-identifier comunio-prod-postgres
```

Resume in this order:

```powershell
aws rds start-db-instance --db-instance-identifier comunio-prod-postgres
aws rds wait db-instance-available --db-instance-identifier comunio-prod-postgres
aws ecs update-service --cluster comunio-prod-cluster --service comunio-prod-api --desired-count 1
aws ecs wait services-stable --cluster comunio-prod-cluster --services comunio-prod-api
aws events enable-rule --name comunio-prod-snapshot-schedule
```

Verify with `https://d3cp6i4ssmrz6o.cloudfront.net/health/ready` (HTTP 200).

Notes:

- Run these in `eu-central-1`. With `aws login` profiles export credentials first (see "Terraform apply").
- Do not run `terraform apply` while paused: Terraform reports the rule state, the service count and the DB status as drift and would revert them.
- AWS restarts a stopped RDS instance automatically after 7 days.
- Still billed while paused: internal ALB (about 0.5 EUR/day), RDS storage, Secrets Manager (about 0.40 EUR per secret and month). Interface VPC endpoints are off via `enable_interface_vpc_endpoints = false`.
- For a longer pause run `terraform destroy` instead; rebuilding takes about 15 minutes.

## Manual snapshot run

To trigger the snapshot task once before enabling the scheduler:

```powershell
./scripts/aws/run-snapshot.ps1 -AssignPublicIp
```

## Runtime model

- Default container command runs `python -m src.ingest.runner --run-type manual --mode snapshot`.
- `DATABASE_URL` is injected directly from Secrets Manager by ECS.
- `COMUNIO_SECRET_NAME` is set to the Comunio credentials secret ARN.
- The task role is allowed to call `secretsmanager:GetSecretValue` only for the Comunio credentials secret.
- If Terraform creates the database, the RDS security group only accepts PostgreSQL traffic from the ECS task security group.
- If `comunio_snapshot_file` is set, the task bypasses live Comunio login and can validate the AWS path end to end.
