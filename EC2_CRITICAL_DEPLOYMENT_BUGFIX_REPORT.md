# Cloud-Chat V2 — Critical EC2 Deployment Bugfix Report

**Date:** 2026-11-29  
**Working directory:** `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Scope:** Bugfixes, regression tests, and read-only partial-state inspection only (no live AWS deployment, modification, or cleanup performed).

---

## 1. Partial Deployment State Inspection (Read-Only)

Inspected SQLite record `a943727e-761b-47a7-a90d-396992bd71c9` in `database/cloud_chat.db`:
- **Service / Mode / Status:** `ec2` / `real` / `failed` (`NOT_CHECKED`)
- **`aws_resource_ids`:** `[]`
- **Execution logs:**
  ```text
  [11:41:26] [SECURITY_GROUP] Creating security group 'sg-testing'...
  [11:41:26] [ERROR] Stack deployment failed: An error occurred (VPCIdNotSpecified) when calling the CreateSecurityGroup operation: No default VPC for this user
  ```
- **Conclusion:** Deployment failed on the **very first AWS API call** (`CreateSecurityGroup`). **Zero AWS resources were created** during the failed attempt, and no partial cleanup is required. Existing VPC `vpc-0d7185276e8dfb35c` and existing EC2 instance `i-0c09ac6075dbe193d` remain untouched.

---

## 2. Root Causes & Fixes Implemented

### Bug 1: Security Group VPC Binding (`VPCIdNotSpecified`)
**Root Cause:**
1. In `ui/intent_view.py`, selecting `selected_vpc_id` updated `res.network.vpc_id` on the EC2 resource, but did **not** propagate `selected_vpc_id` into `interpreted.service_specs` (where `sg1` had `vpc_id: null, vpc_ref: null`).
2. `InfrastructurePlanner._plan_multi_service()` did not propagate `ec2_res.network.vpc_id` to `security_group` items, did not validate that `security_group` items have `vpc_id` or `vpc_ref`, and did not run `dependency_resolver.resolve_dependencies()` for `ec2_res` (skipping VPC/subnet compatibility checks).
3. `deploy_security_group_item()` in `services/boto3_service_handlers.py` called `ec2_client.create_security_group` even when `vpc_id` was `None`, allowing fallback to AWS default VPC.
4. `Boto3Deployer.deploy_stack()` did not launch `spec.resources` when `service_specs` only contained `sg1` and `iam1` (no `ec2` item in `service_specs`), nor resolve logical SG IDs (`"sg1"`) via `ref_map`.

**Fix:**
- [`ui/intent_view.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/ui/intent_view.py): Propagates `selected_vpc_id` into all `security_group` items in `interpreted.service_specs` (unless `vpc_ref` is set).
- [`services/ai_parser.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/ai_parser.py): `_enforce_multi_service_rules()` propagates `ec2.network.vpc_id` to `security_group` items when present.
- [`services/infrastructure_planner.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/infrastructure_planner.py): `_plan_multi_service()` propagates `ec2_res.network.vpc_id` to `security_group` items, rejects any `security_group` missing both `vpc_id` and `vpc_ref`, and runs `dependency_resolver.resolve_dependencies()` to validate VPC/subnet compatibility.
- [`services/boto3_service_handlers.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/boto3_service_handlers.py): `deploy_security_group_item()` raises `ValueError` if neither `vpc_ref` nor `vpc_id` resolves (no default VPC fallback) and always passes `VpcId`.
- [`services/boto3_deployer.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/boto3_deployer.py): `deploy_ec2()` rejects SG creation without `vpc_id` whenever `subnet_id` or `use_existing_vpc` is set; `deploy_stack()` resolves logical SG IDs via `ref_map`, reuses stack IAM instance profile (`existing_instance_profile_name`), and launches `spec.resources` if no `AWSService.EC2` item was in `service_specs`.

---

