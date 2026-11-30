# Cloud-Chat V2 — Final Execution-Path Confirmation (Read-Only)

**Working Directory**: `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Date**: 2026-11-28  
**Decision Under Check**: Use **ONE explicit approval per deployment**, not per resource (`require_per_resource_approval=False`).  
**Safety Flags**: `ENABLE_MOCK_MODE=True` · `ENABLE_REAL_BOTO3_DEPLOY=False` *(unchanged)*

---

## 1. Path Status Summary

- **VPC Path (via UI -> `DeploymentService` -> `deploy_stack()` -> `deploy_vpc_item()`)**: **FAIL**
- **EC2 Path (via UI or `execute_stage1_deployment()` -> `deploy_ec2()`)**: **FAIL**

**Why both currently FAIL the one-approval-per-deployment requirement**:
Per-resource approval was implemented in the previous phase and is **still enabled** at the UI call site and on `execute_stage1_deployment()`'s default parameter:
1. [ui/deployment_progress_view.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/ui/deployment_progress_view.py#L244-L249) calls:
   `service.execute_deployment(deployment_id=deployment_id or "dep-auto", spec=plan_result.normalized_spec, approved_plan_hash=plan_hash, require_per_resource_approval=True)`
2. `DeploymentService.execute_stage1_deployment()` ([services/deployment_service.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/deployment_service.py#L62-L75)) defaults `require_per_resource_approval: bool = True`.

As a result, `ResourceApprovalGate` **CAN and WILL interrupt execution** before each individual resource creation in real mode (`AWAITING_RESOURCE_APPROVAL`) unless `require_per_resource_approval=False` is passed (and `ui/deployment_progress_view.py` + `execute_stage1_deployment()` are updated to `False`).

---

## 2. Exact Functions & Arguments Traced

### Stage 1 VPC Path
1. **UI**: [ui/deployment_progress_view.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/ui/deployment_progress_view.py#L244-L249) -> `DeploymentService().execute_deployment(deployment_id=..., spec=plan_result.normalized_spec, approved_plan_hash=plan_hash, require_per_resource_approval=True)` *(blocks one-approval-per-deployment)*.
2. **Service**: `DeploymentService._execute_real_deployment(..., stage1_only=False, require_per_resource_approval=True)` -> creates `resource_gate = ResourceApprovalGate(self.repo, deployment_id)` -> calls `self.boto3_deployer.deploy_stack(spec=spec, deployment_id=deployment_id, on_resource_created=_persist_incremental_resources, resource_gate=resource_gate)`.
3. **Deployer / Handler**: `Boto3Deployer.deploy_stack()` -> `deploy_vpc_item(get_cli("ec2"), item, ref_map, record_fn, emit, region=region, resource_gate=resource_gate)` -> `resource_gate.check_or_pause(...)` pauses before each of the 7 VPC/networking operations.

### Stage 2 EC2 Path
1. **UI / Stage 1 Entry**:
   - UI calls `service.execute_deployment(..., require_per_resource_approval=True)`.
   - Direct Stage 1 entry `DeploymentService.execute_stage1_deployment(deployment_id, spec, approved_plan_hash, require_per_resource_approval=True)` calls `self.execute_deployment(..., stage1_only=True, require_per_resource_approval=True)`.
2. **Service**: `DeploymentService._execute_real_deployment(..., stage1_only=True, require_per_resource_approval=True)` -> creates `resource_gate = ResourceApprovalGate(self.repo, deployment_id)` -> calls `self.boto3_deployer.deploy_ec2(spec=spec, deployment_id=deployment_id, on_resource_created=_persist_incremental_resources, resource_gate=resource_gate)`.
3. **Deployer**: `Boto3Deployer.deploy_ec2()` -> `_gate_stage2(...)` -> `resource_gate.check_or_pause(...)` pauses before `CreateRole`, `CreateInstanceProfile`, `CreateSecurityGroup`, and `RunInstances`.

*(Note: If a caller invokes `DeploymentService.execute_deployment(deployment_id, spec, approved_plan_hash)` directly with `stage1_only=False` and omits `require_per_resource_approval`, its default is `False`, so `resource_gate` is `None` and no per-resource pause occurs.)*

---

## 3. Preserved Safeguards & Test Status

- **Preserved on Both Paths**: `ApprovalStatus.APPROVED` check, `spec_hash` recalculation, AWS account & region verification, incremental SQLite `aws_resource_ids` tracking, separate `cleanup_deployment(deployment_id, approved=True)` approval, and full plan display in `ui/plan_review_view.py`.
- **Tests Run (Read-Only)**: `python -m pytest tests/test_stage1_guardrails.py tests/test_deployment_service.py -v` -> **`29 passed in 6.02s`** (full regression suite remains `314 passed` from Phase 5 with zero source changes since).

---

## 4. Final Recommendation

**BLOCKED FOR ONE-APPROVAL-PER-DEPLOYMENT LIVE EXECUTION** until the two `require_per_resource_approval=True` defaults are switched to `False`:
1. In [ui/deployment_progress_view.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/ui/deployment_progress_view.py#L248), change `require_per_resource_approval=True` to `require_per_resource_approval=False`.
2. In [services/deployment_service.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/deployment_service.py#L66), change `execute_stage1_deployment(..., require_per_resource_approval: bool = True)` default to `False`.

**Safety Confirmation**: No source files, `.env`, IAM policies, or AWS resources were modified.
