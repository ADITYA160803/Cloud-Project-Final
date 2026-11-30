# Cloud-Chat V2 — Phase 5 Final Pre-Flight Report

**Working Directory**: `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Date**: 2026-11-28  
**Safety Flags**: `ENABLE_MOCK_MODE=True` · `ENABLE_REAL_BOTO3_DEPLOY=False` *(unchanged)*

---

## A. Pre-Flight Check Results (PASS / FAIL)

| Check | Status | Details Verified in Source Code |
| :--- | :--- | :--- |
| **1. VPC-only deployment** | **PASS** *(with note)* | `deploy_vpc_item()` ([services/boto3_service_handlers.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/boto3_service_handlers.py#L178-L238)) via `Boto3Deployer.deploy_stack()` creates VPC, IGW, subnets, and route table, persists `aws_resource_ids` incrementally to SQLite via `on_resource_created`, and populates `ref_map` (`vpc_id`, `<logical_id>:<subnet_name>`) + `state_resources`. *Note: `DeploymentService._execute_real_deployment()` returns `resources` (`state_resources`) and `resource_ids`, not `ref_map` directly.* |
| **2. EC2 handoff** | **PASS** *(with note)* | `execute_stage1_deployment()` ([services/deployment_service.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/deployment_service.py#L49-L60)) routes strictly to `Boto3Deployer.deploy_ec2()`, which uses `ec2_spec.network.vpc_id` and `ec2_spec.network.subnet_id` directly (never querying `PrimaryVPC`). Approval (`ApprovalStatus.APPROVED`) and `spec_hash` verification remain enforced. *Note: caller must supply non-empty `vpc_id` and `subnet_id` so EC2 does not fall back to an AWS default VPC.* |
| **3. Approval gates (per-resource pause)** | **FAIL** | `DeploymentService.execute_deployment()` / `execute_stage1_deployment()` enforces **per-deployment** approval (`ApprovalStatus.APPROVED`) once before execution, **not per-resource approval**. Once started, `deploy_vpc_item()` and `deploy_ec2()` execute all Boto3 creation API calls sequentially without pausing for operator approval before each individual resource creation. |
| **4. Cleanup** | **PASS** | `DeploymentService.cleanup_deployment(deployment_id, approved=True)` ([services/deployment_service.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/deployment_service.py#L513-L586)) requires `approved=True`, checks `record.aws_account_id == identity.account_id`, targets **only** `record.aws_resource_ids`, deletes in reverse dependency order (`CLEANUP_ORDER`), and reports `CLEANED_UP` / `PARTIAL_CLEANUP` / `CLEANUP_FAILED` with per-resource `DELETED` / `FAILED` statuses. |
| **5. Configuration** | **PASS** | [.env](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/.env#L10-L11) has `ENABLE_MOCK_MODE=True` and `ENABLE_REAL_BOTO3_DEPLOY=False` (unchanged). |

---

## B. Exact Remaining Blockers

1. **Per-Resource Approval Gate Not Implemented (Check 3 FAIL)**:
   - The current codebase pauses for approval **once per deployment** (Stage 1 VPC deployment and Stage 2 EC2 deployment), not before **each individual AWS resource creation** inside `deploy_vpc_item()` and `deploy_ec2()`.
   - If per-resource pausing is mandatory before live execution, a per-resource approval/step-gate mechanism (e.g., an interactive/callback gate before each Boto3 create call) must be added first.
2. **Safety Flags Locked (Intentional)**:
   - `ENABLE_MOCK_MODE=True` and `ENABLE_REAL_BOTO3_DEPLOY=False` remain set; `AppConfig.is_real_deployment_allowed()` returns `False`.
3. **Explicit `vpc_id` and `subnet_id` on Stage 2 EC2 Spec**:
   - `validate_stage1_deployment_spec()` does not currently reject empty `vpc_id`/`subnet_id`; the Stage 2 EC2 spec must explicitly pass the `vpc_id` and `cc-stage1-public-b` `subnet_id` created in Stage 1.

---

## C. Exact Order of Live Resource Creation

### Stage 1 — Dedicated VPC & Networking (`deploy_vpc_item` via `deploy_stack`)
1. `ec2:CreateVpc` (`cc-stage1-vpc`, `10.90.0.0/16`) + `ec2:ModifyVpcAttribute` (DNS support & hostnames)
2. `ec2:CreateInternetGateway` (`cc-stage1-vpc-igw`) + `ec2:AttachInternetGateway` (to `cc-stage1-vpc`)
3. `ec2:CreateSubnet` (`cc-stage1-private-a`, `10.90.1.0/24`, `ap-south-1a`)
4. `ec2:CreateSubnet` (`cc-stage1-public-b`, `10.90.2.0/24`, `ap-south-1b`) + `ec2:ModifySubnetAttribute` (`MapPublicIpOnLaunch=True`)
5. `ec2:CreateRouteTable` (`cc-stage1-vpc-public-rt`) + `ec2:CreateRoute` (`0.0.0.0/0 -> IGW`) + `ec2:AssociateRouteTable` (to `cc-stage1-public-b`)

### Stage 2 — Dedicated EC2 & IAM (`execute_stage1_deployment` -> `Boto3Deployer.deploy_ec2`)
1. `iam:CreateRole` (`cc-stage1-app-role-<short_id>`, trust `ec2.amazonaws.com`)
2. `iam:AttachRolePolicy` (`arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore`)
3. `iam:CreateInstanceProfile` (`cc-stage1-app-profile-<short_id>`) + `iam:AddRoleToInstanceProfile`
4. `ec2:CreateSecurityGroup` (`cc-stage1-app-sg-<short_id>` in `cc-stage1-vpc`) + `ec2:CreateTags` + `ec2:RevokeSecurityGroupEgress` + `ec2:AuthorizeSecurityGroupEgress` (TCP 443, TCP 80; 0 inbound rules)
5. `ec2:RunInstances` (`cc-stage1-app`, `t3.micro`, AL2023 `ami-05521b1f668b4bfd5`, 8 GiB encrypted `gp3`, IMDSv2 required, `cc-stage1-public-b`, `iam:PassRole` on `cc-stage1-app-role-<short_id>`)

---

## D. Per-Resource Approval Pause Confirmation

**Cannot confirm.** As verified in [services/deployment_service.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/deployment_service.py), [services/boto3_deployer.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/boto3_deployer.py), and [services/boto3_service_handlers.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/boto3_service_handlers.py), the application currently requires explicit operator approval **per deployment** (Stage 1 VPC deployment and Stage 2 EC2 deployment), **not** before each individual resource creation call inside those deployments.

---

## Safety Confirmation

- `ENABLE_MOCK_MODE=True` and `ENABLE_REAL_BOTO3_DEPLOY=False` remain unchanged.
- No AWS resources were created, modified, or deleted; no deployment or cleanup was executed; no IAM policies or credentials were modified; `Cloud-Chat-V2` was not touched.
