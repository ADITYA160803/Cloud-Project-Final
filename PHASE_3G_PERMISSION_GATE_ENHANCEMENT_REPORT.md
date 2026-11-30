# Cloud-Chat V2 — Phase 3G Resource-Aware AWS Permission Gate Enhancement Report

**Working Directory**: `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Date**: 2026-11-28  
**Reference**: [PHASE_3F_FINAL_IAM_VALIDATION_REPORT.md](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/PHASE_3F_FINAL_IAM_VALIDATION_REPORT.md)  
**Safety Flags**: `ENABLE_MOCK_MODE=True` · `ENABLE_REAL_BOTO3_DEPLOY=False` *(unchanged)*

---

## 1. Implementation Details

Updated [services/aws_permission_service.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/aws_permission_service.py) so `AWSPermissionService.check_stage1_readiness()` evaluates resource-scoped and condition-scoped IAM policies accurately instead of calling `iam:SimulatePrincipalPolicy` with default `ResourceArns=["*"]` and empty `ContextEntries`.

### Key Changes in `services/aws_permission_service.py`
1. **Action-Specific `SimulationGroup` Batches (`build_stage1_simulation_groups`)**:
   - **Read-Only Describe**: `ec2:DescribeAvailabilityZones`, `DescribeInstanceTypes`, `DescribeInternetGateways`, `DescribeInstances`, `DescribeImages`, `DescribeVolumes`, `DescribeSecurityGroups`, `DescribeVpcs`, `DescribeSubnets`, `DescribeRouteTables` on `ResourceArns=["*"]`.
   - **VPC & IGW Top-Level Create**: `ec2:CreateVpc`, `ec2:CreateInternetGateway` on `ResourceArns=["*"]` with `aws:RequestedRegion`.
   - **Scoped VPC / Subnet / IGW / RouteTable / SecurityGroup Mutations**: Action-specific representative EC2/VPC ARNs (`vpc/*`, `subnet/*`, `internet-gateway/*`, `route-table/*`, `security-group/*`) with `aws:RequestedRegion`.
   - **`ec2:RunInstances` (split into 2 groups matching Policy 1)**:
     - `ec2_run_instances_instance_type`: `arn:aws:ec2:{region}:{account_id}:instance/*` with `aws:RequestedRegion` and `ec2:InstanceType` (default `t3.micro`).
     - `ec2_run_instances_dependencies`: `volume/*`, `network-interface/*`, `subnet/*`, `security-group/*`, `arn:aws:ec2:{region}::image/ami-*` with `aws:RequestedRegion`.
   - **`ec2:CreateTags` (split into 2 groups matching Policy 1)**:
     - `ec2_create_tags_on_creation`: creation resources with `aws:RequestedRegion` and `ec2:CreateAction=RunInstances`.
     - `ec2_create_tags_sg`: `security-group/*` with `aws:RequestedRegion`.
   - **IAM Deployment Actions**:
     - `iam:CreateRole`, `iam:TagRole` on `arn:aws:iam::{account_id}:role/cc-stage1-app-role-00000000`.
     - `iam:AttachRolePolicy` on `role/cc-stage1-app-role-00000000` with `iam:PolicyARN=arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore`.
     - `iam:CreateInstanceProfile` on `arn:aws:iam::{account_id}:instance-profile/cc-stage1-app-profile-00000000`.
     - `iam:AddRoleToInstanceProfile` on `[instance-profile/..., role/...]`.
     - `iam:PassRole` on `role/cc-stage1-app-role-00000000` with `iam:PassedToService=ec2.amazonaws.com`.
   - **Cleanup Actions**: Scoped EC2/network cleanup ARNs with `aws:RequestedRegion` and scoped `cc-stage1-app-role-00000000` / `cc-stage1-app-profile-00000000` IAM cleanup ARNs.
2. **Strict Simulator Response & Completeness Validation (`_simulate_group`, `_aggregate_status`)**:
   - Handles `IsTruncated` / `Marker` pagination.
   - Marks actions `UNVERIFIED` when `requires_context=True` and `context_entries` are missing, when `EvaluationResults` is missing or invalid, when any expected `EvalActionName` or `EvalResourceName` is omitted, or when `EvalDecision` is missing/unknown.
   - Distinguishes `VERIFIED_ALLOWED`, `VERIFIED_DENIED` (`implicitDeny` and `explicitDeny`), and `UNVERIFIED`.
   - Aggregates multi-group actions (`ec2:RunInstances`, `ec2:CreateTags`) with priority `VERIFIED_DENIED > UNVERIFIED > VERIFIED_ALLOWED`.
3. **Read-Only Fallback Probes (`_probe_ec2_readonly`)**:
   - Added `ec2:DescribeAvailabilityZones`, `ec2:DescribeInstanceTypes`, and `ec2:DescribeInternetGateways` read-only probes when `SimulatePrincipalPolicy` is unavailable; all unprobed mutating, IAM, and cleanup actions remain `UNVERIFIED` and block deployment.
4. **Expanded Metadata & Limitations**:
   - `PermissionCheckItem` records `resource_arns` and `context_keys` evaluated.
   - `PermissionReadinessReport.limitations` explicitly notes that representative ARN/context simulation does not prove unrestricted access to every possible AWS resource ARN, SCPs, or live quotas.

---

## 2. Test Results

### Targeted Permission Gate Suite ([tests/test_aws_permission_service.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/tests/test_aws_permission_service.py))
Executed `python -m pytest tests/test_aws_permission_service.py -v`: **`14 passed in 1.19s`**
- `test_all_permissions_allowed`
- `test_explicit_deny_blocks`
- `test_implicit_deny_blocks`
- `test_missing_evaluation_results_marks_unverified_and_blocks`
- `test_incomplete_resource_evaluation_marks_unverified_and_blocks`
- `test_incorrect_resource_arn_blocks`
- `test_missing_condition_context_marks_unverified`
- `test_pass_role_restricted_to_ec2_blocks_other_service`
- `test_run_instances_restricted_to_t3_micro_blocks_other_instance_type`
- `test_missing_cleanup_permission_blocks`
- `test_permission_check_unavailable_marks_unverified_and_blocks`
- `test_incorrect_aws_account_blocks`
- `test_incorrect_region_blocks`
- `test_attempted_deployment_while_blocked_raises_and_skips_boto3`

### Full Regression Suite
Executed `python -m pytest`: **`291 passed in 16.14s`** (0 failures, 0 skipped).

---

## 3. Remaining Limitations

1. **Representative ARN Scope**: Passing simulation on representative patterns (such as `cc-stage1-app-role-00000000` or `instance/*`) validates the Stage 1 naming/region/condition pattern but does not prove every arbitrary AWS resource ARN is allowed.
2. **Identity-Policy Scope Only**: `iam:SimulatePrincipalPolicy` evaluates attached identity-based policies; it does not evaluate AWS Organizations SCPs, KMS key policies, or live AWS service quotas/capacity.
3. **Live AWS Attachment Still Pending Admin**: `CloudChatTerraformDeployRole` still requires an administrator to attach Policy 1 and Policy 2 from Phase 3F before a live Stage 1 readiness check can return `ready=True`.

---

## 4. Safety Confirmation

- **No IAM policies were attached or modified.**
- **No AWS credentials or `.env` files were modified.**
- **No real AWS resources were created, modified, or deleted.**
- **`ENABLE_MOCK_MODE=True` and `ENABLE_REAL_BOTO3_DEPLOY=False` remain unchanged.**
- **Only `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy` was modified; `Cloud-Chat-V2` was not touched.**
