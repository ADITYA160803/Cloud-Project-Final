# Cloud-Chat V2 — Phase 5 First Real AWS Deployment Precheck

**Working Directory**: `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Date**: 2026-11-28  
**References**:
- [PHASE_4F_FINAL_PERMISSION_CHECK_REPORT.md](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/PHASE_4F_FINAL_PERMISSION_CHECK_REPORT.md) (`46/46 VERIFIED_ALLOWED`, `cleanup_ready=True`, `ready=True`)
- [PHASE_3B_STAGE1_DEPLOYMENT_PLAN.md](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/PHASE_3B_STAGE1_DEPLOYMENT_PLAN.md)

**Current Safety Flags**: `ENABLE_MOCK_MODE=True` · `ENABLE_REAL_BOTO3_DEPLOY=False` *(unchanged; live execution intentionally locked)*

---

## 1. Exact Stage 1 Target Configuration

- **AWS Profile / Account / Region**: `cloud-chat-deploy` · Account `082229155432` · `CloudChatTerraformDeployRole` · `ap-south-1`
- **Dedicated Stage 1 Test VPC**: `cc-stage1-vpc` (`10.90.0.0/16`), `cc-stage1-vpc-igw`, `cc-stage1-private-a` (`10.90.1.0/24`, `ap-south-1a`), `cc-stage1-public-b` (`10.90.2.0/24`, `ap-south-1b`, `MapPublicIpOnLaunch=True`), `cc-stage1-vpc-public-rt` (`0.0.0.0/0 -> IGW`).
- **PrimaryVPC Isolation**: `PrimaryVPC` (`vpc-067c82112084129a7`) and its subnets are **not** referenced, modified, or targeted for cleanup.
- **EC2 & IAM Spec (Stage 1 Guardrail Locked)**:
  - `ec2_spec.name`: `cc-stage1-app` *(must start with `cc-stage1-`)*
  - `instance_type`: `t3.micro`
  - `region`: `ap-south-1`
  - `ami_id`: `ami-05521b1f668b4bfd5` (AL2023)
  - `storage`: `8` GiB `gp3`, `Encrypted=True`, `DeleteOnTermination=True`, `/dev/xvda`
  - `MetadataOptions`: IMDSv2 enforced (`HttpTokens=required`, `HttpPutResponseHopLimit=1`)
  - `Security Group`: `cc-stage1-app-sg-<short_id>` — **0 inbound rules**; outbound TCP 443 and TCP 80 only
  - `IAM Role / Profile`: `cc-stage1-app-role-<short_id>` (`AmazonSSMManagedInstanceCore`) + `cc-stage1-app-profile-<short_id>` (both `<= 64` chars)

---

## 2. Approval, Tracking, Verification & Cleanup Flow Verification

Verified in [services/deployment_service.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/deployment_service.py) and [services/boto3_deployer.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/boto3_deployer.py):

1. **Approval & Plan Integrity**:
   - `execute_deployment()` / `execute_stage1_deployment()` verifies `record.approval_status == ApprovalStatus.APPROVED`, prevents duplicate runs (`IN_PROGRESS`, `COMPLETED`, `PARTIALLY_DEPLOYED`), and recalculates `spec_hash(spec)` against `record.plan_hash` and `approved_plan_hash`.
   - `validate_stage1_deployment_spec()` locks Stage 1 to `Boto3Deployer.deploy_ec2()`, `ap-south-1`, `t3.micro`, and `cc-stage1-` naming, and `AWSPermissionService.check_stage1_readiness()` runs before any Boto3 provisioning call.
2. **Incremental Resource Tracking**:
   - `on_resource_created=_persist_incremental_resources` persists each created resource ID into `record.aws_resource_ids` in SQLite immediately upon creation. On failure, auto-destroy is disabled and partial IDs are preserved.
3. **Post-Deploy Verification**:
   - `DeploymentService.verify_deployment()` invokes `AWSVerificationService.verify_deployment(..., is_mock=False)` to inspect `describe_instances`, `describe_volumes`, and `describe_security_groups` in `ap-south-1`.
4. **Targeted Cleanup Isolation**:
   - `DeploymentService.cleanup_deployment(deployment_id, approved=True)` requires explicit `approved=True`, verifies `record.aws_account_id == identity.account_id`, and deletes **only** `created_ids = list(record.aws_resource_ids or [])` in strict reverse dependency order via `cleanup_resources()`. Pre-existing resources (including `PrimaryVPC`) are never targeted.

---

## 3. Estimated Costs (Before Deployment)

- **VPC, Subnets, IGW, Route Table, Security Group, IAM Role & Profile**: `\$0.00`
- **EC2 `t3.micro` + 8 GiB `gp3` + Public IPv4 (~1 hour verification window)**: `~\$0.01–\$0.02` total (`~\$0.0114/hr` compute + `\$0.005/hr` public IPv4 + prorated EBS).
- **Risk if left running**: `~\$10–\$14/month`; execute `cleanup_deployment(deployment_id, approved=True)` immediately after verification.

---

## 4. Readiness Verdict & Remaining Blockers

**Verdict**: **READY FOR OPERATOR-APPROVED FIRST LIVE DEPLOYMENT (PENDING 2 PRE-FLIGHT STEPS BELOW)**

### Remaining Blockers
1. **Safety Flags Currently Locked (Intentional)**:
   - [.env](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/.env#L10-L11) still has `ENABLE_MOCK_MODE=True` and `ENABLE_REAL_BOTO3_DEPLOY=False`. `AppConfig.is_real_deployment_allowed()` returns `False` until an operator explicitly flips them to `ENABLE_MOCK_MODE=False` and `ENABLE_REAL_BOTO3_DEPLOY=True` for the live test window.
2. **Stage 1 VPC Provisioning Coordination**:
   - `DeploymentService.execute_stage1_deployment()` locks to `Boto3Deployer.deploy_ec2()` (which creates IAM Role, Instance Profile, Security Group, and EC2 Instance inside a provided `vpc_id`/`subnet_id`, and rejects `service_specs`).
   - Because `cc-stage1-vpc` (`10.90.0.0/16`) does not yet exist in `ap-south-1`, the Stage 1 VPC/subnets/IGW/route table must either be provisioned first as a tracked VPC-only deployment (`deploy_vpc_item` via `deploy_stack` with `service_specs=[VPC]`, passing its `vpc_id` and `cc-stage1-public-b` `subnet_id` into `execute_stage1_deployment()`), **or** `deploy_ec2()` must target a freshly created `cc-stage1-vpc` so `PrimaryVPC` (`vpc-067c82112084129a7`) is never used.

---

## 5. Safety Confirmation

- `ENABLE_MOCK_MODE=True` and `ENABLE_REAL_BOTO3_DEPLOY=False` remain unchanged.
- No AWS resources were deployed, terminated, or modified; no IAM policies or credentials were modified; `Cloud-Chat-V2` was not touched.
