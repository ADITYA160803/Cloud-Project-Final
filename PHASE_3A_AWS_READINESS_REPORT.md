# Cloud-Chat V2 — Phase 3A AWS Live Integration Readiness Report

**Working Directory**: `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Audit Date**: 2026-11-28  
**AWS Account**: `082229155432`  
**Active Profile / Role**: `cloud-chat-deploy` → `arn:aws:sts::082229155432:assumed-role/CloudChatTerraformDeployRole/...`  
**Region**: `ap-south-1` (Mumbai)  
**Safety Flags**: `ENABLE_MOCK_MODE=True` · `ENABLE_REAL_BOTO3_DEPLOY=False` *(unchanged)*

---

## 9. Final Readiness Classification

* **Overall Multi-Service Integration Test**: **NOT READY**  
  *(Read-only probes against `CloudChatTerraformDeployRole` returned `AccessDenied` / `AccessDeniedException` for S3, RDS, Lambda, ECR, ECS, CloudWatch, Service Quotas, and IAM read/simulation APIs.)*
* **EC2 + Dedicated VPC / Subnet / IGW / Route Table / Security Group Scope**: **READY WITH LIMITATIONS**  
  *(All `ec2:Create*` and `ec2:RunInstances` `DryRun=True` probes succeeded with `DryRunOperation`; IAM write actions `iam:CreateRole`, `iam:AttachRolePolicy`, `iam:CreateInstanceProfile`, `iam:AddRoleToInstanceProfile`, and `iam:PassRole` remain unverified read-only.)*

---

## 1. IAM Permission Matrix (`CloudChatTerraformDeployRole`)

| Service | Action(s) Audited | Probe Method | Result |
| :--- | :--- | :--- | :--- |
| **STS** | `sts:GetCallerIdentity` | Direct call | **VERIFIED (Allowed)** |
| **EC2 / VPC Read** | `ec2:DescribeAvailabilityZones`, `DescribeVpcs`, `DescribeSubnets`, `DescribeRouteTables`, `DescribeSecurityGroups`, `DescribeImages`, `DescribeInstanceTypes` | Direct call | **VERIFIED (Allowed)** |
| **EC2 Offerings** | `ec2:DescribeInstanceTypeOfferings` | Direct call | **DENIED (`UnauthorizedOperation`)** |
| **VPC / Network Write** | `ec2:CreateVpc`, `ec2:CreateSubnet`, `ec2:CreateInternetGateway`, `ec2:CreateRouteTable`, `ec2:CreateSecurityGroup` | `DryRun=True` | **VERIFIED (`DryRunOperation` — Allowed)** |
| **EC2 Write** | `ec2:RunInstances` (in `subnet-067ec34fd443e6195`) | `DryRun=True` | **VERIFIED (`DryRunOperation` — Allowed)** |
| **IAM Read / Simulation** | `iam:ListRoles`, `iam:GetRole`, `iam:ListAttachedRolePolicies`, `iam:SimulatePrincipalPolicy` | Direct call | **DENIED (`AccessDenied`)** |
| **IAM Write** | `iam:CreateRole`, `iam:AttachRolePolicy`, `iam:CreateInstanceProfile`, `iam:AddRoleToInstanceProfile`, `iam:PassRole` | Not testable read-only | **UNVERIFIED** (requires IAM write or `SimulatePrincipalPolicy`) |
| **S3** | `s3:ListAllMyBuckets` | Direct call | **DENIED (`AccessDenied`)** |
| **RDS** | `rds:DescribeDBInstances`, `rds:DescribeDBSubnetGroups` | Direct call | **DENIED (`AccessDenied`)** |
| **Lambda** | `lambda:ListFunctions` | Direct call | **DENIED (`AccessDeniedException`)** |
| **ECR** | `ecr:DescribeRepositories` | Direct call | **DENIED (`AccessDeniedException`)** |
| **ECS** | `ecs:ListClusters` | Direct call | **DENIED (`AccessDeniedException`)** |
| **CloudWatch Logs** | `logs:DescribeLogGroups` | Direct call | **DENIED (`AccessDeniedException`)** |
| **CloudWatch Alarms** | `cloudwatch:DescribeAlarms` | Direct call | **DENIED (`AccessDenied`)** |
| **Service Quotas** | `servicequotas:GetServiceQuota` | Direct call | **DENIED (`AccessDeniedException`)** |

---

## 2. AWS Environment Status

* **Account & Identity**: `082229155432` via `CloudChatTerraformDeployRole` (`cloud-chat-deploy` profile).
* **Configured Region**: `ap-south-1` with 3 available AZs: `ap-south-1a`, `ap-south-1b`, `ap-south-1c`.
* **Existing VPCs**: 1 non-default VPC (`vpc-067c82112084129a7`, `PrimaryVPC`, `10.0.0.0/16`, `IsDefault=False`). **No default VPC** exists.
* **Existing Subnets in `PrimaryVPC`**:
  * `subnet-03b1966c12692d842` (`ap-south-1a`, `10.0.1.0/24`, `PUBLIC`, `map_public_ip_on_launch=True`)
  * `subnet-067ec34fd443e6195` (`ap-south-1b`, `10.0.2.0/24`, `PUBLIC`, `map_public_ip_on_launch=True`)
* **Isolation Policy**: Do **not** modify or delete `PrimaryVPC` or its subnets; use a dedicated test VPC (`10.90.0.0/16`) for future live testing.

---

## 3. Service Availability & Quota Findings

* **EC2 & AMI**: `t3.micro` (`x86_64`, 2 vCPU, 1024 MiB) is available in `ap-south-1`; AL2023 AMI `ami-05521b1f668b4bfd5` (`x86_64`, `/dev/xvda`) is `available`.
* **Service Quotas**: `servicequotas:GetServiceQuota` returned `AccessDeniedException`, so account-specific VPC/vCPU/RDS/EIP quota limits could not be queried. Currently only **1** VPC exists in `ap-south-1` (standard AWS default VPC quota is 5/region, so creating 1 dedicated test VPC is normally well within limits).

---

## 4. Approximate Cost Estimate (Smallest Test Configuration)

*Estimated in `ap-south-1` assuming immediate cleanup after a short (~1 hour) integration test:*
* **VPC, Subnets, IGW, Route Tables, Security Groups, IAM**: \$0.00 (no NAT Gateways or Load Balancers provisioned).
* **EC2 `t3.micro` + 8–20 GiB `gp3` EBS**: ~\$0.01–\$0.02/hr compute + negligible prorated EBS storage (+\$0.005/hr if public IPv4 is attached).
* **S3 / Lambda / ECR / CloudWatch Logs**: Negligible (<\$0.01 for tiny test objects/invocations/logs).
* **RDS `db.t3.micro` (if added later after IAM update)**: ~\$0.02–\$0.03/hr + prorated 20 GiB `gp2`/`gp3` storage.
* **Excluded to Avoid High Charges**: NAT Gateways, Load Balancers (ALB/NLB), Multi-AZ RDS, and long-running ECS Fargate tasks.

---

## 5. Proposed Dedicated-VPC Test Architecture

To avoid touching `PrimaryVPC` (`vpc-067c82112084129a7`), use a self-contained test VPC (`10.90.0.0/16`):
* **Stage 1 (Currently Authorized Scope — EC2 + Networking)**:
  * Dedicated VPC `cc-test-vpc` (`10.90.0.0/16`) + 1 private subnet (`10.90.1.0/24` in `ap-south-1a`) + 1 public subnet (`10.90.2.0/24` in `ap-south-1b`) + IGW + public route table.
  * Dedicated Security Group `cc-test-sg` (TCP 443/80 egress, zero open inbound ports).
  * IAM Role + SSM policy + Instance Profile (`cc-test-ec2-role-*`) + `t3.micro` EC2 instance (8 GiB encrypted `gp3`, IMDSv2).
* **Stage 2 (Requires IAM Policy Expansion First)**:
  * S3 bucket (`cc-test-...`), CloudWatch Log Group (`/cloudchat/test`), ECR repo (`cc-test-repo`), Lambda (`cc-test-fn` with inline zip), RDS (`db.t3.micro` in private subnets), ECS Fargate cluster/service.

---

## 6. Recommended Deployment Sequence

1. **Pre-requisite**: Grant `CloudChatTerraformDeployRole` (out-of-band by account admin) the required IAM permissions for Stage 2 services, and fix the 2 minor Boto3 parameter edge cases (`ecr` `encryptionConfiguration` when `False`, `logs` empty `tags={}`).
2. **Create Dedicated VPC** → **Subnets** → **IGW & Route Table** → **Security Group**.
3. **Create IAM Roles & Instance Profiles** (with propagation wait).
4. **Create CloudWatch Log Group**, **ECR Repository**, **S3 Bucket**.
5. **Launch EC2 / RDS / Lambda / ECS** in dependency order, persisting every created ID incrementally to SQLite.
6. **Run Read-Only Live Verification** (`AWSVerificationService`).

---

## 7. Cleanup Readiness & Sequence

* **Safe to Delete (Tracked in `aws_resource_ids`)**: Test ECS service/cluster, Lambda function, EC2 instance, RDS instance (`SkipFinalSnapshot=True`), RDS subnet group, ECR repo (`force=True`), S3 bucket, CloudWatch log group/alarm, test Security Group, test IAM profile/role, test route table/IGW/subnets/VPC.
* **Never Delete**: `PrimaryVPC` (`vpc-067c82112084129a7`), `subnet-03b1966c12692d842`, `subnet-067ec34fd443e6195`, or any pre-existing SG/role.
* **Cleanup Limitations & Risks**:
  * **User Data**: S3 buckets and RDS DBs may hold data; `cleanup_deployment` requires explicit UI checkbox + `approved=True`.
  * **S3 Versioning**: `cleanup_resources` uses `list_objects_v2` (up to 1,000 current objects) and does not purge old object versions if `versioning=True`.
  * **ECS Task Definitions**: `deregister_task_definition` is not called during cleanup (no cost, but leaves inactive task-definition metadata).
  * **Dependency Delays**: Deleting a VPC/SG fails if ENIs (e.g., from EC2/Lambda/RDS) are still detaching; `ec2_instance` and `rds_instance` use termination/deletion waiters to mitigate this.
  * **Billable Leftovers if Cleanup Fails**: Running EC2/RDS/ECS tasks or unemptied S3/EBS volumes remain billable until manually deleted.

---

## 8. Risks and Blockers

1. **Primary Blocker — Missing IAM Permissions**: `CloudChatTerraformDeployRole` is denied (`AccessDenied`) on S3, RDS, Lambda, ECR, ECS, CloudWatch, Service Quotas, and IAM read/simulation APIs.
2. **Unverified IAM Write Permissions**: `iam:CreateRole`, `iam:AttachRolePolicy`, `iam:CreateInstanceProfile`, `iam:AddRoleToInstanceProfile`, and `iam:PassRole` could not be verified read-only.
3. **Minor Code Edge Cases**: `deploy_ecr_item` (`encryptionConfiguration=None` when `encrypted=False`) and `deploy_cloudwatch_item` (`tags={}` when empty) should be adjusted before live testing those options.
