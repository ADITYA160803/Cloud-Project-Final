# Cloud-Chat V2 — Phase 7 Controlled Live AWS Preflight & Deployment Readiness Report

**Assessment Date:** 2026-11-29  
**Mode:** Strictly Read-Only Preflight (zero AWS resources created, modified, or deleted)  
**Project Directory:** `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`

---

## 1. AWS Identity & Region Verification

| Check | Expected | Observed (Live STS) | Status |
|---|---|---|---|
| **AWS Account ID** | `082229155432` | `082229155432` | **READY** |
| **Target Region** | `ap-south-1` | `ap-south-1` | **READY** |
| **Authenticated Identity** | `cloud-chat-deploy` profile | `arn:aws:sts::082229155432:assumed-role/CloudChatTerraformDeployRole/botocore-session-...` | **READY** |
| **Underlying IAM Role** | `CloudChatTerraformDeployRole` | `arn:aws:iam::082229155432:role/CloudChatTerraformDeployRole` | **READY** |

*(No access keys, secret keys, or session tokens were logged or displayed.)*

---

## 2. IAM Permission Matrix

Read-only checks were performed using `iam:SimulatePrincipalPolicy` on `CloudChatTerraformDeployRole`, `iam:ListAttachedRolePolicies`, and read-only service `describe_*`/`list_*` calls.

> [!IMPORTANT]
> Policy simulation alone does not prove every future API call will succeed or fail when conditions/tags/resource ARNs differ from the simulated `*` context. However, direct read-only API `AccessDenied` responses definitively prove missing service permissions on the current role.

| Service | Confirmed Allowed (Read-Only) | Denied / `implicitDeny` Observed | Undetermined / Condition-Scoped | Readiness |
|---|---|---|---|---|
| **EC2** | `ec2:DescribeInstances`, `ec2:DescribeImages` (verified in earlier live runs) | `ec2:RunInstances`, `TerminateInstances`, `CreateSecurityGroup`, `DeleteSecurityGroup` returned `implicitDeny` under `*` simulation (likely resource/tag-scoped in policy, as EC2 + SG succeeded in prior live runs) | Exact condition keys on `RunInstances` / `CreateSecurityGroup` (`iam:ListAttachedRolePolicies` returned `AccessDenied`) | **READY WITH WARNINGS** |
| **VPC / Networking** | `ec2:DescribeVpcs`, `DescribeSubnets`, `DescribeRouteTables`, `DescribeInternetGateways` | `ec2:DescribeNatGateways`, `ec2:DescribeVpcEndpoints` returned `UnauthorizedOperation`; `CreateVpc`/`CreateSubnet` `implicitDeny` under `*` | Condition-scoped VPC/subnet creation (Stage 1 VPC succeeded earlier) | **READY WITH WARNINGS** |
| **IAM** | Execution-role creation succeeded in prior EC2 runs | `iam:ListAttachedRolePolicies` (`AccessDenied`); `CreateRole`/`DeleteRole`/`PassRole` `implicitDeny` under `*` (likely scoped to `app-server-role-*`) | Service-specific role prefixes (`lambda`, `ecs-tasks`, `rds`) cannot be verified without `iam:ListAttachedRolePolicies` | **NOT VERIFIED** |
| **S3** | None | `s3:ListAllMyBuckets` returned **`AccessDenied`**; `s3:CreateBucket`, `DeleteBucket`, `PutBucketEncryption`, `PutBucketPublicAccessBlock`, `PutBucketVersioning`, `HeadBucket` all `implicitDeny` | None | **BLOCKED** |
| **RDS** | None | `rds:DescribeDBInstances`, `rds:DescribeDBSubnetGroups` returned **`AccessDenied`**; `CreateDBInstance`, `DeleteDBInstance`, `CreateDBSubnetGroup` all `implicitDeny` | None | **BLOCKED** |
| **Lambda** | None | `lambda:ListFunctions` returned **`AccessDeniedException`**; `CreateFunction`, `DeleteFunction`, `GetFunction` all `implicitDeny` | None | **BLOCKED** |
| **ECR** | None | `ecr:DescribeRepositories` returned **`AccessDeniedException`**; `CreateRepository`, `DeleteRepository` all `implicitDeny` | None | **BLOCKED** |
| **ECS** | None | `ecs:ListClusters` returned **`AccessDeniedException`**; `CreateCluster`, `RegisterTaskDefinition`, `CreateService`, `DescribeClusters`, `DescribeServices` all `implicitDeny` | None | **BLOCKED** |
| **ELBv2 / ALB** | None | `elasticloadbalancing:DescribeLoadBalancers`, `DescribeTargetGroups` returned **`AccessDenied`**; `CreateLoadBalancer`, `CreateTargetGroup`, `CreateListener` all `implicitDeny` | None | **BLOCKED** |

