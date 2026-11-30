# Phase 7.1.1 — Plan-Scoped AWS Permission Gate Correction Report

**Project Directory:** `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Scope:** Application code and mocked unit/integration tests only. No live AWS calls, no IAM policy attachment or modification, no `.env` or AWS credential changes.

---

## 1. Summary of Changes

Corrected the pre-deployment and cleanup AWS permission gates so that:
- `stage1_only=True` deployments continue to enforce the full Stage 1 EC2/VPC/IAM/Cleanup gate (`check_stage1_readiness()`).
- Plan-based deployments (`stage1_only=False`) enforce `check_plan_readiness(spec, ...)`, checking **only** the deployment and verification IAM permissions required by the services present in the approved plan (`NormalizedInfrastructureSpec`).
- Resource cleanup (`DeploymentService.cleanup_deployment()`) enforces `check_cleanup_readiness(resources_to_delete, ...)` separately when cleanup is requested and approved, scoped strictly to the tracked resource types being deleted.

---

## 2. Files Changed

| File | Change |
| :--- | :--- |
| [services/aws_permission_service.py](file:///c:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/aws_permission_service.py) | Refactored shared fail-closed evaluator `_evaluate_groups()`; added `build_plan_simulation_groups()`, `build_cleanup_simulation_groups()`, `check_plan_readiness()`, and `check_cleanup_readiness()`; preserved `check_stage1_readiness()` for Stage 1 locked deployments. |
| [services/deployment_service.py](file:///c:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/deployment_service.py) | Updated `_execute_real_deployment()` to call `check_plan_readiness()` when `stage1_only=False` (and `check_stage1_readiness()` when `stage1_only=True`); added mandatory `check_cleanup_readiness()` gate in `cleanup_deployment()` after `approved=True` and before any Boto3 delete call. |
| [tests/test_plan_scoped_permission_gate.py](file:///c:/Users/adity/Downloads/Cloud-Chat-V2-Copy/tests/test_plan_scoped_permission_gate.py) | Added 5 mocked tests covering S3-only readiness, S3 missing-permission blocking, EC2-only readiness, multi-service (S3 + RDS) combined readiness + service-specific missing-action error, and separate S3 cleanup permission gating. |
| [tests/test_s3_integration.py](file:///c:/Users/adity/Downloads/Cloud-Chat-V2-Copy/tests/test_s3_integration.py) | Injected mocked `permission_service` (`check_cleanup_readiness.return_value = MagicMock(ready=True)`) into existing mocked S3 cleanup test. |
| [tests/test_rds_integration.py](file:///c:/Users/adity/Downloads/Cloud-Chat-V2-Copy/tests/test_rds_integration.py) | Injected mocked `permission_service` into existing mocked RDS cleanup test. |
| [tests/test_lambda_integration.py](file:///c:/Users/adity/Downloads/Cloud-Chat-V2-Copy/tests/test_lambda_integration.py) | Injected mocked `permission_service` into existing mocked Lambda cleanup test. |
| [tests/test_ecr_ecs_integration.py](file:///c:/Users/adity/Downloads/Cloud-Chat-V2-Copy/tests/test_ecr_ecs_integration.py) | Injected mocked `permission_service` into existing mocked ECR/ECS cleanup test. |

---

## 3. Permission-Check Design

### A. Plan-Scoped Readiness (`check_plan_readiness`)
- Inspects `spec.service_specs` and `spec.resources` to determine the exact AWS services in the approved plan (`s3`, `ec2`, `vpc`, `security_group`, `iam`, `rds`, `lambda`, `ecr`, `ecs`, `alb`, `cloudwatch`).
- **S3-only plans** simulate only:
  - Deploy: `s3:CreateBucket` (`aws:RequestedRegion`, `s3:LocationConstraint` when `region != "us-east-1"`), `s3:PutBucketPublicAccessBlock`, `s3:PutEncryptionConfiguration`, plus `s3:PutBucketVersioning`, `s3:PutBucketTagging`, `s3:PutLifecycleConfiguration` when enabled in the bucket spec.
  - Verify: `s3:ListBucket` (`head_bucket`), `s3:GetBucketLocation`, `s3:GetBucketPublicAccessBlock`, `s3:GetEncryptionConfiguration`, plus `s3:GetBucketVersioning`, `s3:GetBucketTagging`, `s3:GetLifecycleConfiguration` when enabled.
  - Does **not** require `ec2:*`, `iam:PassRole`, `s3:DeleteBucket`, or `s3:ListAllMyBuckets`.
- **EC2-only plans** simulate EC2, VPC/networking, Security Group, and IAM instance-profile + `iam:PassRole` (`ec2.amazonaws.com`) actions, without requiring cleanup or unrelated service actions.
- **Multi-service plans** union the simulation groups and required actions across all services present in `spec`.
- **Fail-closed behavior:** Uses `iam:SimulatePrincipalPolicy` per `ResourceArn` and `ContextEntries`; `explicitDeny`, `implicitDeny`, missing evaluations, or simulator unavailability block deployment (`ready=False`, `ApprovalError`).
- **Service-specific errors:** `blocking_reasons` groups missing/denied actions by category/service (e.g., `Denied S3 permissions (1): s3:PutEncryptionConfiguration`, `Denied RDS permissions (1): rds:CreateDBInstance`).
- **Limitations:** `PermissionReadinessReport.limitations` explicitly states that passing `iam:SimulatePrincipalPolicy` evaluates identity-based policies for representative ARNs/context keys and does not verify AWS Organizations SCPs, KMS key policies, resource policies, or guarantee deployment success.

### B. Separate Cleanup Readiness (`check_cleanup_readiness`)
- Called by `DeploymentService.cleanup_deployment()` only when `approved=True` and running in real mode.
- Maps `resources_to_delete` (e.g., `s3_bucket`, `ec2_instance`, `rds_instance`, `lambda_function`, `ecr_repository`, `ecs_service`, `ecs_cluster`, `alb`, `iam_role`, etc.) to their exact cleanup IAM actions.
- For `s3_bucket`, checks `s3:ListBucketVersions`, `s3:ListBucket`, and `s3:DeleteBucket` (and includes `s3:DeleteObject`, `s3:DeleteObjectVersion` only if `allow_bucket_force_empty=True`).
- Preserves both single-approval-per-deployment and explicit cleanup approval (`approved=True`).

---

## 4. Tests Executed & Exact Results

1. `python -m pytest tests/test_plan_scoped_permission_gate.py -v`:
   - **5 passed** in 1.35s
   - `test_s3_only_plan_succeeds_with_only_s3_permissions` — PASSED
   - `test_s3_only_plan_missing_s3_permission_blocks_with_clear_error` — PASSED
   - `test_ec2_only_plan_checks_ec2_networking_and_iam_only` — PASSED
   - `test_multi_service_plan_checks_combined_services_and_reports_specific_missing_action` — PASSED
   - `test_cleanup_permission_gate_blocks_missing_delete_bucket_and_allows_when_granted` — PASSED
2. Full test suite (`python -m pytest -q`):
   - **384 passed** in 23.56s (0 failed, 0 skipped, 0 errors).

---

## 5. Remaining Blockers for Live S3 Deployment
- **AWS IAM Role Policy:** As verified in Phase 7 / Phase 7.1, `CloudChatTerraformDeployRole` in account `082229155432` does not yet have S3 permissions attached in AWS. Attaching the approved least-privilege S3 policy ([PHASE7_1_S3_IAM_POLICY.json](file:///c:/Users/adity/Downloads/Cloud-Chat-V2-Copy/PHASE7_1_S3_IAM_POLICY.json)) to `CloudChatTerraformDeployRole` in AWS is required before attempting a live S3 deployment.
