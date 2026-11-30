# Phase 8 - Lambda IAM Permission Audit Report

**Project:** `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Deploy role:** `CloudChatTerraformDeployRole` (`arn:aws:iam::082229155432:role/CloudChatTerraformDeployRole`)  
**Target function:** `cloudchat-lambda-test-20261129`  
**Account:** `082229155432` | **Region:** `ap-south-1`  
**Runtime / architecture / size:** Python 3.12 / x86_64 / 128 MB / 10 seconds  
**Audit date:** 2026-11-29  
**Scope:** Static application trace and local validation only. No AWS resources or IAM were modified.

## 1. Actual AWS API Call Trace

### IAM execution-role creation

Source: `services/boto3_service_handlers.py`, `deploy_iam_role_item()`.

| Order | Call | Required action | Resource |
|---|---|---|---|
| 1 | `iam.create_role(RoleName, AssumeRolePolicyDocument, Description)` | `iam:CreateRole` | `arn:aws:iam::082229155432:role/cloudchat-*` |
| 2 | `iam.attach_role_policy(... AWSLambdaBasicExecutionRole ...)` | `iam:AttachRolePolicy` | Role ARN, with `iam:PolicyARN` restricted to the Basic Execution Role ARN |
| 3 | Optional `iam.put_role_policy(...)` if a plan supplies inline policies | `iam:PutRolePolicy` | Not included: the Lambda target spec requires no inline policy |

`create_role()` receives no `PermissionsBoundary` parameter. The application therefore cannot enforce a boundary through this call. Lambda execution-role creation omits optional inline tags, so it requires no `iam:TagRole`. Other service roles retain their existing tags.

The trust policy generated for the target is:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {"Service": "lambda.amazonaws.com"},
    "Action": "sts:AssumeRole"
  }]
}
```

No other service is trusted. A plan for another service should not reuse this Lambda-only policy.

### CREATE-ONLY Lambda deployment

Source: `services/boto3_service_handlers.py`, `deploy_lambda_item()`.

| Call | Required action | Resource |
|---|---|---|
| `lambda.create_function(FunctionName=cloudchat-lambda-test-20261129, Role=role_arn, Runtime=python3.12, MemorySize=128, Timeout=10, Architectures=[x86_64], Code=...)` | `lambda:CreateFunction` | `arn:aws:lambda:ap-south-1:082229155432:function:cloudchat-*` |
| `lambda.get_function(FunctionName=...)` during verification | `lambda:GetFunction` | Scoped function ARN |

If `CreateFunction` returns `ResourceConflictException`, deployment stops with a clear CREATE-ONLY conflict error. It does not update, read, or otherwise modify the existing function, and does not record it as created by this deployment.

The target request has no function tags. Tags, if supplied on a different Lambda plan, are passed inline to `lambda.create_function()`; AWS then requires `lambda:TagResource`, which is intentionally not granted by this target-only policy. S3, ECR, or image lookup is not required for the inline/ZIP deployment route unless the target plan changes source type.

### Verification and invocation

Source: `services/aws_verification_service.py`.

| Call | Required action | Scope |
|---|---|---|
| `iam.get_role(RoleName=...)` | `iam:GetRole` | `arn:aws:iam::082229155432:role/cloudchat-*` |
| `lambda.get_function(FunctionName=...)` | `lambda:GetFunction` | `arn:aws:lambda:ap-south-1:082229155432:function:cloudchat-*` |

No application call invokes the function. No `lambda.invoke()` exists in `services/`, `ui/`, or `core/`, so `lambda:InvokeFunction` is not required.

### CloudWatch

The deployer uses no CloudWatch API for the standalone Lambda target. Lambda execution logging is supplied to the execution role through `AWSLambdaBasicExecutionRole`. `logs:DescribeLogGroups` is only in a separate CloudWatch resource verification path and is not needed for this target. It was removed because it requires `Resource: "*"` and adds no required Lambda capability.

The AWS-managed execution policy grants the function's identity log creation and delivery permissions. It is not a permission set for `CloudChatTerraformDeployRole`.

## 2. Least-Privilege Policy

The companion policy is `PHASE8_LAMBDA_IAM_POLICY.json`.

| Permission | Status | Reason |
|---|---|---|
| `iam:CreateRole` | Required | Creates the Lambda execution role; resource is limited to `cloudchat-*` |
| `iam:AttachRolePolicy` | Required | Attaches execution logging policy; resource role scope and `iam:PolicyARN` condition limit the managed policy |
| `iam:PassRole` | Required | Allows the deploy role to pass the execution role to `lambda.amazonaws.com` only |
| `iam:GetRole` | Required | Verifies the execution role after creation |
| `lambda:CreateFunction` | Required | Creates the target function |
| `lambda:GetFunction` | Required | Post-deployment verification |