---

## 3. Existing Infrastructure Inventory (`ap-south-1`, Account `082229155432`)

### Protected Unrelated VPC (`vpc-067c82112084129a7` — `PrimaryVPC`)
- **VPC:** `vpc-067c82112084129a7`, CIDR `10.0.0.0/16`, `IsDefault: false`
- **Subnets:** `subnet-03b1966c12692d842` (`10.0.1.0/24`, `ap-south-1a`, `MapPublicIpOnLaunch=True`), `subnet-067ec34fd443e6195` (`10.0.2.0/24`, `ap-south-1b`, `MapPublicIpOnLaunch=True`)
- **IGW / RT:** `igw-04bd4a62a5ef9989d`, `rtb-0fe1ae8a254708f62`
- **Active EC2 Instances:** `i-0248820d4d81a7316` (`Original-Forensic-EC2`, `running`), `i-0dde873f4e6b244a7` (`Analyst-Forensic-EC2`, `running`)
- **Security Groups:** `sg-018337db708dec1b7`, `sg-06b5b95c6766bca27`, `sg-014fb7c39fa8f016f`, `sg-02046b4b95433d255`, `sg-03f226a76857920c3`, `sg-0fd9c9fa5eef5fb31`

### Dedicated Stage 1 VPC (`vpc-0d7185276e8dfb35c` — `cc-stage1-vpc`)
- **VPC:** `vpc-0d7185276e8dfb35c`, CIDR `10.90.0.0/16`, `IsDefault: false`
- **Subnets:**
  - `subnet-0429a10a0483ca837` (`cc-stage1-private-a`, `10.90.1.0/24`, `ap-south-1a`, `MapPublicIpOnLaunch=False`, main isolated RT `rtb-09fc0b83211354c4b`)
  - `subnet-029d51cfb5f292245` (`cc-stage1-public-b`, `10.90.2.0/24`, `ap-south-1b`, `MapPublicIpOnLaunch=True`, public RT `rtb-0ea0a05c43df6c920` → `0.0.0.0/0` via `igw-08b7cad4990bca135`)
- **Active EC2 Instances in Stage 1 VPC:** **0** (previous test instances `i-0c09ac6075dbe193d` and `i-0f3f32151b3c66516` are `terminated`).
- **Security Groups in Stage 1 VPC:** `sg-05f95d2450c1ced53` (`default`), `sg-0e18a0351e4532d2e` (`app-server-sg-b6dd326f`, leftover from `b6dd326f`).
- **NAT Gateways / VPC Endpoints:** `UnauthorizedOperation` on `ec2:DescribeNatGateways` and `ec2:DescribeVpcEndpoints` (from Stage 1 design & route table `rtb-09fc0b83211354c4b`, no NAT route exists).
- **S3 / RDS / Lambda / ECR / ECS / ALB:** **NOT VERIFIED** due to `AccessDenied` on `List*` / `Describe*` APIs.

---

## 4. Networking Readiness Matrix (`vpc-0d7185276e8dfb35c`)