### Bug 2: Public IP Configuration Mismatch
**Root Cause:**
1. `AIInfrastructureParser._enforce_network_and_tag_rules()` checked `if "public ip" in prompt_lower:` which matched `"Do not assign a public IP."` as a substring and forced `r.network.public_ip = True`!
2. `ui/intent_view.py` defaulted the checkbox to `True` when `res` was `None` and had no conflict detection when user intent forbade public IP.

**Fix:**
- [`services/ai_parser.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/ai_parser.py): Added `has_explicit_no_public_ip()` regex detector (`"do not assign a public IP"`, `"no public IP"`, `"without public IP"`, etc.) and `_POSITIVE_PUBLIC_IP_PATTERN`. Explicit negative public-IP intent always enforces `public_ip = False`, even in `PUBLIC` deployment mode. Updated `SYSTEM_PROMPT` rules.
- [`ui/intent_view.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/ui/intent_view.py): Checkbox defaults to `False` when `user_forbids_pub_ip` is True (and `False` fallback when `res` is `None`). If user intent forbids public IP and the checkbox is checked, an explicit conflict error is shown and blocks planning.
- [`services/infrastructure_planner.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/infrastructure_planner.py): Both `plan()` and `_plan_multi_service()` fail validation if `has_explicit_no_public_ip(user_request)` conflicts with `network.public_ip=True`.

---

### Bug 3: Incorrect AMI / Operating System (Ubuntu → Amazon Linux 2023)
**Root Cause:**
1. `EC2ResourceSpec` lacked an `os_preference` field, so AI parsing dropped the requested OS.
2. `InfrastructurePlanner._plan_multi_service()` called `self.ami_resolver.resolve(...)` **without** passing `os_preference`, defaulting to `"Amazon Linux 2023"`.
3. `AMIResolver.resolve()` hardcoded `Owners=["amazon"]` and `al2023-ami-2023.*` regardless of `os_preference`, and fell back to `OFFICIAL_AL2023_AMIS`.

**Fix:**
- [`core/models.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/core/models.py): Added `os_preference: str = "Amazon Linux 2023"` to `EC2ResourceSpec`.
- [`services/ai_parser.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/ai_parser.py): Added `os_preference` to `SYSTEM_PROMPT` and added `infer_os_preference()` in post-processing so `"Ubuntu Linux"` / `"Ubuntu 22.04"` / `"Ubuntu 24.04"` / `"Ubuntu 20.04"` / `"Debian 12"` are preserved.
- [`services/ami_resolver.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/ami_resolver.py): Added `_resolve_os_query()` supporting official Canonical Ubuntu AMIs (`Owners=["099720109477"]`) with architecture (`x86_64`/`arm64`) and `OwnerId` validation. Removed silent fallback to `OFFICIAL_AL2023_AMIS` when non-Amazon-Linux OS is requested; returns `lookup_failed` / `unresolved` with clarification message instead.
- [`services/infrastructure_planner.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/infrastructure_planner.py): Both `plan()` and `_plan_multi_service()` pass `os_preference=infer_os_preference(...)` to `ami_resolver.resolve()`, and `_plan_multi_service()` propagates `lookup_failed` / `unresolved` AMI status into `validation_errors` / `missing_info`.

---

### Bug 4: Missing EC2 Configuration Propagation (IMDSv2 & Detailed Monitoring)
**Root Cause:**
`EC2ResourceSpec` and `NormalizedEC2Spec` did not model `require_imdsv2` or `detailed_monitoring`, and `AWSVerificationService` did not check `MetadataOptions.HttpTokens` or `Monitoring.State` from `describe_instances()`.

**Fix:**
- [`core/models.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/core/models.py): Added `require_imdsv2: bool = True` and `detailed_monitoring: bool = True` to both `EC2ResourceSpec` and `NormalizedEC2Spec`.
- [`services/ai_parser.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/ai_parser.py): Updated `SYSTEM_PROMPT` and `_enforce_network_and_tag_rules()` to parse and preserve `require_imdsv2` and `detailed_monitoring`.
- [`services/infrastructure_planner.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/infrastructure_planner.py): Propagates `require_imdsv2` and `detailed_monitoring` onto `NormalizedEC2Spec` in both `plan()` and `_plan_multi_service()`.
- [`services/boto3_deployer.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/boto3_deployer.py): Passes `MetadataOptions.HttpTokens = "required" if require_imdsv2 else "optional"` and `Monitoring.Enabled = bool(detailed_monitoring)` to `ec2_client.run_instances()`.
- [`services/aws_verification_service.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/aws_verification_service.py): Verifies `MetadataOptions.HttpTokens == "required"` and `Monitoring.State in ("enabled", "pending")` when returned by `describe_instances()`.

