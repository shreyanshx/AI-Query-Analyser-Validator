# AIQAV AWS Infrastructure & Deployment Guide

This directory provides reproducible **Infrastructure as Code** (`cloudformation/aiqav-infra.yaml`) and instance provisioning scripts to deploy **AI Query Analyser & Validator** on AWS (`ap-south-1` or any region).

## What `cloudformation/aiqav-infra.yaml` Provisions

1. **VPC & Subnets (`10.42.0.0/16`)**:
   - `PublicSubnetA` (`10.42.1.0/24`) & `PublicSubnetB` (`10.42.2.0/24`) across two Availability Zones with an Internet Gateway.
   - `PrivateSubnetA` (`10.42.11.0/24`) & `PrivateSubnetB` (`10.42.12.0/24`) with isolated private routing (zero public internet exposure for databases).
2. **Three-Tier Security Groups**:
   - `aiqav-alb-sg`: Inbound TCP `80` from `0.0.0.0/0`.
   - `aiqav-ec2-sg`: Inbound TCP `80` **only** from `aiqav-alb-sg` (EC2 cannot be hit directly from the public internet; managed via AWS SSM Session Manager).
   - `aiqav-rds-sg`: Inbound TCP `5432` **only** from `aiqav-ec2-sg`.
3. **Database Tier — Private RDS PostgreSQL with IAM Read-Only Auth**:
   - `db.t4g.micro` PostgreSQL 16 (`aiqavdb`) in Private Subnets (`PubliclyAccessible: false`), encrypted gp3 storage, `EnableIAMDatabaseAuthentication: true`, and AWS-managed master secret in Secrets Manager.
   - During EC2 bootstrap, `init_rds_readonly.py` creates the `aiqav_readonly` PostgreSQL user, grants `rds_iam` + `SELECT`-only privileges (`default_transaction_read_only = on`), and seeds sample tables (`customers`, `products`, `orders`, `order_items`, `departments`, `employees`).
   - At runtime, FastAPI connects **exclusively** as `aiqav_readonly` using short-lived 15-minute SigV4 IAM auth tokens (`rds-db:connect`).
4. **Authentication — Amazon Cognito**:
   - `CognitoUserPool` (email sign-in & verification) + `CognitoUserPoolClient` (public SPA client, no client secret).
5. **Compute & Routing — ALB + Amazon Linux 2023 EC2 `t3.micro` (+ Optional Route 53)**:
   - Internet-facing Application Load Balancer forwarding HTTP `:80` to EC2 target group (health check `GET /health`).
   - Optional conditional `AWS::Route53::HostedZone` + Alias `A` record when `DomainName` parameter is supplied.
   - EC2 `t3.micro` running Nginx (`aiqav.conf`) and Gunicorn/Uvicorn (`aiqav-backend.service`), with an IAM Role granting `rds:DescribeDBInstances`, `rds-db:connect` (on `dbuser:*/aiqav_readonly`), `bedrock:InvokeModel`, `secretsmanager:GetSecretValue`, CloudWatch Logs, and SSM Session Manager.

## Deploy / Update Stack

```bash
aws cloudformation deploy \
  --template-file deployment/cloudformation/aiqav-infra.yaml \
  --stack-name aiqav-stack \
  --capabilities CAPABILITY_NAMED_IAM \
  --region ap-south-1 \
  --profile shruti
```

## Re-deploy Latest Application Code on EC2 via SSM

```bash
aws ssm send-command \
  --instance-ids <EC2InstanceId> \
  --document-name "AWS-RunShellScript" \
  --parameters 'commands=["REPO_BRANCH=feature/sql-analyzer-platform bash /opt/aiqav/AI-Query-Analyser-Validator/deployment/bootstrap.sh"]' \
  --region ap-south-1 \
  --profile shruti
```