| Requirement | Observed State | Status |
|---|---|---|
| **Two-AZ private subnets for RDS** | Only 1 private subnet (`ap-south-1a`) exists; 0 private subnets in a second AZ | **BLOCKED** |
| **Two-AZ public subnets for Internet-facing ALB** | Only 1 public subnet (`ap-south-1b`) exists; 0 public subnets in a second AZ | **BLOCKED** |
| **Private ECS Fargate connectivity to ECR** | Private subnet `ap-south-1a` has only `local` route (`rtb-09fc0b83211354c4b`); no NAT route; `DescribeVpcEndpoints`/`DescribeNatGateways` unauthorized | **BLOCKED** |
| **NAT Gateway & ECR VPC Endpoint availability** | Cannot directly query (`UnauthorizedOperation`); route table shows no NAT Gateway route | **NOT VERIFIED** |
| **IGW & public route configuration** | `igw-08b7cad4990bca135` attached; `rtb-0ea0a05c43df6c920` routes `0.0.0.0/0` → IGW for `subnet-029d51cfb5f292245` | **READY** |
| **Security Group VPC alignment** | Planner + Boto3 enforce explicit `vpc_id` with no default VPC fallback | **READY** |
| **EC2 public/private connectivity & SSM** | Private subnet / no-public-IP instances cannot reach public `ssm.ap-south-1.amazonaws.com` without NAT or SSM VPC endpoints; public-IP EC2 in `subnet-029d51cfb5f292245` can reach IGW | **Requires user decision** |

---

## 5. Service-by-Service Live Deployment Readiness

| Service | Application Code & Tests (Mocked) | Live AWS IAM & Networking | Overall Live Readiness |
|---|---|---|---|
| **VPC** | Ready | Provisioned & verified (`vpc-0d7185276e8dfb35c`) | **READY WITH WARNINGS** |
| **EC2 + SG + IAM** | Ready (fixes verified) | Proven in prior live runs; IAM simulation shows condition-scoped policy | **READY WITH WARNINGS** |
| **S3** | Ready | `s3:ListAllMyBuckets` & S3 actions denied on `CloudChatTerraformDeployRole` | **BLOCKED** (IAM) |
| **RDS** | Ready | `rds:*` denied on role + Stage 1 VPC lacks 2-AZ private subnets | **BLOCKED** (IAM + Network) |
| **Lambda** | Ready | `lambda:*` denied on role | **BLOCKED** (IAM) |
| **ECR** | Ready | `ecr:*` denied on role | **BLOCKED** (IAM) |
| **ECS Fargate** | Ready | `ecs:*` denied on role + private subnet lacks NAT/VPC endpoints | **BLOCKED** (IAM + Network) |
| **ALB** | Ready | `elasticloadbalancing:*` denied on role + Stage 1 VPC lacks 2-AZ public subnets | **BLOCKED** (IAM + Network) |

---

## 6. Cost Considerations (No Live Paid Resources Created)

Live AWS Pricing API was not queried (`pricing:GetProducts` not configured/invoked); exact real-time regional dollar rates are marked **Unavailable** (no numbers invented):
- **EC2 + EBS:** Hourly instance compute rate (`t3.micro`) + monthly GB-month EBS (`gp3`) + snapshot storage.
- **S3:** GB-month storage + PUT/GET/LIST requests + data transfer out.
- **RDS:** Hourly DB instance hours + allocated GB-month storage + backup storage beyond free tier.
- **Lambda:** Per-request invocation fee + GB-second compute duration.
- **ECR:** GB-month container image storage + data transfer out.
- **ECS Fargate:** Per-second vCPU + GB-memory charges while `desiredCount > 0`.
- **ALB:** Hourly load balancer charge + Load Balancer Capacity Units (LCUs).
- **NAT Gateway / VPC Interface Endpoints (if later approved):** Hourly gateway/endpoint charge + per-GB data processing.

