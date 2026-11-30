# Cloud-Chat V2 — Phase 4D Live AWS Read-Only Permission Re-Verification Report

**Working Directory**: `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Verification Date**: 2026-11-28  
**Profile Used**: `cloud-chat-deploy`  
**Account ID**: `082229155432`  
**Assumed Role ARN**: `arn:aws:sts::082229155432:assumed-role/CloudChatTerraformDeployRole/botocore-session-1795882214`  
**Region**: `ap-south-1`  
**Safety Flags**: `ENABLE_MOCK_MODE=True` · `ENABLE_REAL_BOTO3_DEPLOY=False` *(unchanged)*

---

## 1. Executive Summary

- **Overall `ready` Status**: **`False`** *(Blocked by 1 denied simulation check)*
- **`cleanup_ready` Status**: **`True`** *(All 16 cleanup actions `VERIFIED_ALLOWED`)*
- **`iam:PassRole` Status**: **`VERIFIED_ALLOWED`**
- **Counts**:
  - **`VERIFIED_ALLOWED`**: **`45`**
  - **`VERIFIED_DENIED`**: **`1`** (`iam:AddRoleToInstanceProfile`)
  - **`UNVERIFIED`**: **`0`**
- **Summary**: `Blocked: 45 allowed, 1 denied, 0 unverified.`

---

## 2. Why `iam:AddRoleToInstanceProfile` Returned `VERIFIED_DENIED` (Stopped Per Phase 4D Rules)

With the Phase 4C per-ARN simulation fix, **8 of the 9** previously `UNVERIFIED` actions (`ec2:CreateSubnet`, `ec2:AttachInternetGateway`, `ec2:CreateRouteTable`, `ec2:AssociateRouteTable`, `ec2:CreateSecurityGroup`, `ec2:CreateTags`, `ec2:RunInstances`, and `ec2:DetachInternetGateway`) now evaluated cleanly to **`VERIFIED_ALLOWED`**.

However, **`iam:AddRoleToInstanceProfile`** returned **`VERIFIED_DENIED`** with detail:
> `Denied by IAM simulation (implicitDeny on arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000).`

**Root Cause**:
In [services/aws_permission_service.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/aws_permission_service.py), the `iam_add_role_to_profile` `SimulationGroup` specifies two `resource_arns`:
1. `arn:aws:iam::082229155432:instance-profile/cc-stage1-app-profile-00000000` *(evaluated `allowed`)*
2. `arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000` *(evaluated `implicitDeny`)*

In AWS IAM's service authorization model, `iam:AddRoleToInstanceProfile` only supports the `instance-profile/*` resource type (`arn:aws:iam::account-id:instance-profile/instance-profile-name`), not `role/*`. When `SimulatePrincipalPolicy` evaluates `iam:AddRoleToInstanceProfile` against `role/cc-stage1-app-role-00000000`, AWS IAM returns `implicitDeny` because `role/*` is not a supported resource ARN for that action.

Per Phase 4D rules, execution stopped here without bypassing the permission gate or modifying code, `.env`, IAM policies, or AWS resources.

---

## 3. Complete Individual Results (All 46 Required Actions)

| # | Category | Action | Status | Source | Resource ARNs | Context Keys | Detail |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 01 | VPC | `ec2:CreateVpc` | `VERIFIED_ALLOWED` | `iam_simulate` | `['*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['*']` with context `[aws:RequestedRegion]`. |
| 02 | VPC | `ec2:ModifyVpcAttribute` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:vpc/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['arn:aws:ec2:ap-south-1:082229155432:vpc/*']` with context `[aws:RequestedRegion]`. |
| 03 | Subnet | `ec2:CreateSubnet` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:vpc/*', 'arn:aws:ec2:ap-south-1:082229155432:subnet/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['vpc/*', 'subnet/*']` with context `[aws:RequestedRegion]`. |
| 04 | Subnet | `ec2:ModifySubnetAttribute` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:subnet/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['subnet/*']` with context `[aws:RequestedRegion]`. |
| 05 | IGW | `ec2:CreateInternetGateway` | `VERIFIED_ALLOWED` | `iam_simulate` | `['*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['*']` with context `[aws:RequestedRegion]`. |
| 06 | IGW | `ec2:AttachInternetGateway` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:internet-gateway/*', 'arn:aws:ec2:ap-south-1:082229155432:vpc/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['internet-gateway/*', 'vpc/*']` with context `[aws:RequestedRegion]`. |
| 07 | RouteTable | `ec2:CreateRouteTable` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:vpc/*', 'arn:aws:ec2:ap-south-1:082229155432:route-table/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['vpc/*', 'route-table/*']` with context `[aws:RequestedRegion]`. |
| 08 | RouteTable | `ec2:CreateRoute` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:route-table/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['route-table/*']` with context `[aws:RequestedRegion]`. |
| 09 | RouteTable | `ec2:AssociateRouteTable` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:route-table/*', 'arn:aws:ec2:ap-south-1:082229155432:subnet/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['route-table/*', 'subnet/*']` with context `[aws:RequestedRegion]`. |
| 10 | SecurityGroup | `ec2:CreateSecurityGroup` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:vpc/*', 'arn:aws:ec2:ap-south-1:082229155432:security-group/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['vpc/*', 'security-group/*']` with context `[aws:RequestedRegion]`. |
| 11 | SecurityGroup | `ec2:AuthorizeSecurityGroupEgress` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:security-group/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['security-group/*']` with context `[aws:RequestedRegion]`. |
| 12 | SecurityGroup | `ec2:RevokeSecurityGroupEgress` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:security-group/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['security-group/*']` with context `[aws:RequestedRegion]`. |
| 13 | SecurityGroup | `ec2:CreateTags` | `VERIFIED_ALLOWED` | `iam_simulate` | `['instance/*', 'volume/*', 'network-interface/*', 'vpc/*', 'subnet/*', 'internet-gateway/*', 'route-table/*', 'security-group/*']` | `['aws:RequestedRegion', 'ec2:CreateAction']` | Allowed for representative creation & SG ARNs with context `[aws:RequestedRegion, ec2:CreateAction]`. |
| 14 | IAM | `iam:CreateRole` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000']` | `[]` | Allowed for representative ARN(s). |
| 15 | IAM | `iam:TagRole` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000']` | `[]` | Allowed for representative ARN(s). |
| 16 | IAM | `iam:AttachRolePolicy` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000']` | `['iam:PolicyARN']` | Allowed for representative ARN(s) with context `[iam:PolicyARN]`. |
| 17 | IAM | `iam:CreateInstanceProfile` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:instance-profile/cc-stage1-app-profile-00000000']` | `[]` | Allowed for representative ARN(s). |
| 18 | IAM | `iam:AddRoleToInstanceProfile` | **`VERIFIED_DENIED`** | `iam_simulate` | `['arn:aws:iam::082229155432:instance-profile/cc-stage1-app-profile-00000000', 'arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000']` | `[]` | **Denied by IAM simulation (`implicitDeny on arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000`)**. |
| 19 | IAM | `iam:PassRole` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000']` | `['iam:PassedToService']` | Allowed for representative ARN(s) with context `[iam:PassedToService]`. |
| 20 | EC2 | `ec2:RunInstances` | `VERIFIED_ALLOWED` | `iam_simulate` | `['instance/*', 'volume/*', 'network-interface/*', 'subnet/*', 'security-group/*', 'arn:aws:ec2:ap-south-1::image/ami-*']` | `['aws:RequestedRegion', 'ec2:InstanceType']` | Allowed for `instance/*` (`t3.micro`) & dependent resources with `aws:RequestedRegion`. |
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
| 35 | Cleanup | `ec2:DetachInternetGateway` | `VERIFIED_ALLOWED` | `iam_simulate` | `['arn:aws:ec2:ap-south-1:082229155432:internet-gateway/*', 'arn:aws:ec2:ap-south-1:082229155432:vpc/*']` | `['aws:RequestedRegion']` | Allowed for representative ARN(s) `['internet-gateway/*', 'vpc/*']` with context `[aws:RequestedRegion]`. |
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

## 4. Safety Confirmation

- `ENABLE_MOCK_MODE=True` and `ENABLE_REAL_BOTO3_DEPLOY=False` remain unchanged.
- No deployment or cleanup functions were executed.
- No AWS resources, IAM policies, `.env` files, or AWS credentials were created, modified, or deleted.
