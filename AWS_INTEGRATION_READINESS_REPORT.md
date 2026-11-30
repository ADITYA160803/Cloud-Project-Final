# Cloud-Chat V2 — AWS Integration Readiness Report

**Project Directory**: `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Audit Date**: 2026-11-28  
**Target Account / Region Verified**: Account `082229155432` · Profile `cloud-chat-deploy` (`CloudChatTerraformDeployRole`) · Region `ap-south-1`  
**Safety Configuration**: `ENABLE_MOCK_MODE=True` · `ENABLE_REAL_BOTO3_DEPLOY=False` (unchanged)

---

## Executive Summary & Final Readiness Status

**Final Readiness Status**: **NOT READY** *(for full multi-service integration test across VPC, IAM, EC2, S3, RDS, Lambda, ECS, ECR, Security Groups, and CloudWatch)*  
*(Note: **READY WITH LIMITATIONS** for an **EC2-only** live test using existing VPC `vpc-067c82112084129a7` and one of its public subnets, pending IAM write permission confirmation on `CloudChatTerraformDeployRole`.)*

The application's core orchestration pipeline—AI parsing (`AIInfrastructureParser`), planning (`InfrastructurePlanner`), in-memory AWS authentication (`AWSAuthService`), canonical plan hashing (`spec_hash`), SQLite audit persistence (`DeploymentRepository`), EC2 Boto3 provisioning (`Boto3Deployer.deploy_ec2`), and live EC2/EBS/SG verification (`AWSVerificationService`)—is implemented and passes all **267** automated unit/integration tests (mocked AWS). However, **only EC2 (with its bundled IAM role, instance profile, EBS root volume, and Security Group)** has a Boto3 deployer, planner, UI, and verifier. S3, RDS, Lambda, ECS, ECR, CloudWatch, and standalone VPC/IAM/SG provisioning are not yet implemented.

---

## 1. Supported Services & Implementation Status

| Service | `AWSService` Enum | AI Parser (`services/ai_parser.py`) | Spec Model (`core/models.py`) | Planner & Cost (`infrastructure_planner.py`, `cost_estimator.py`) | Boto3 Deployer (`services/boto3_deployer.py`) | Live Verification (`aws_verification_service.py`) | UI Support | Status |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **EC2** | `EC2` | Yes | `EC2ResourceSpec` / `NormalizedEC2Spec` | Yes | `deploy_ec2` (`run_instances` + waiter + refresh) | `describe_instances` | Full wizard | **Implemented** |
| **EBS** | Bundled with EC2 | Yes (root volume) | `StorageSpec` | Yes | `BlockDeviceMappings` (dynamic `RootDeviceName`) | `describe_volumes` | Full wizard | **Implemented (Root volume only)** |
| **Security Groups** | Bundled with EC2 | Yes (`security_group_ids`, `allowed_ssh_cidrs`) | `NetworkSpec` | Dependency check + reuse | `create_security_group`, `revoke/authorize_security_group_egress`, `authorize_security_group_ingress` | `describe_security_groups` | Intent + Verification | **Implemented (EC2-bundled)** |
| **IAM (EC2 Role/Profile)** | Bundled with EC2 | Automatic | Implicit in EC2 | Listed in `build_plan` | `create_role`, `attach_role_policy`, `create_instance_profile`, `add_role_to_instance_profile` | Not inspected post-deploy | Plan + Verification | **Implemented (EC2 SSM role only)** |
| **VPC & Subnets** | `VPC` (enum only) | Existing VPC/Subnet IDs only | `NetworkSpec` (references only) | Read-only discovery & route classification (`DependencyResolver`) | **Missing** (no `create_vpc` / `create_subnet` / `create_internet_gateway`) | Read-only VPC/Subnet check on EC2 | Selection dropdowns only | **Discovery Only (No Provisioning)** |
| **S3** | `S3` (enum only) | **Missing** | **Missing** | **Missing** | **Missing** | **Missing** | **Missing** | **Not Implemented** |
| **RDS** | `RDS` (enum only) | **Missing** | **Missing** | **Missing** | **Missing** | **Missing** | **Missing** | **Not Implemented** |
| **Lambda** | **Missing** | **Missing** | **Missing** | **Missing** | **Missing** | **Missing** | **Missing** | **Not Implemented** |
| **ECS** | **Missing** | **Missing** | **Missing** | **Missing** | **Missing** | **Missing** | **Missing** | **Not Implemented** |
| **ECR** | **Missing** | **Missing** | **Missing** | **Missing** | **Missing** | **Missing** | **Missing** | **Not Implemented** |
| **CloudWatch** | **Missing** | **Missing** | **Missing** | **Missing** | **Missing** | **Missing** | **Missing** | **Not Implemented** |

---

## 2. Missing Functionality (Gaps for Full Multi-Service Integration)

1. **AI Parser & Schema (`services/ai_parser.py`, `core/models.py`)**:
   * `SYSTEM_PROMPT` restricts output to `'ec2'` and `InterpretedInfrastructure.resources` is typed as `List[EC2ResourceSpec]`.
   * No Pydantic spec models exist for S3, RDS, Lambda, ECS, ECR, CloudWatch, or standalone VPC/IAM/Security Group resources.
   * No multi-resource or cross-service dependency graph representation (e.g., Lambda → IAM Role + Security Group + VPC Subnets; ECS Task → ECR Repo + IAM Execution Role + CloudWatch Log Group).
2. **Planner & Cost Estimator (`services/infrastructure_planner.py`, `services/cost_estimator.py`)**:
   * `InfrastructurePlanner.plan()` processes only `interpreted.resources[0]` as EC2.
   * `CostEstimator` only has `estimate_ec2(...)` with static pricing for `us-east-1`, `ap-south-1`, `us-west-2`, `eu-west-1`.
3. **Boto3 Provisioners (`services/boto3_deployer.py`)**:
   * Missing provisioners and waiters for:
     * **VPC**: `create_vpc`, `create_subnet`, `create_internet_gateway`, `attach_internet_gateway`, `create_route_table`, `create_route`, `associate_route_table`, optional NAT Gateway.
     * **IAM**: Custom/service-specific roles (Lambda execution, ECS task execution, RDS monitoring) and inline/managed policy attachments.
     * **S3**: `create_bucket` (with `CreateBucketConfiguration` for non-`us-east-1`), `put_bucket_encryption`, `put_public_access_block`, `put_bucket_versioning`.
     * **RDS**: `create_db_subnet_group`, `create_db_instance` + `db_instance_available` waiter.
     * **ECR**: `create_repository` (image scanning, encryption).
     * **ECS**: `create_cluster`, `register_task_definition`, `create_service`.
     * **Lambda**: `create_function` (deployment package zip / ECR image URI, VPC config, env vars).
     * **CloudWatch**: `create_log_group`, `put_retention_policy`, `put_metric_alarm`.
4. **Verification (`services/aws_verification_service.py`)**:
   * Only verifies `i-*` (EC2), `vol-*` (EBS), and `sg-*` (Security Group). No verification for IAM, VPC/Subnets, S3, RDS, Lambda, ECS, ECR, or CloudWatch.
5. **Lifecycle Cleanup / Teardown**:
   * No Boto3 resource deletion/teardown workflow exists in `DeploymentService` or UI for cleaning up integration test resources after a run.
6. **UI Multi-Service Support (`ui/*.py`)**:
   * `ui/intent_view.py`, `ui/resources_view.py`, `ui/verification_view.py`, and `ui/deployment_view.py` assume a single primary EC2 instance (`i-*`) and Security Group (`sg-*`).

---

## 3. IAM Permission Requirements & Verification Status

Read-only checks were performed against profile `cloud-chat-deploy` (`arn:aws:sts::082229155432:assumed-role/CloudChatTerraformDeployRole/...`) in `ap-south-1`.

| Operation / Service | Required IAM Actions | Read-Only Verification Result |
| :--- | :--- | :--- |
| **STS Identity** | `sts:GetCallerIdentity` | **Verified (Allowed)** |
| **EC2 Read / Discovery** | `ec2:DescribeImages`, `ec2:DescribeInstanceTypes`, `ec2:DescribeVpcs`, `ec2:DescribeSubnets`, `ec2:DescribeRouteTables`, `ec2:DescribeSecurityGroups` | **Verified (Allowed)** |
| **EC2 Offerings** | `ec2:DescribeInstanceTypeOfferings` | **Denied** (`UnauthorizedOperation` — non-blocking for `deploy_ec2`) |
| **EC2 & SG Provisioning** | `ec2:RunInstances`, `ec2:CreateSecurityGroup` | **Verified via `DryRun=True`** (`DryRunOperation` — authorized) |
| **EC2 Tagging / SG Rules** | `ec2:CreateTags`, `ec2:AuthorizeSecurityGroupEgress`, `ec2:RevokeSecurityGroupEgress`, `ec2:AuthorizeSecurityGroupIngress`, `ec2:DescribeInstances`, `ec2:DescribeVolumes` | *Not directly DryRun-tested* (standard EC2 write/describe permissions) |
| **IAM Read / Simulation** | `iam:SimulatePrincipalPolicy`, `iam:ListAttachedRolePolicies` | **Denied** (`AccessDenied` on `CloudChatTerraformDeployRole`) |
| **IAM Write (EC2 Role/Profile)** | `iam:CreateRole`, `iam:AttachRolePolicy`, `iam:CreateInstanceProfile`, `iam:AddRoleToInstanceProfile`, `iam:PassRole` | **Unverified** (cannot confirm without write or `iam:SimulatePrincipalPolicy`) |
| **VPC / S3 / RDS / Lambda / ECS / ECR / CloudWatch** | `ec2:CreateVpc`, `ec2:CreateSubnet`, `s3:CreateBucket`, `rds:CreateDBInstance`, `lambda:CreateFunction`, `ecs:*`, `ecr:*`, `logs:*`, `cloudwatch:*` | **Unverified / Not Yet Implemented** |

---

## 4. Networking & Dependency Requirements

* **No Default VPC in `ap-south-1`**: Live `describe_vpcs` confirmed `is_default: false` for the only VPC (`vpc-067c82112084129a7`, `PrimaryVPC`, `10.0.0.0/16`). Any EC2/RDS/Lambda/ECS deployment **must** explicitly specify a VPC and subnet(s).
* **Subnets in `vpc-067c82112084129a7`**:
  * `subnet-067ec34fd443e6195` (`ap-south-1b`, `10.0.2.0/24`, `PUBLIC`, `map_public_ip_on_launch: true`)
  * `subnet-03b1966c12692d842` (`ap-south-1a`, `10.0.1.0/24`, `PUBLIC`, `map_public_ip_on_launch: true`)
* **Networking Gap**: There are **no private subnets** in `PrimaryVPC`. RDS DB subnet groups and private EC2/Lambda workloads typically require isolated/private subnets across at least 2 AZs (`ap-south-1a`, `ap-south-1b` exist, but both are currently `PUBLIC`).
* **Dependency Ordering (for future multi-service support)**:
  1. `VPC` → `Subnets` + `IGW` + `Route Tables` → `Security Groups`
  2. `IAM Roles` & `Instance Profiles` (with propagation wait)
  3. `ECR` repositories & `CloudWatch` log groups
  4. `S3` buckets
  5. `RDS` DB Subnet Group → `RDS` instance
  6. `EC2` / `Lambda` / `ECS` Cluster & Service

---

## 5. Approval, Idempotency, Recovery & Persistence Review

* **Approval & Integrity**: `DeploymentService.execute_deployment` enforces `ApprovalStatus.APPROVED`, `spec_hash(spec)` integrity, and `aws_account_id` / `aws_region` matching.
* **Duplicate Prevention**: `IN_PROGRESS`, `COMPLETED`, and `PARTIALLY_DEPLOYED` block re-execution in `DeploymentService`.
* **Incremental Persistence & Partial Failure**: `Boto3Deployer.deploy_ec2` invokes `on_resource_created` immediately after each resource is created, persisting `aws_resource_ids` to SQLite (`DeploymentRepository.update_deployment_record`). Failures never auto-delete created AWS resources.
* **Recovery**: `FAILED` deployments (0 resources) can be retried after re-approval. `PARTIALLY_DEPLOYED` deployments preserve partial IDs and logs in SQLite, though automated resume/cleanup of partial resources is manual.
* **Verification & History**: `AWSVerificationService` records structured conformance checks to `verification_details` in SQLite; `ui/deployment_view.py`, `ui/history_view.py`, `ui/resources_view.py`, and `ui/verification_view.py` all read from SQLite without Terraform state files.

---

## 6. Test Coverage & Results

Executed full test suite (`python -m pytest -q --tb=short`) in `Cloud-Chat-V2-Copy`:
* **Result**: **267 passed, 0 failed** (all AWS/Boto3 calls in tests are mocked; no real AWS resources created).
* Covers: AI parser, AMI resolver, dependency resolver, cost estimator, AWS auth, Boto3 EC2 deployer (including AL2023/Ubuntu root devices, waiter refresh, waiter timeout, SG reuse, partial failures), deployment service, approval lifecycle, SQLite repository, verification service, and UI smoke/navigation tests.
* **Gap**: Zero automated integration tests against real AWS or for S3/RDS/Lambda/ECS/ECR/CloudWatch/VPC creation.

---

## 7. Potential Deployment Risks

1. **IAM Role Creation Failure**: `CloudChatTerraformDeployRole` may or may not have `iam:CreateRole` / `iam:PassRole` permissions (unverifiable read-only).
2. **Orphaned Resources on Partial Failure**: Because Cloud-Chat intentionally never auto-deletes resources on failure, a failed test run leaves behind IAM roles/profiles, Security Groups, or EC2 instances that must be cleaned up manually until a teardown feature is added.
3. **Public Subnet Exposure**: Deploying to `PrimaryVPC` subnets places resources in `PUBLIC` subnets with `map_public_ip_on_launch=True` unless `AssociatePublicIpAddress=False` is explicitly set on the ENI (handled for EC2 in `Boto3Deployer`).
4. **Long-Running Waiters**: RDS (`create_db_instance`) and ECS services can take 5–15 minutes to become available, which will block synchronous Streamlit requests unless handled asynchronously or with bounded polling.

---

## 8. Estimated AWS Cost Categories (Integration Test)

* **Low / Free-Tier Eligible (if account qualifies) or Low Hourly**:
  * **EC2 (`t3.micro`) + EBS (`gp3`)**: Billed per instance-hour + GiB-month; public IPv4 billed per hour while attached.
  * **S3**: Billed per GB stored and API requests (negligible for empty/small test bucket).
  * **Lambda**: Pay-per-request and GB-second (negligible for test invocations).
  * **ECR / CloudWatch Logs**: Billed per GB stored/ingested (negligible for small test images/logs).
  * **IAM / VPC / Subnets / Security Groups**: No base hourly charge (unless NAT Gateways or VPC Endpoints are added).
* **Higher Cost Risk**:
  * **RDS**: Billed per DB instance-hour + provisioned storage even when idle.
  * **NAT Gateway** (if added for private subnets): Hourly charge + per-GB data processing charge.
  * **ECS on EC2 / Fargate**: Billed per vCPU-hour and GB-hour while tasks run.

---

## 9. Recommended End-to-End Deployment Sequence

1. **Phase A (Current Scope — Live EC2 Smoke Test)**:
   * Test `Boto3Deployer.deploy_ec2` in `ap-south-1` using `vpc-067c82112084129a7` and `subnet-067ec34fd443e6195` to confirm IAM + SG + EC2 + EBS + live `AWSVerificationService`.
2. **Phase B (Core Foundation Services)**:
   * Add `Boto3Deployer` handlers + specs + verifiers for **VPC/Subnets**, **IAM**, **Security Groups**, and **S3**.
3. **Phase C (Compute, Data & Observability Services)**:
   * Add **CloudWatch**, **ECR**, **Lambda**, **ECS**, and **RDS** handlers with bounded waiters and dependency ordering.
4. **Phase D (Teardown / Cleanup)**:
   * Add `cleanup_deployment(deployment_id)` in `DeploymentService` / `Boto3Deployer` to delete tracked `aws_resource_ids` in reverse dependency order for safe test cleanup.

---

## 10. Cleanup Plan (After Future Live Integration Tests)

Delete provisioned test resources in reverse dependency order using the `aws_resource_ids` recorded in SQLite:
1. Terminate **EC2 instances** (`ec2.terminate_instances`) and wait for `instance_terminated`; delete **ECS services/clusters**, **Lambda functions**, and **RDS instances** (`skip_final_snapshot=True` for test DBs).
2. Delete **ECR repositories** (`force=True`) and empty/delete **S3 buckets**; delete **CloudWatch log groups**.
3. Delete **Security Groups** (`ec2.delete_security_group`, after ENIs detach).
4. Detach policies from **IAM roles**, remove roles from **Instance Profiles**, delete **Instance Profiles**, and delete **IAM roles**.
5. Delete any test-created **Subnets / Route Tables / IGW / VPCs** (never delete `PrimaryVPC` `vpc-067c82112084129a7`).