IAM resource scoping is global and Lambda resources are region/account/function scoped. Lambda permissions are further restricted to `ap-south-1` using `aws:RequestedRegion`.

## 3. Permissions Removed

- `iam:TagRole` - Lambda execution-role tags are optional and omitted; other service roles keep their existing tag behavior.
- `iam:PutRolePolicy` - no inline policy is required; `AWSLambdaBasicExecutionRole` is attached instead.
- Cleanup: `iam:ListAttachedRolePolicies`, `iam:ListRolePolicies`, `iam:DetachRolePolicy`, `iam:DeleteRolePolicy`, `iam:DeleteRole`, and `lambda:DeleteFunction`.
- `lambda:UpdateFunctionCode` and `lambda:UpdateFunctionConfiguration` - existing functions are never updated; a create conflict stops deployment.
- `lambda:ListFunctions` - never called; conflict handling uses `create_function` and `ResourceConflictException`.
- `lambda:InvokeFunction` - never called.
- `lambda:TagResource` - the target function has no tags; a tagged Lambda plan would require this additional permission.
- `lambda:ListTags` / `lambda:GetFunctionConfiguration` - separate calls are not used.
- `logs:DescribeLogGroups` - not part of the standalone Lambda deployment or verification.
- `iam:CreateInstanceProfile`, `iam:AddRoleToInstanceProfile` - EC2-only and explicitly disabled for Lambda roles.
- Broad EC2, ECS, ECR, RDS, and S3 permissions - not in the Lambda target plan.
- Any PowerUserAccess or AdministratorAccess execution policy - neither is used or proposed.
- The old permissions-boundary condition - it was not compatible with the current `create_role()` call because the application supplies no `PermissionsBoundary` parameter.

## 4. Administrator-Only Setup

AWS administrator setup must be performed outside this deployer policy:

1. Create or confirm `CloudChatTerraformDeployRole` in account `082229155432`.
2. Attach the finalized policy from `PHASE8_LAMBDA_IAM_POLICY.json` to `CloudChatTerraformDeployRole`.
3. Ensure the role's trust policy allows only the AWS principal or service that is authorized to assume it. This setup is separate from the Lambda execution-role trust policy.
4. If an organization policy requires an execution-role permissions boundary, create a dedicated minimal CloudWatch logging boundary and update `deploy_iam_role_item()` to pass `PermissionsBoundary=<boundary-arn>` on `CreateRole` before using a boundary condition. PowerUserAccess is not proposed.

A permissions boundary is not currently required by the application code for the target plan. `AWSLambdaBasicExecutionRole` remains the execution-role policy that supplies logging behavior.

`iam:SimulatePrincipalPolicy` is not granted to the deploy role as a deploy permission. If the existing application permission gate needs live IAM simulation, an administrator must separately grant that read capability on `CloudChatTerraformDeployRole` or disable/block on that gate when it is intentionally unavailable. The simulator permission is not required to call the Lambda APIs themselves.

## 5. Compatibility and Remaining Limitations

- `iam:AttachRolePolicy` supports resource-level role ARN scoping and `iam:PolicyARN` conditions for the approved managed policy.
- `iam:PassRole` supports role ARN scoping and `iam:PassedToService`.
- `iam:CreateRole` can be scoped to matching role ARNs; this policy uses `cloudchat-*`.
- IAM is global, so no regional condition was added to IAM statements.
- Lambda supports resource-level function ARN scoping and `aws:RequestedRegion` conditions.
- Live deployment, live IAM attachment, role creation, and function creation were not performed and cannot be inferred from static validation alone.
- AWS Organizations or SCP deny rules can still block an otherwise valid policy.
- If AWS rejects `aws:RequestedRegion` on a selected Lambda action in a future SDK/API combination, remove or adjust that condition after AWS simulation evidence; resource ARN scoping remains valid.
- A dedicated permissions boundary is optional and should be created only if required by organization policy.

## 6. Validation Status

- Policy JSON syntax and resource scopes: validated locally.
- Focused mocked Lambda and permission-gate tests: `30 passed`.
- Full test suite (`python -m pytest -q`): `380 passed`.
- AWS IAM/Lambda control-plane calls: none executed.
- Live S3 bucket: untouched.
- `.env`, credentials, and AWS profiles: unchanged.

## 7. Final Readiness

The project is ready for deployment-plan review, subject to administrator attachment of the finalized deploy-role policy and confirmation that no SCP or permission-boundary requirement changes the above least-privilege set. The policy is deployment-only and contains no cleanup permissions.