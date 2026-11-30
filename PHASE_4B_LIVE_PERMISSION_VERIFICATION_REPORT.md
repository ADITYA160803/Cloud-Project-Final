# Cloud-Chat V2 — Phase 4B Live Read-Only AWS Permission Verification Report

**Working Directory**: `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Verification Date**: 2026-11-28  
**Profile Used**: `cloud-chat-deploy`  
**Account ID**: `082229155432`  
**Assumed Role ARN**: `arn:aws:sts::082229155432:assumed-role/CloudChatTerraformDeployRole/botocore-session-1795881834`  
**Region**: `ap-south-1`  
**Safety Flags**: `ENABLE_MOCK_MODE=True` · `ENABLE_REAL_BOTO3_DEPLOY=False` *(unchanged)*

---

## 1. Executive Summary

- **Gate Result (`AWSPermissionService.check_stage1_readiness("082229155432", "ap-south-1")`)**: **`READY: False`**
- **Summary**: `Blocked: 37 allowed, 0 denied, 9 unverified.`
- **`iam:PassRole` Status**: `VERIFIED_ALLOWED`
- **Cleanup Readiness (`cleanup_ready`)**: `False` *(because `ec2:DetachInternetGateway` is `UNVERIFIED`)*
- **Live Deployment Status**: **NOT APPROVED / BLOCKED**

---

## 2. Why 9 Actions Returned `UNVERIFIED` (Stopped Per Phase 4B Rules)

Zero actions were `VERIFIED_DENIED` (`[]`), confirming that the attached policies (`CloudChat-Stage1-Deployment-Policy` and `CloudChat-Stage1-Cleanup-Policy`) did not produce any `implicitDeny` or `explicitDeny` on the evaluated actions.

However, **9 actions** returned `UNVERIFIED` with `Incomplete resource evaluation; missing simulation for ...`:
1. `ec2:CreateSubnet`
2. `ec2:AttachInternetGateway`
3. `ec2:CreateRouteTable`
4. `ec2:AssociateRouteTable`
5. `ec2:CreateSecurityGroup`
6. `ec2:CreateTags`
7. `iam:AddRoleToInstanceProfile`
8. `ec2:RunInstances`
9. `ec2:DetachInternetGateway`

**Root Cause**: Every single one of those 9 actions belongs to a **multi-ARN** `SimulationGroup` in [services/aws_permission_service.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/aws_permission_service.py) (where `len(group.resource_arns) > 1`). In `AWSPermissionService._simulate_group()`, `expected_arns.issubset(seen_resource_names)` requires AWS `iam:SimulatePrincipalPolicy` to echo back every exact wildcard string from `ResourceArns` in `EvalResourceName`. On live AWS `SimulatePrincipalPolicy`, those multi-ARN batches did not return `EvalResourceName` values matching all requested wildcard strings, so `_simulate_group()` conservatively retained `UNVERIFIED` rather than treating an incomplete resource match as `VERIFIED_ALLOWED`.

Per Phase 4B instructions, execution stopped here without modifying code, `.env`, or AWS resources.

---

## 3. Complete Permission Readiness Results (All 46 Required Actions)

| # | Category | Action | Status | Source | Resource ARNs | Context Keys | Detail |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 01 | VPC | `ec2:CreateVpc` | `VERIFIED_ALLOWED` | `iam_simulate` | `['*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['*']` with context `[aws:RequestedRegion]`. |
| 02 | VPC | `ec2:ModifyVpcAttribute` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:vpc/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['arn:aws:ec2:ap-south-1:082229155432:vpc/*']` with context `[aws:RequestedRegion]`. |
| 03 | Subnet | `ec2:CreateSubnet` | `UNVERIFIED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:vpc/*', 'arn:aws:ec2:ap-south-1:082229155432:subnet/*']` | `['aws:RequestedRegion']` | Incomplete resource evaluation; missing simulation for `subnet/*`, `vpc/*`. |
| 04 | Subnet | `ec2:ModifySubnetAttribute` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:subnet/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['arn:aws:ec2:ap-south-1:082229155432:subnet/*']` with context `[aws:RequestedRegion]`. |
| 05 | IGW | `ec2:CreateInternetGateway` | `VERIFIED_ALLOWED` | `iam_simulate` | `['*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['*']` with context `[aws:RequestedRegion]`. |
| 06 | IGW | `ec2:AttachInternetGateway` | `UNVERIFIED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:internet-gateway/*', 'arn:aws:ec2:ap-south-1:082229155432:vpc/*']` | `['aws:RequestedRegion']` | Incomplete resource evaluation; missing simulation for `internet-gateway/*`, `vpc/*`. |
| 07 | RouteTable | `ec2:CreateRouteTable` | `UNVERIFIED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:vpc/*', 'arn:aws:ec2:ap-south-1:082229155432:route-table/*']` | `['aws:RequestedRegion']` | Incomplete resource evaluation; missing simulation for `route-table/*`, `vpc/*`. |
| 08 | RouteTable | `ec2:CreateRoute` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:route-table/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['arn:aws:ec2:ap-south-1:082229155432:route-table/*']` with context `[aws:RequestedRegion]`. |
| 09 | RouteTable | `ec2:AssociateRouteTable` | `UNVERIFIED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:route-table/*', 'arn:aws:ec2:ap-south-1:082229155432:subnet/*']` | `['aws:RequestedRegion']` | Incomplete resource evaluation; missing simulation for `route-table/*`, `subnet/*`. |
| 10 | SecurityGroup | `ec2:CreateSecurityGroup` | `UNVERIFIED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:vpc/*', 'arn:aws:ec2:ap-south-1:082229155432:security-group/*']` | `['aws:RequestedRegion']` | Incomplete resource evaluation; missing simulation for `security-group/*`, `vpc/*`. |
| 11 | SecurityGroup | `ec2:AuthorizeSecurityGroupEgress` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:security-group/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['arn:aws:ec2:ap-south-1:082229155432:security-group/*']` with context `[aws:RequestedRegion]`. |
| 12 | SecurityGroup | `ec2:RevokeSecurityGroupEgress` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:security-group/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['arn:aws:ec2:ap-south-1:082229155432:security-group/*']` with context `[aws:RequestedRegion]`. |
| 13 | SecurityGroup | `ec2:CreateTags` | `UNVERIFIED` | `iam_simulate` | `['instance/*', 'volume/*', 'network-interface/*', 'vpc/*', 'subnet/*', 'internet-gateway/*', 'route-table/*', 'security-group/*']` | `['aws:RequestedRegion', 'ec2:CreateAction']` | Incomplete resource evaluation; missing simulation for `instance/*`, `internet-gateway/*`, etc. |
| 14 | IAM | `iam:CreateRole` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000']` | `[]` | Allowed for representative ARN(s). |
| 15 | IAM | `iam:TagRole` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000']` | `[]` | Allowed for representative ARN(s). |
| 16 | IAM | `iam:AttachRolePolicy` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000']` | `['iam:PolicyARN']` | Allowed for representative ARN(s) with context `[iam:PolicyARN]`. |
| 17 | IAM | `iam:CreateInstanceProfile` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:instance-profile/cc-stage1-app-profile-00000000']` | `[]` | Allowed for representative ARN(s). |
| 18 | IAM | `iam:AddRoleToInstanceProfile` | `UNVERIFIED` | `iam_simulate` | `['arn:aws:iam::082229155432:instance-profile/cc-stage1-app-profile-00000000', 'arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000']` | `[]` | Incomplete resource evaluation; missing simulation for `instance-profile/...`, `role/...`. |
| 19 | IAM | `iam:PassRole` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000']` | `['iam:PassedToService']` | Allowed for representative ARN(s) with context `[iam:PassedToService]`. |
| 20 | EC2 | `ec2:RunInstances` | `UNVERIFIED` | `iam_simulate` | `['instance/*', 'volume/*', 'network-interface/*', 'subnet/*', 'security-group/*', 'arn:aws:ec2:ap-south-1::image/ami-*']` | `['aws:RequestedRegion', 'ec2:InstanceType']` | Incomplete resource evaluation; missing simulation for `network-interface/*`, `security-group/*`, etc. |
| 21 | EC2 | `ec2:DescribeAvailabilityZones` | `VERIFIED_ALLOWED` | `iam_simulate` | `['*']` | `[]` | Allowed for representative ARN(s) `['*']`. |
| 22 | EC2 | `ec2:DescribeInstanceTypes` | `VERIFIED_ALLOWED` | `iam_simulate` | `['*']` | `[]` | Allowed for representative ARN(s) `['*']`. |
| 23 | EC2 | `ec2:DescribeInternetGateways` | `VERIFIED_ALLOWED` | `iam_simulate` | `['*']` | `[]` | Allowed for representative ARN(s) `['*']`. |
| 24 | EC2 | `ec2:DescribeInstances` | `VERIFIED_ALLOWED` | `iam_simulate` | `['*']` | `[]` | Allowed for representative ARN(s) `['*']`. |
| 25 | EC2 | `ec2:DescribeImages` | `VERIFIED_ALLOWED` | `iam_simulate` | `['*']` | `[]` | Allowed for representative ARN(s) `['*']`. |
| 26 | EC2 | `ec2:DescribeVolumes` | `VERIFIED_ALLOWED` | `iam_simulate` | `['*']` | `[]` | Allowed for representative ARN(s) `['*']`. |
| 27 | EC2 | `ec2:DescribeSecurityGroups` | `VERIFIED_ALLOWED` | `iam_simulate` | `['*']` | `[]` | Allowed for representative ARN(s) `['*']`. |
| 28 | EC2 | `ec2:DescribeVpcs` | `VERIFIED_ALLOWED` | `iam_simulate` | `['*']` | `[]` | Allowed for representative ARN(s) `['*']`. |
| 29 | EC2 | `ec2:DescribeSubnets` | `VERIFIED_ALLOWED` | `iam_simulate` | `['*']` | `[]` | Allowed for representative ARN(s) `['*']`. |
| 30 | EC2 | `ec2:DescribeRouteTables` | `VERIFIED_ALLOWED` | `iam_simulate` | `['*']` | `[]` | Allowed for representative ARN(s) `['*']`. |
| 31 | Cleanup | `ec2:TerminateInstances` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:instance/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) with context `[aws:RequestedRegion]`. |
| 32 | Cleanup | `ec2:DeleteSecurityGroup` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:security-group/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) with context `[aws:RequestedRegion]`. |
| 33 | Cleanup | `ec2:DisassociateRouteTable` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:route-table/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) with context `[aws:RequestedRegion]`. |
| 34 | Cleanup | `ec2:DeleteRouteTable` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:route-table/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) with context `[aws:RequestedRegion]`. |
| 35 | Cleanup | `ec2:DetachInternetGateway` | `UNVERIFIED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:internet-gateway/*', 'arn:aws:ec2:ap-south-1:082229155432:vpc/*']` | `['aws:RequestedRegion']` | Incomplete resource evaluation; missing simulation for `internet-gateway/*`, `vpc/*`. |
| 36 | Cleanup | `ec2:DeleteInternetGateway` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:internet-gateway/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) with context `[aws:RequestedRegion]`. |
| 37 | Cleanup | `ec2:DeleteSubnet` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:subnet/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) with context `[aws:RequestedRegion]`. |
| 38 | Cleanup | `ec2:DeleteVpc` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:vpc/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) with context `[aws:RequestedRegion]`. |
| 39 | Cleanup | `iam:GetInstanceProfile` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:instance-profile/cc-stage1-app-profile-00000000']` | `[]` | Allowed for representative ARN(s). |
| 40 | Cleanup | `iam:RemoveRoleFromInstanceProfile` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:instance-profile/cc-stage1-app-profile-00000000']` | `[]` | Allowed for representative ARN(s). |
| 41 | Cleanup | `iam:DeleteInstanceProfile` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:instance-profile/cc-stage1-app-profile-00000000']` | `[]` | Allowed for representative ARN(s). |
| 42 | Cleanup | `iam:ListAttachedRolePolicies` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000']` | `[]` | Allowed for representative ARN(s). |
| 43 | Cleanup | `iam:ListRolePolicies` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000']` | `[]` | Allowed for representative ARN(s). |
| 44 | Cleanup | `iam:DetachRolePolicy` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000']` | `[]` | Allowed for representative ARN(s). |
| 45 | Cleanup | `iam:DeleteRolePolicy` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000']` | `[]` | Allowed for representative ARN(s). |
| 46 | Cleanup | `iam:DeleteRole` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000']` | `[]` | Allowed for representative ARN(s). |

---

## 4. IAM Simulation vs. Actual Deployment Authorization

- **IAM Simulation (`iam:SimulatePrincipalPolicy`)**: Evaluates attached identity-based policies (`CloudChat-Stage1-Deployment-Policy`, `CloudChat-Stage1-Cleanup-Policy`) against representative ARNs/context. Even when all 46 actions return `VERIFIED_ALLOWED`, simulation does **not** test AWS Organizations SCPs, KMS key policies, or live EC2 service quotas/capacity.
- **Actual Deployment Authorization**: Enforced live at API execution time by AWS STS/IAM against actual resource IDs and request context.
- **Current Conclusion**: Live deployment is **NOT approved** (`READY: False`, `37` allowed, `0` denied, `9` unverified).

---

## 5. Safety Confirmation

- `ENABLE_MOCK_MODE=True` and `ENABLE_REAL_BOTO3_DEPLOY=False` remain unchanged.
- `DeploymentService.execute_deployment()`, `execute_stage1_deployment()`, and `Boto3Deployer.deploy_ec2()` were **not** called.
- No AWS resources, IAM policies, `.env` files, or AWS credentials were created, modified, or deleted.
