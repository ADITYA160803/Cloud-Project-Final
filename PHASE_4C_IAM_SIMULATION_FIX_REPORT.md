# Cloud-Chat V2 — Phase 4C Live IAM Simulation Resource Evaluation Fix Report

**Working Directory**: `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Date**: 2026-11-28  
**Reference**: [PHASE_4B_LIVE_PERMISSION_VERIFICATION_REPORT.md](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/PHASE_4B_LIVE_PERMISSION_VERIFICATION_REPORT.md)  
**Safety Flags**: `ENABLE_MOCK_MODE=True` · `ENABLE_REAL_BOTO3_DEPLOY=False` *(unchanged)*

---

## 1. Root Cause of the 9 `UNVERIFIED` Results

Inspecting the raw sanitized `iam:SimulatePrincipalPolicy` responses on `CloudChatTerraformDeployRole` (`082229155432`, `ap-south-1`) showed that the 9 actions (`ec2:CreateSubnet`, `ec2:AttachInternetGateway`, `ec2:CreateRouteTable`, `ec2:AssociateRouteTable`, `ec2:CreateSecurityGroup`, `ec2:CreateTags`, `iam:AddRoleToInstanceProfile`, `ec2:RunInstances`, `ec2:DetachInternetGateway`) were **not** missing IAM permissions.

Instead, AWS `iam:SimulatePrincipalPolicy` exhibits **batch-collapse behavior** when multiple `ResourceArns` are passed in a single API call:
- **Multi-ARN Batch (`ResourceArns=[arn1, arn2, ...]`)**: AWS returned a single `EvaluationResults` item per action with an unexpanded template placeholder in `EvalResourceName`:
  - EC2: `arn:aws:ec2:${Region}:${Account}:${ResourceType}/${ResourcePath}`
  - IAM: `arn:aws:iam::${Account}:${ResourceType}/${ResourceName}`
  - `EvalDecision` was `"allowed"`, `IsTruncated` was `False`.
- **Single-ARN Call (`ResourceArns=[arn]`)**: When queried one `ResourceArn` at a time (e.g., `ec2:CreateSubnet` with `vpc/*`, then `subnet/*`), AWS echoed the exact `EvalResourceName` (`arn:aws:ec2:ap-south-1:082229155432:vpc/*` and `arn:aws:ec2:ap-south-1:082229155432:subnet/*`) with `EvalDecision: "allowed"`.

Because `_simulate_group()` previously passed all `group.resource_arns` in one call and checked `expected_arns.issubset(seen_resource_names)`, the unexpanded template ARN caused all 9 multi-ARN actions to fail completeness checking and remain `UNVERIFIED`.

---

## 2. Exact Code Changes

Updated [services/aws_permission_service.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/aws_permission_service.py):
- Added `_simulate_single_resource(iam_client, principal_arn, group, arn)`:
  - Calls `iam_client.simulate_principal_policy` with `ResourceArns=[arn]` (one ARN per call), preserving `ActionNames` and `ContextEntries`.
  - Handles `IsTruncated` / `Marker` pagination across all pages.
  - Preserves strict fail-closed evaluation:
    - `explicitDeny` / `implicitDeny` -> `VERIFIED_DENIED`
    - Missing `EvaluationResults`, missing action evaluation, `IsTruncated` without `Marker`, unknown decision, or mismatched/template `EvalResourceName` -> `UNVERIFIED`
    - Complete `"allowed"` evaluation matching `arn` -> `VERIFIED_ALLOWED`
- Updated `_simulate_group(iam_client, principal_arn, group)`:
  - Iterates over every `arn` in `group.resource_arns`, invokes `_simulate_single_resource()`, and aggregates results via `_aggregate_status()` (`VERIFIED_DENIED > UNVERIFIED > VERIFIED_ALLOWED`).
  - No ARN matching, required resources, or condition checks were weakened or removed.

---

## 3. Tests and Results

Added 4 new mocked tests in [tests/test_aws_permission_service.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/tests/test_aws_permission_service.py):
- `test_all_nine_multi_arn_actions_verified_when_each_arn_simulated_separately`
- `test_template_or_mismatched_eval_resource_name_stays_unverified`
- `test_pagination_across_marker_collects_all_evaluations`
- `test_truncated_without_marker_marks_unverified`

### Verification Runs
1. **Targeted Permission Gate & Stage 1 Tests** (`tests/test_aws_permission_service.py` + `tests/test_stage1_guardrails.py`): **`30 passed in 1.99s`**
2. **Full Pytest Regression Suite** (`python -m pytest`): **`307 passed in 20.03s`** (0 failures, 0 skipped)
3. **Streamlit AppTest Startup** (`AppTest.from_file('app.py', default_timeout=30).run()`): **`APPTEST_EXC ElementList()`** (zero exceptions)

---

## 4. Remaining Limitations

- Phase 4C updated the simulation client logic and verified it with mocked tests; the full 46-action live Phase 4B gate has not yet been re-executed in this phase.
- IAM simulation still evaluates identity-based policies against representative ARNs/conditions and does not verify AWS Organizations SCPs, KMS key policies, or live EC2 quotas/capacity.

---

## 5. Safety Confirmation

- `ENABLE_MOCK_MODE=True` and `ENABLE_REAL_BOTO3_DEPLOY=False` remain unchanged.
- No live AWS resources were created, modified, or deleted.
- No AWS IAM policies, `.env` files, or AWS credentials were modified.
- Only `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy` was modified; `Cloud-Chat-V2` was not touched.
