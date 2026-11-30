# Cloud-Chat V2 — Phase 3F Final IAM Policy Validation & Permission Gate Compatibility Report

**Working Directory**: `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Validation Date**: 2026-11-28  
**Target Account / Region**: `082229155432` · `ap-south-1` · Role `CloudChatTerraformDeployRole`  
**Safety Flags**: `ENABLE_MOCK_MODE=True` · `ENABLE_REAL_BOTO3_DEPLOY=False` *(unchanged)*

---

## Final Recommendation

**READY FOR ADMIN REVIEW** *(with required `AWSPermissionService` `ResourceArns`/`ContextEntries` update noted in Section 4 before running the Phase 3C/3D gate against resource-scoped policies)*

---

## 1. Corrected Policy 1 JSON (Stage 1 Deployment & Permission Gate)

Key corrections applied over Phase 3E:
* Added `ec2:DescribeInstanceTypes` to `Stage1EC2ReadOnlyDescribe` for pre-flight instance-type availability checks.
* Split `ec2:RunInstances` so `ec2:InstanceType = t3.micro` is evaluated strictly on `arn:aws:ec2:ap-south-1:082229155432:instance/*`, while dependent resources (`volume/*`, `network-interface/*`, `subnet/*`, `security-group/*`, `image/ami-*`) use `aws:RequestedRegion = ap-south-1` (avoiding condition evaluation failures on non-instance ARNs).

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "Stage1SimulateSelfOnly",
      "Effect": "Allow",
      "Action": "iam:SimulatePrincipalPolicy",
      "Resource": "arn:aws:iam::082229155432:role/CloudChatTerraformDeployRole"
    },
    {
      "Sid": "Stage1EC2ReadOnlyDescribe",
      "Effect": "Allow",
      "Action": [
        "ec2:DescribeAvailabilityZones",
        "ec2:DescribeVpcs",
        "ec2:DescribeSubnets",
        "ec2:DescribeRouteTables",
        "ec2:DescribeInternetGateways",
        "ec2:DescribeSecurityGroups",
        "ec2:DescribeImages",
        "ec2:DescribeInstanceTypes",
        "ec2:DescribeInstances",
        "ec2:DescribeVolumes"
      ],
      "Resource": "*"
    },
    {
      "Sid": "Stage1VPCTopLevelCreate",
      "Effect": "Allow",
      "Action": [
        "ec2:CreateVpc",
        "ec2:CreateInternetGateway"
      ],
      "Resource": "*",
      "Condition": {
        "StringEquals": {
          "aws:RequestedRegion": "ap-south-1"
        }
      }
    },
    {
      "Sid": "Stage1NetworkResourcesScoped",
      "Effect": "Allow",
      "Action": [
        "ec2:ModifyVpcAttribute",
        "ec2:CreateSubnet",
        "ec2:ModifySubnetAttribute",
        "ec2:AttachInternetGateway",
        "ec2:CreateRouteTable",
        "ec2:CreateRoute",
        "ec2:AssociateRouteTable",
        "ec2:CreateSecurityGroup",
        "ec2:AuthorizeSecurityGroupEgress",
        "ec2:RevokeSecurityGroupEgress"
      ],
      "Resource": [
        "arn:aws:ec2:ap-south-1:082229155432:vpc/*",
        "arn:aws:ec2:ap-south-1:082229155432:subnet/*",
        "arn:aws:ec2:ap-south-1:082229155432:internet-gateway/*",
        "arn:aws:ec2:ap-south-1:082229155432:route-table/*",
        "arn:aws:ec2:ap-south-1:082229155432:security-group/*"
      ],
      "Condition": {
        "StringEquals": {
          "aws:RequestedRegion": "ap-south-1"
        }
      }
    },
    {
      "Sid": "Stage1RunInstancesInstanceTypeRestricted",
      "Effect": "Allow",
      "Action": "ec2:RunInstances",
      "Resource": "arn:aws:ec2:ap-south-1:082229155432:instance/*",
      "Condition": {
        "StringEquals": {
          "aws:RequestedRegion": "ap-south-1",
          "ec2:InstanceType": "t3.micro"
        }
      }
    },
    {
      "Sid": "Stage1RunInstancesDependentResources",
      "Effect": "Allow",
      "Action": "ec2:RunInstances",
      "Resource": [
        "arn:aws:ec2:ap-south-1:082229155432:volume/*",
        "arn:aws:ec2:ap-south-1:082229155432:network-interface/*",
        "arn:aws:ec2:ap-south-1:082229155432:subnet/*",
        "arn:aws:ec2:ap-south-1:082229155432:security-group/*",
        "arn:aws:ec2:ap-south-1::image/ami-*"
      ],
      "Condition": {
        "StringEquals": {
          "aws:RequestedRegion": "ap-south-1"
        }
      }
    },
    {
      "Sid": "Stage1CreateTagsOnCreationOnly",
      "Effect": "Allow",
      "Action": "ec2:CreateTags",
      "Resource": [
        "arn:aws:ec2:ap-south-1:082229155432:instance/*",
        "arn:aws:ec2:ap-south-1:082229155432:volume/*",
        "arn:aws:ec2:ap-south-1:082229155432:network-interface/*",
        "arn:aws:ec2:ap-south-1:082229155432:vpc/*",
        "arn:aws:ec2:ap-south-1:082229155432:subnet/*",
        "arn:aws:ec2:ap-south-1:082229155432:internet-gateway/*",
        "arn:aws:ec2:ap-south-1:082229155432:route-table/*"
      ],
      "Condition": {
        "StringEquals": {
          "aws:RequestedRegion": "ap-south-1",
          "ec2:CreateAction": [
            "RunInstances",
            "CreateVpc",
            "CreateSubnet",
            "CreateInternetGateway",
            "CreateRouteTable"
          ]
        }
      }
    },
    {
      "Sid": "Stage1CreateTagsOnSecurityGroup",
      "Effect": "Allow",
      "Action": "ec2:CreateTags",
      "Resource": "arn:aws:ec2:ap-south-1:082229155432:security-group/*",
      "Condition": {
        "StringEquals": {
          "aws:RequestedRegion": "ap-south-1"
        }
      }
    },
    {
      "Sid": "Stage1IAMRoleAndProfileCreate",
      "Effect": "Allow",
      "Action": [
        "iam:CreateRole",
        "iam:TagRole",
        "iam:CreateInstanceProfile",
        "iam:AddRoleToInstanceProfile"
      ],
      "Resource": [
        "arn:aws:iam::082229155432:role/cc-stage1-*-role-*",
        "arn:aws:iam::082229155432:instance-profile/cc-stage1-*-profile-*"
      ]
    },
    {
      "Sid": "Stage1AttachSSMManagedPolicyOnly",
      "Effect": "Allow",
      "Action": "iam:AttachRolePolicy",
      "Resource": "arn:aws:iam::082229155432:role/cc-stage1-*-role-*",
      "Condition": {
        "ArnEquals": {
          "iam:PolicyARN": "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
        }
      }
    },
    {
      "Sid": "Stage1PassRoleToEC2Only",
      "Effect": "Allow",
      "Action": "iam:PassRole",
      "Resource": "arn:aws:iam::082229155432:role/cc-stage1-*-role-*",
      "Condition": {
        "StringEquals": {
          "iam:PassedToService": "ec2.amazonaws.com"
        }
      }
    }
  ]
}
```

---

## 2. Corrected Policy 2 JSON (Stage 1 Cleanup)

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "Stage1CleanupReadDescribe",
      "Effect": "Allow",
      "Action": [
        "ec2:DescribeInstances",
        "ec2:DescribeRouteTables",
        "ec2:DescribeInternetGateways"
      ],
      "Resource": "*"
    },
    {
      "Sid": "Stage1EC2AndNetworkCleanupScoped",
      "Effect": "Allow",
      "Action": [
        "ec2:TerminateInstances",
        "ec2:DeleteSecurityGroup",
        "ec2:DisassociateRouteTable",
        "ec2:DeleteRouteTable",
        "ec2:DetachInternetGateway",
        "ec2:DeleteInternetGateway",
        "ec2:DeleteSubnet",
        "ec2:DeleteVpc"
      ],
      "Resource": [
        "arn:aws:ec2:ap-south-1:082229155432:instance/*",
        "arn:aws:ec2:ap-south-1:082229155432:security-group/*",
        "arn:aws:ec2:ap-south-1:082229155432:route-table/*",
        "arn:aws:ec2:ap-south-1:082229155432:internet-gateway/*",
        "arn:aws:ec2:ap-south-1:082229155432:subnet/*",
        "arn:aws:ec2:ap-south-1:082229155432:vpc/*"
      ],
      "Condition": {
        "StringEquals": {
          "aws:RequestedRegion": "ap-south-1"
        }
      }
    },
    {
      "Sid": "Stage1IAMCleanupScoped",
      "Effect": "Allow",
      "Action": [
        "iam:GetInstanceProfile",
        "iam:RemoveRoleFromInstanceProfile",
        "iam:DeleteInstanceProfile",
        "iam:ListAttachedRolePolicies",
        "iam:ListRolePolicies",
        "iam:DetachRolePolicy",
        "iam:DeleteRolePolicy",
        "iam:DeleteRole"
      ],
      "Resource": [
        "arn:aws:iam::082229155432:role/cc-stage1-*-role-*",
        "arn:aws:iam::082229155432:instance-profile/cc-stage1-*-profile-*"
      ]
    }
  ]
}
```

---

## 3. Complete Stage 1 API Action Coverage Matrix

| Category | Stage 1 Code Actions | Covered In | Resource Scope |
| :--- | :--- | :--- | :--- |
| **Permission Gate** | `iam:SimulatePrincipalPolicy` | Policy 1 | `role/CloudChatTerraformDeployRole` |
| **Read / Verify** | `ec2:DescribeAvailabilityZones`, `DescribeVpcs`, `DescribeSubnets`, `DescribeRouteTables`, `DescribeInternetGateways`, `DescribeSecurityGroups`, `DescribeImages`, `DescribeInstanceTypes`, `DescribeInstances`, `DescribeVolumes` | Policy 1 (+ Policy 2 subset) | `*` (AWS EC2 `Describe*` requires `*`) |
| **VPC / IGW Create** | `ec2:CreateVpc`, `CreateInternetGateway` | Policy 1 | `*` + `aws:RequestedRegion=ap-south-1` |
| **Network Mutate** | `ec2:ModifyVpcAttribute`, `CreateSubnet`, `ModifySubnetAttribute`, `AttachInternetGateway`, `CreateRouteTable`, `CreateRoute`, `AssociateRouteTable`, `CreateSecurityGroup`, `AuthorizeSecurityGroupEgress`, `RevokeSecurityGroupEgress` | Policy 1 | Account/region `vpc/*`, `subnet/*`, `internet-gateway/*`, `route-table/*`, `security-group/*` |
| **EC2 Launch** | `ec2:RunInstances` | Policy 1 | `instance/*` (`ec2:InstanceType=t3.micro`) + `volume/*`, `network-interface/*`, `subnet/*`, `security-group/*`, `image/ami-*` |
| **Tagging** | `ec2:CreateTags` | Policy 1 | `ec2:CreateAction` on creation resources + `security-group/*` |
| **IAM Deploy** | `iam:CreateRole`, `TagRole`, `CreateInstanceProfile`, `AddRoleToInstanceProfile`, `AttachRolePolicy`, `PassRole` | Policy 1 | `role/cc-stage1-*-role-*`, `instance-profile/cc-stage1-*-profile-*`, `AmazonSSMManagedInstanceCore`, `PassedToService=ec2.amazonaws.com` |
| **Cleanup** | `ec2:TerminateInstances`, `DeleteSecurityGroup`, `DisassociateRouteTable`, `DeleteRouteTable`, `DetachInternetGateway`, `DeleteInternetGateway`, `DeleteSubnet`, `DeleteVpc`, `iam:GetInstanceProfile`, `RemoveRoleFromInstanceProfile`, `DeleteInstanceProfile`, `ListAttachedRolePolicies`, `ListRolePolicies`, `DetachRolePolicy`, `DeleteRolePolicy`, `DeleteRole` | Policy 2 | Account/region EC2/network ARNs + `cc-stage1-*` IAM ARNs |

---

## 4. Permission Gate Compatibility Findings (`services/aws_permission_service.py`)

Inspecting [services/aws_permission_service.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/aws_permission_service.py) revealed a critical compatibility gap when evaluating **resource-scoped and condition-scoped** policies (Policy 1 & Policy 2):

1. **Current Behavior**: `check_stage1_readiness()` calls `iam_client.simulate_principal_policy(PolicySourceArn=principal_arn, ActionNames=action_names)` **without** `ResourceArns` or `ContextEntries`.
2. **Effect on Policy 1 & Policy 2**:
   * `SimulatePrincipalPolicy` defaults `ResourceArns` to `["*"]` and `ContextEntries` to `[]`.
   * Any statement scoped to `role/cc-stage1-*-role-*`, `arn:aws:ec2:ap-south-1:082229155432:instance/*`, or requiring `aws:RequestedRegion`, `ec2:InstanceType`, `iam:PassedToService`, `iam:PolicyARN`, or `ec2:CreateAction` will evaluate to **`implicitDeny`** under wildcard `ResourceArns=["*"]` with empty context!
   * Conversely, evaluating with `ResourceArns=["*"]` cannot verify resource-scoped boundaries.
3. **Required Future Gate Enhancement (Before Live Stage 1 Test)**:
   * Group/simulate actions per representative `ResourceArns` and `ContextEntries`:
     * `ec2:RunInstances` → `ResourceArns=["arn:aws:ec2:ap-south-1:082229155432:instance/*", "arn:aws:ec2:ap-south-1:082229155432:subnet/*", ...]`, `ContextEntries=[aws:RequestedRegion="ap-south-1", ec2:InstanceType="t3.micro"]`.
     * `iam:PassRole` → `ResourceArns=["arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000"]`, `ContextEntries=[iam:PassedToService="ec2.amazonaws.com"]`.
     * `iam:AttachRolePolicy` → `ResourceArns=["arn:aws:iam::082229155432:role/cc-stage1-app-role-00000000"]`, `ContextEntries=[iam:PolicyARN="arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"]`.
     * `ec2:CreateTags` → `ResourceArns=[...]` + `ContextEntries=[ec2:CreateAction="RunInstances"]` (and `security-group/*` without `CreateAction`).
   * Any action that cannot be meaningfully simulated with representative ARNs/context must remain **`UNVERIFIED`** rather than `VERIFIED_ALLOWED`.
4. **Distinction Between Verification Layers**:
   * **Policy Simulation Success** (`iam:SimulatePrincipalPolicy`): Proves attached IAM policies allow the simulated action/ARN/context combination, but does not test SCPs, resource-based policies on external accounts, or runtime AWS capacity/quotas.
   * **Actual AWS API Authorization**: Evaluated live at request time by AWS STS/IAM (including session policies, SCPs, and actual resource ARNs).
   * **Successful Real Deployment & Cleanup**: Confirmed only when `deploy_ec2`/`deploy_stack`, `AWSVerificationService`, and `cleanup_deployment` succeed against AWS.

---

## 5. Remaining Unverified Permissions & Admin Checklist

* **Remaining Unverified Until Policies Are Attached & Gate Updated**: All 33 mutating/cleanup/IAM actions on `CloudChatTerraformDeployRole`.
* **JSON & Grammar Validation**: Both Policy 1 and Policy 2 JSON documents were validated for syntax (`json.loads`), valid IAM policy version (`2012-10-17`), valid AWS condition keys (`aws:RequestedRegion`, `ec2:InstanceType`, `ec2:CreateAction`, `iam:PolicyARN`, `iam:PassedToService`), and valid ARN formats.

### Administrator Approval Checklist
- [ ] Review and attach **Policy 1** and **Policy 2** to `CloudChatTerraformDeployRole` (`082229155432`).
- [ ] Confirm `CloudChatTerraformDeployRole` trust relationship is restricted to the intended operator IAM principal.
- [ ] Update `AWSPermissionService.check_stage1_readiness` to pass representative `ResourceArns` and `ContextEntries` per action group (or mark non-simulatable actions `UNVERIFIED`).
- [ ] Re-run **Phase 3D** read-only permission check and confirm `READY: True` before enabling any Stage 1 live test.

---

## 6. Safety Confirmation

* **No IAM policies or AWS credentials were modified.**
* **No real AWS resources were created, modified, or deleted.**
* `ENABLE_MOCK_MODE=True` and `ENABLE_REAL_BOTO3_DEPLOY=False` remain unchanged.