---

## 3. Exact Files Changed

| File | Summary of Changes |
|------|--------------------|
| [`core/models.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/core/models.py) | Added `os_preference`, `require_imdsv2`, `detailed_monitoring` to `EC2ResourceSpec`; `require_imdsv2`, `detailed_monitoring` to `NormalizedEC2Spec` |
| [`services/ai_parser.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/ai_parser.py) | Added `has_explicit_no_public_ip()`, `infer_os_preference()`, `SYSTEM_PROMPT` updates, SG `vpc_id` propagation |
| [`ui/intent_view.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/ui/intent_view.py) | Public IP default & conflict detection; propagated `selected_vpc_id` into `service_specs` SGs |
| [`services/ami_resolver.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/ami_resolver.py) | Canonical Ubuntu AMI lookup (`099720109477`), owner/arch validation, no AL2023 fallback for non-AL2023 OS |
| [`services/infrastructure_planner.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/infrastructure_planner.py) | OS preference, public IP conflict check, SG `vpc_id` propagation/validation, VPC/subnet dependency check, IMDSv2/monitoring propagation |
| [`services/boto3_service_handlers.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/boto3_service_handlers.py) | Enforced explicit `vpc_id` / `vpc_ref` in `deploy_security_group_item()` (no default VPC fallback) |
| [`services/boto3_deployer.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/boto3_deployer.py) | Enforced `vpc_id` when `subnet_id`/`use_existing_vpc` set; wired `require_imdsv2`/`detailed_monitoring` to `RunInstances`; wired `deploy_stack` to launch `spec.resources` with `ref_map` SGs & IAM profile |
| [`services/aws_verification_service.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/aws_verification_service.py) | Added `IMDSv2 (HttpTokens)` and `Detailed Monitoring` checks against `describe_instances()` |
| [`tests/test_ec2_critical_bugfixes.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/tests/test_ec2_critical_bugfixes.py) | Added 8 regression tests covering all 4 bugs, no default VPC fallback, and 1-approval workflow |

---

## 4. Test Results

- **New regression suite** (`tests/test_ec2_critical_bugfixes.py`): **8 / 8 PASSED** (`2.53s`)
  - `test_existing_vpc_id_propagates_to_security_group_in_planner_and_boto3`
  - `test_no_default_vpc_fallback_in_planner_and_boto3`
  - `test_public_ip_false_preserved_from_user_intent_to_boto3`
  - `test_public_ip_conflict_detected_by_planner`
  - `test_ubuntu_ami_selection_validates_canonical_owner_and_arch`
  - `test_ubuntu_ami_failure_never_falls_back_to_amazon_linux`
  - `test_imdsv2_and_detailed_monitoring_propagate_and_verify`
  - `test_one_approval_per_deployment_default`
- **Full pytest suite** (`tests/`): **344 / 344 PASSED** (`20.78s`)

---

## 5. Remaining Blockers / Notes

- **Live AWS execution not run in this task** (per task rules: no live deployment, no AWS modifications, no `.env` changes). Live Canonical Ubuntu AMI resolution in `ap-south-1` and `RunInstances` with `MetadataOptions.HttpTokens="required"` + `Monitoring.Enabled=True` are verified with mocked Boto3 clients in tests and ready for the user's next live deployment test.
- **One approval per deployment** and **separate explicit cleanup approval** are preserved.