---

## 7. Application Configuration Assessment

Inspected `config.py` and `.env` key names (no secret values printed or modified):
- `.env` keys present: `GROQ_API_KEY`, `DEFAULT_AI_PROVIDER`, `GROQ_MODEL`, `ENABLE_MOCK_MODE`, `ENABLE_REAL_BOTO3_DEPLOY`, `AWS_DEFAULT_REGION`, `SQLITE_DB_PATH`, `WORKSPACE_ROOT`, `LOG_LEVEL`.
- `ENABLE_MOCK_MODE`: `False`
- `ENABLE_REAL_BOTO3_DEPLOY`: `True`
- `config.is_real_deployment_allowed()`: `True`
- `AWS_DEFAULT_REGION`: `ap-south-1`
- SQLite database (`database/cloud_chat.db`): Present and operational (`db_exists=True`).
- **Status:** **READY**

---

## 8. Deployment Safety Assessment

| Safety Control | Status | Notes |
|---|---|---|
| Single explicit approval before deployment (`require_per_resource_approval=False`) | **READY** | Enforced in `DeploymentService` and UI |
| Separate explicit cleanup approval (`approved=True`) | **READY** | Raises `ApprovalError` otherwise |
| External IAM role preservation | **READY** | Cleanup targets only `aws_resource_ids` |
| Shared VPC/networking protection | **READY** | Child deployments never record Stage 1 VPC/subnets |
| Non-empty S3 / ECR force-delete protection | **READY** | `CLEANUP_BLOCKED` when objects/images exist |
| RDS deletion protection & final-snapshot confirmation | **READY** | Blocks deletion unless confirmed & unprotected |
| Partial deployment tracking & secret redaction | **READY** | Incremental SQLite IDs + `redact_secrets()` |
| **Pre-deployment IAM permission gate gap** | **READY WITH WARNINGS** | `CloudChatTerraformDeployRole` lacks `iam:ListAttachedRolePolicies` and `iam:SimulatePrincipalPolicy` returns `implicitDeny` for condition-scoped EC2/IAM actions, which can block real EC2 execution if the permission gate is strict unless scoped simulation is used |

---

## 9. Blockers & Recommended Actions

1. **IAM Role Permissions (`CloudChatTerraformDeployRole`):**
   - **Blocker:** Currently lacks permissions for **S3, RDS, Lambda, ECR, ECS, and ELBv2/ALB** (plus `ec2:DescribeNatGateways`, `ec2:DescribeVpcEndpoints`, `ssm:DescribeInstanceInformation`, and `iam:ListAttachedRolePolicies`).
   - **Action:** Administrator must explicitly grant scoped permissions in `CloudChatTerraformDeployRole` for each Phase 1–5 service you intend to deploy live.
2. **Stage 1 VPC (`vpc-0d7185276e8dfb35c`) 2-AZ & Egress Topology:**
   - **Blocker:** Only 1 public subnet (`ap-south-1b`) and 1 private subnet (`ap-south-1a`) exist, with no NAT Gateway or VPC endpoints.
   - **Action:** Decide whether to approve adding a 2nd public subnet (`ap-south-1a`) for ALB, a 2nd private subnet (`ap-south-1b`) for RDS, and NAT Gateway / VPC endpoints for private Fargate/SSM connectivity.

---

## 10. Overall Live Readiness Conclusion

- **EC2 + Security Group + IAM (in `subnet-029d51cfb5f292245`):** **READY WITH WARNINGS** *(application & prior live runs verified; condition-scoped IAM simulation and no-public-IP SSM reachability noted).*
- **S3, RDS, Lambda, ECR, ECS Fargate, ALB (Live AWS):** **BLOCKED** *(application code and 379 mocked tests are ready, but `CloudChatTerraformDeployRole` currently returns `AccessDenied` for those services and `vpc-0d7185276e8dfb35c` lacks 2-AZ subnets/NAT).*
