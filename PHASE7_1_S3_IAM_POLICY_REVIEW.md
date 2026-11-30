# Phase 7.1 — Least-Privilege S3 IAM Policy Review

**Target Role:** `CloudChatTerraformDeployRole` (`arn:aws:iam::082229155432:role/CloudChatTerraformDeployRole`)  
**AWS Account:** `082229155432`  
**Target Region:** `ap-south-1`  
**Policy Draft File:** [PHASE7_1_S3_IAM_POLICY.json](file:///c:/Users/adity/Downloads/Cloud-Chat-V2-Copy/PHASE7_1_S3_IAM_POLICY.json)  
**Scope:** Draft only — no IAM policies were attached or modified in AWS, and no application code was altered.

---

## 1. Boto3-to-IAM Action Mapping

Every S3 Boto3 call implemented in Cloud-Chat V2 was inspected across deployment, verification, and cleanup:

### A. S3 Deployment (`deploy_s3_item` in `services/boto3_service_handlers.py:493-575`)

| Boto3 Operation | Exact Parameters / Notes | IAM Action | Resource ARN | Condition Keys |
| :--- | :--- | :--- | :--- | :--- |
| `s3_client.create_bucket` | Passes `Bucket` and `CreateBucketConfiguration={"LocationConstraint": region}` (`region="ap-south-1"`). Handles `BucketAlreadyOwnedByYou` and `BucketAlreadyExists` via `ClientError`. | `s3:CreateBucket` | `arn:aws:s3:::*` | `aws:RequestedRegion = "ap-south-1"`, `s3:LocationConstraint = "ap-south-1"` |
| `s3_client.put_public_access_block` | Enables all 4 Block Public Access flags when `cfg.block_public_access` is true. | `s3:PutBucketPublicAccessBlock` | `arn:aws:s3:::*` | `aws:RequestedRegion = "ap-south-1"`, `aws:ResourceAccount = "082229155432"` |
| `s3_client.put_bucket_encryption` | Applies `SSEAlgorithm: "AES256"` (SSE-S3) when `cfg.encrypted` is true. | `s3:PutEncryptionConfiguration` | `arn:aws:s3:::*` | `aws:RequestedRegion = "ap-south-1"`, `aws:ResourceAccount = "082229155432"` |
| `s3_client.put_bucket_versioning` | Sets `Status: "Enabled"` when `cfg.versioning` is true. | `s3:PutBucketVersioning` | `arn:aws:s3:::*` | `aws:RequestedRegion = "ap-south-1"`, `aws:ResourceAccount = "082229155432"` |
| `s3_client.put_bucket_tagging` | Applies user-requested `TagSet` when `cfg.tags` is non-empty. | `s3:PutBucketTagging` | `arn:aws:s3:::*` | `aws:RequestedRegion = "ap-south-1"`, `aws:ResourceAccount = "082229155432"` |
| `s3_client.put_bucket_lifecycle_configuration` | Applies lifecycle `Rules` when `cfg.lifecycle_rules` is non-empty. | `s3:PutLifecycleConfiguration` | `arn:aws:s3:::*` | `aws:RequestedRegion = "ap-south-1"`, `aws:ResourceAccount = "082229155432"` |

### B. S3 Verification (`AWSVerificationService.verify_deployment` in `services/aws_verification_service.py:523-660`)

| Boto3 Operation | Purpose | IAM Action | Resource ARN | Condition Keys |
| :--- | :--- | :--- | :--- | :--- |
| `s3.head_bucket` | Verifies bucket existence (`HeadBucket` requires `s3:ListBucket` in AWS IAM). | `s3:ListBucket` | `arn:aws:s3:::*` | `aws:RequestedRegion = "ap-south-1"`, `aws:ResourceAccount = "082229155432"` |
| `s3.get_bucket_location` | Verifies bucket region matches `ap-south-1`. | `s3:GetBucketLocation` | `arn:aws:s3:::*` | `aws:RequestedRegion = "ap-south-1"`, `aws:ResourceAccount = "082229155432"` |
| `s3.get_bucket_encryption` | Verifies default SSE-S3 / KMS encryption. | `s3:GetEncryptionConfiguration` | `arn:aws:s3:::*` | `aws:RequestedRegion = "ap-south-1"`, `aws:ResourceAccount = "082229155432"` |
| `s3.get_public_access_block` | Verifies all 4 Block Public Access flags are enabled. | `s3:GetBucketPublicAccessBlock` | `arn:aws:s3:::*` | `aws:RequestedRegion = "ap-south-1"`, `aws:ResourceAccount = "082229155432"` |
| `s3.get_bucket_versioning` | Verifies versioning status when requested. | `s3:GetBucketVersioning` | `arn:aws:s3:::*` | `aws:RequestedRegion = "ap-south-1"`, `aws:ResourceAccount = "082229155432"` |
| `s3.get_bucket_tagging` | Verifies bucket tags match spec when requested. | `s3:GetBucketTagging` | `arn:aws:s3:::*` | `aws:RequestedRegion = "ap-south-1"`, `aws:ResourceAccount = "082229155432"` |
| `s3.get_bucket_lifecycle_configuration` | Verifies lifecycle rule count when requested. | `s3:GetLifecycleConfiguration` | `arn:aws:s3:::*` | `aws:RequestedRegion = "ap-south-1"`, `aws:ResourceAccount = "082229155432"` |

### C. S3 Cleanup (`cleanup_resources` in `services/boto3_service_handlers.py:1257-1315`)

| Boto3 Operation | Purpose | IAM Action | Resource ARN | Condition Keys |
| :--- | :--- | :--- | :--- | :--- |
| `s3.list_object_versions` | Checks for object versions/delete markers (`MaxKeys=1`) before blocking non-empty cleanup; paginates versions when `allow_bucket_force_empty=True`. | `s3:ListBucketVersions` | `arn:aws:s3:::*` | `aws:RequestedRegion = "ap-south-1"`, `aws:ResourceAccount = "082229155432"` |
| `s3.list_objects_v2` | Checks for unversioned objects (`MaxKeys=1`) before blocking; paginates objects when `allow_bucket_force_empty=True`. | `s3:ListBucket` *(shared with Verification)* | `arn:aws:s3:::*` | `aws:RequestedRegion = "ap-south-1"`, `aws:ResourceAccount = "082229155432"` |
| `s3.delete_objects` | Deletes objects and versioned objects/delete markers only when `allow_bucket_force_empty=True`. | `s3:DeleteObject`, `s3:DeleteObjectVersion` | `arn:aws:s3:::*/*` | `aws:RequestedRegion = "ap-south-1"`, `aws:ResourceAccount = "082229155432"` |
| `s3.delete_bucket` | Deletes the empty S3 bucket. | `s3:DeleteBucket` | `arn:aws:s3:::*` | `aws:RequestedRegion = "ap-south-1"`, `aws:ResourceAccount = "082229155432"` |

---

## 2. Resource Scope & Wildcard Analysis

- **No `Resource: "*"` is required for S3:** All S3 actions are scoped to bucket ARNs (`arn:aws:s3:::*`) or object ARNs (`arn:aws:s3:::*/*`), rather than `"*"` across all AWS services.
- **Why `arn:aws:s3:::*` instead of a single hardcoded bucket name:** Cloud-Chat V2 lets users specify natural-language bucket names at runtime (e.g., `my-app-logs-...`). Because bucket names are dynamic until plan generation, `arn:aws:s3:::*` is used and paired with `aws:ResourceAccount = "082229155432"` and `aws:RequestedRegion = "ap-south-1"` to prevent cross-account or cross-region access.
- **Optional stricter naming prefix:** If you enforce a fixed bucket prefix (such as `cloudchat-*`) in user prompts/plans, you can replace `arn:aws:s3:::*` with `arn:aws:s3:::cloudchat-*` and `arn:aws:s3:::*/*` with `arn:aws:s3:::cloudchat-*/*`.
- **No `s3:ListAllMyBuckets`:** Cloud-Chat V2 does not call `list_buckets()` during S3 deployment, verification, or cleanup (`deploy_s3_item` relies on `create_bucket` error codes `BucketAlreadyOwnedByYou` and `BucketAlreadyExists`), so `s3:ListAllMyBuckets` is intentionally omitted.
- **No `s3:GetObject` / `s3:PutObject`:** Cloud-Chat V2 provisions and verifies bucket infrastructure only; it never reads or uploads object data.
- **Optionality of `S3CleanupForceEmptyObjectsOptional`:** By default, `cleanup_resources` runs with `allow_bucket_force_empty=False` and refuses to delete non-empty buckets. If you want IAM itself to enforce empty-bucket-only deletion, omit the `S3CleanupForceEmptyObjectsOptional` statement (`s3:DeleteObject`, `s3:DeleteObjectVersion` on `arn:aws:s3:::*/*`).

---

## 3. Condition Key Safety Notes

1. **`aws:RequestedRegion = "ap-south-1"`:** Safe for all statements because Cloud-Chat V2 targets `ap-south-1` (`s3_client` is created for `ap-south-1`).
2. **`s3:LocationConstraint = "ap-south-1"` on `s3:CreateBucket`:** Safe because `deploy_s3_item` explicitly sets `CreateBucketConfiguration={"LocationConstraint": region}` whenever `region != "us-east-1"`.
3. **`aws:ResourceAccount = "082229155432"`:** Applied to all post-creation bucket and object statements so the role can only inspect, tag, configure, or delete buckets owned by account `082229155432`. (Omitted from `S3DeploymentBucketCreate` because the bucket does not exist before `s3:CreateBucket` evaluates.)
4. **Why `s3:x-amz-server-side-encryption` is NOT required on `s3:CreateBucket`:** `deploy_s3_item` calls `s3_client.create_bucket()` first and applies SSE-S3 in a subsequent `put_bucket_encryption()` call. Requiring encryption headers on `CreateBucket` would break `deploy_s3_item`.

---

## 4. Pre-Deployment Permission Gate Finding (Important)

- `DeploymentService.deploy()` (`services/deployment_service.py:387-398`) currently runs `self.permission_service.check_stage1_readiness(...)` unconditionally before **every** live deployment.
- `AWSPermissionService` (`services/aws_permission_service.py:57-100`, `693-780`) checks `STAGE1_REQUIRED_ACTIONS` (which covers VPC, Subnet, IGW, RouteTable, SecurityGroup, IAM Role/Profile/PassRole, and EC2 Run/Describe/Cleanup) via `iam:SimulatePrincipalPolicy`, and **does not yet check S3 actions** or skip EC2/VPC checks for S3-only plans.
- **Operational impact:** Attaching only `PHASE7_1_S3_IAM_POLICY.json` to `CloudChatTerraformDeployRole` grants all Boto3 permissions needed for S3 deployment, verification, and cleanup, **but** `DeploymentService.deploy()` will still fail at the Stage 1 pre-deployment permission gate unless either:
  1. `AWSPermissionService` is updated in a future task to scope pre-deployment permission checks to the resources actually present in the deployment plan (e.g., S3-only checks for S3-only plans), **or**
  2. `CloudChatTerraformDeployRole` also has the Stage 1 EC2/VPC/IAM permissions verified in Phase 7.
- Note: `iam:SimulatePrincipalPolicy` is already allowed on `CloudChatTerraformDeployRole` (verified in Phase 7) and is a global IAM call (`us-east-1`), so it should never be restricted with `aws:RequestedRegion = "ap-south-1"`.
