# Cloud-Chat V2 — Phase 4E `AddRoleToInstanceProfile` Resource Simulation Fix Report

**Working Directory**: `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Date**: 2026-11-28  
**Reference**: [PHASE_4D_LIVE_PERMISSION_REVERIFICATION_REPORT.md](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/PHASE_4D_LIVE_PERMISSION_REVERIFICATION_REPORT.md)  
**Safety Flags**: `ENABLE_MOCK_MODE=True` · `ENABLE_REAL_BOTO3_DEPLOY=False` *(unchanged)*

---

## 1. Root Cause

In Phase 4D, `45/46` Stage 1 permissions evaluated as `VERIFIED_ALLOWED`, while `iam:AddRoleToInstanceProfile` returned `VERIFIED_DENIED` (`implicitDeny on arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000`).

Per the AWS IAM Service Authorization Reference, `iam:AddRoleToInstanceProfile` authorizes **only** against the `instance-profile` resource type (`arn:aws:iam::<account>:instance-profile/<profile-name>`), not the `role` resource type. Including `role_arn` in the `iam_add_role_to_profile` `SimulationGroup` caused AWS `SimulatePrincipalPolicy` to return `implicitDeny` for that unsupported resource ARN. Meanwhile, role-usage authorization is already enforced independently by `iam:PassRole` against `role_arn` with `iam:PassedToService=ec2.amazonaws.com`.

---

## 2. Exact Code Changes

1. **[services/aws_permission_service.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/aws_permission_service.py)**:
   - Updated `iam_add_role_to_profile` in `build_stage1_simulation_groups()` from `resource_arns=(profile_arn, role_arn)` to `resource_arns=(profile_arn,)` (i.e. `arn:aws:iam::082229155432:instance-profile/cc-stage1-app-profile-00000000`).
   - Preserved `iam:AddRoleToInstanceProfile` in `STAGE1_REQUIRED_ACTIONS`.
   - Preserved `iam_pass_role_ec2` (`iam:PassRole` on `role_arn` with `iam:PassedToService=ec2.amazonaws.com`) and all fail-closed checks; made zero changes to Policy 1 or Policy 2.
2. **[tests/test_aws_permission_service.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/tests/test_aws_permission_service.py)**:
   - Added `test_add_role_to_instance_profile_evaluated_against_profile_arn_only`
   - Added `test_add_role_to_instance_profile_implicit_deny_returns_verified_denied`
   - Added `test_add_role_to_instance_profile_missing_evaluation_remains_unverified`

---

## 3. Test & Verification Results

1. **Targeted Permission Gate & Stage 1 Tests** (`tests/test_aws_permission_service.py` + `tests/test_stage1_guardrails.py`): **`33 passed in 2.35s`**
2. **Full Pytest Regression Suite** (`python -m pytest`): **`310 passed in 19.61s`** (0 failures, 0 skipped)
3. **Streamlit AppTest Startup** (`AppTest.from_file('app.py', default_timeout=30).run()`): **`APPTEST_EXC ElementList()`** (zero exceptions)

---

## 4. Safety Confirmation

- `ENABLE_MOCK_MODE=True` and `ENABLE_REAL_BOTO3_DEPLOY=False` remain unchanged.
- No IAM policies, `.env` files, or AWS credentials were attached or modified.
- No AWS resources were created, modified, or deleted, and no deployment or cleanup was executed.
- Only `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy` was modified; `Cloud-Chat-V2` was not touched.
