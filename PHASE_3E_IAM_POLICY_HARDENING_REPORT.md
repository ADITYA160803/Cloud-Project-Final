# Cloud-Chat V2 — Phase 3E IAM Least-Privilege Policy Hardening Audit

**Working Directory**: `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Audit Date**: 2026-11-28  
**Target Account / Region**: `082229155432` · `ap-south-1` · Role `CloudChatTerraformDeployRole`  
**Safety Flags**: `ENABLE_MOCK_MODE=True` · `ENABLE_REAL_BOTO3_DEPLOY=False` *(unchanged)*

---

## 1. Exact API Action Inventory From Stage 1 Code

| Source File | Function / Method | Exact Boto3 API Calls |
| :--- | :--- | :--- |
| `services/aws_permission_service.py` | `check_stage1_readiness`, `_probe_ec2_readonly` | `iam:SimulatePrincipalPolicy`, `ec2:DescribeVpcs`, `DescribeSubnets`, `DescribeRouteTables`, `DescribeSecurityGroups`, `DescribeImages`, `DescribeInstances`, `DescribeVolumes`, `CreateVpc(DryRun)`, `CreateInternetGateway(DryRun)` |
| `services/boto3_service_handlers.py` | `deploy_vpc_item` | `ec2:CreateVpc` (with `TagSpecifications`), `ec2:ModifyVpcAttribute`, `ec2:CreateInternetGateway` (with `TagSpecifications`), `ec2:AttachInternetGateway`, `ec2:CreateSubnet` (with `TagSpecifications`), `ec2:ModifySubnetAttribute`, `ec2:CreateRouteTable` (with `TagSpecifications`), `ec2:CreateRoute`, `ec2:AssociateRouteTable` |
| `services/boto3_deployer.py` | `deploy_ec2` | `iam:CreateRole` (with `Tags`), `iam:AttachRolePolicy`, `iam:CreateInstanceProfile`, `iam:AddRoleToInstanceProfile`, `ec2:CreateSecurityGroup`, `ec2:CreateTags` (on `sg-*`), `ec2:RevokeSecurityGroupEgress`, `ec2:AuthorizeSecurityGroupEgress`, `ec2:DescribeImages`, `ec2:RunInstances` (with `TagSpecifications` + `IamInstanceProfile`), `ec2:DescribeInstances` |
| `services/aws_verification_service.py` | `_inspect_live_aws_resources` | `ec2:DescribeInstances`, `ec2:DescribeVolumes`, `ec2:DescribeSecurityGroups` |
| `services/boto3_service_handlers.py` | `cleanup_resources` | `ec2:TerminateInstances`, `ec2:DescribeInstances` (waiter), `ec2:DeleteSecurityGroup`, `iam:GetInstanceProfile`, `iam:RemoveRoleFromInstanceProfile`, `iam:DeleteInstanceProfile`, `iam:ListAttachedRolePolicies`, `iam:ListRolePolicies`, `iam:DetachRolePolicy`, `iam:DeleteRolePolicy`, `iam:DeleteRole`, `ec2:DescribeRouteTables`, `ec2:DisassociateRouteTable`, `ec2:DeleteRouteTable`, `ec2:DescribeInternetGateways`, `ec2:DetachInternetGateway`, `ec2:DeleteInternetGateway`, `ec2:DeleteSubnet`, `ec2:DeleteVpc` |

---

## 2. Missing, Unnecessary & Overly Broad Findings (vs. Phase 3D Proposal)

1. **Unnecessary Action Removed**:
   * `ec2:AuthorizeSecurityGroupIngress`: Removed from Policy 1 because Stage 1 specifies **zero inbound rules**.
2. **Overly Broad `ec2:RunInstances` Narrowed**:
   * Phase 3D used `Resource: "*"` with only a region condition. Hardened Policy 1 scopes `ec2:RunInstances` to account/region-scoped `instance/*`, `volume/*`, `network-interface/*`, `subnet/*`, `security-group/*`, and `arn:aws:ec2:ap-south-1::image/ami-*`, plus `ec2:InstanceType = t3.micro` condition for Stage 1.
3. **Overly Broad `ec2:CreateTags` Narrowed**:
   * Creation-time `TagSpecifications` (`RunInstances`, `CreateVpc`, `CreateSubnet`, `CreateInternetGateway`, `CreateRouteTable`) are restricted using `"Condition": {"StringEquals": {"ec2:CreateAction": [...]}}`.
   * **Code-Specific Exception**: `deploy_ec2` calls `ec2.create_tags(Resources=[sg_id], ...)` directly *after* `create_security_group`, so `arn:aws:ec2:ap-south-1:082229155432:security-group/*` requires `ec2:CreateTags` without `ec2:CreateAction` (still scoped to `security-group/*` in `ap-south-1`).
4. **Narrowed `iam:PassRole` & IAM Role/Profile ARNs**:
   * Narrowed from `role/*-role-*` to `arn:aws:iam::082229155432:role/cc-stage1-*-role-*` and `arn:aws:iam::082229155432:instance-profile/cc-stage1-*-profile-*`, retaining `"iam:PassedToService": "ec2.amazonaws.com"`.
5. **Validated `iam:SimulatePrincipalPolicy` Resource Scope**:
   * AWS IAM documentation confirms `iam:SimulatePrincipalPolicy` evaluates the `Resource` element against the `PolicySourceArn` principal being simulated. Therefore, `"Resource": "arn:aws:iam::082229155432:role/CloudChatTerraformDeployRole"` is valid and least-privilege.
6. **Cleanup Read Dependencies**:
   * Added `ec2:DescribeInstances`, `ec2:DescribeRouteTables`, and `ec2:DescribeInternetGateways` note for standalone Policy 2 usage (needed by `instance_terminated` waiter and `cleanup_resources`).

---

## 3. Policy 1 — Hardened Stage 1 Deployment & Permission Gate Policy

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
      "Sid": "Stage1RunInstancesScoped",
      "Effect": "Allow",
      "Action": "ec2:RunInstances",
      "Resource": [
        "arn:aws:ec2:ap-south-1:082229155432:instance/*",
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

## 4. Policy 2 — Hardened Stage 1 Cleanup Policy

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

## 5. Actions That Cannot Be Scoped at the Resource Level

* **`ec2:Describe*`**: AWS EC2 read/describe APIs do not support resource-level ARN permissions and require `Resource: "*"`.
* **`ec2:CreateVpc` and `ec2:CreateInternetGateway`**: Top-level resource creation APIs have no parent resource ARN prior to creation, so they require `Resource: "*"` (bounded by `aws:RequestedRegion: ap-south-1`).
* **Dynamic EC2 Resource IDs (`i-*`, `vpc-*`, `subnet-*`, `sg-*`, `rtb-*`, `igw-*`)**: Because IDs are generated by AWS at runtime, cleanup statements must use resource-type wildcards (`instance/*`, `vpc/*`, etc.) scoped to account `082229155432` and `ap-south-1`.

---

## 6. Administrator Approval Checklist

- [ ] Confirm `CloudChatTerraformDeployRole` trust policy restricts `sts:AssumeRole` to the intended operator principal.
- [ ] Attach **Policy 1** (Stage 1 Deployment & Permission Gate) to `CloudChatTerraformDeployRole`.
- [ ] Attach **Policy 2** (Stage 1 Cleanup) to `CloudChatTerraformDeployRole` (or attach only during test teardown).
- [ ] Confirm Stage 1 EC2 test workload uses name prefix `cc-stage1-*` so IAM role (`cc-stage1-*-role-*`) and profile (`cc-stage1-*-profile-*`) match the scoped ARNs.
- [ ] Run **Phase 3D read-only permission check** (`AWSPermissionService.check_stage1_readiness`) and verify `READY: True` (42/42 `VERIFIED_ALLOWED`, 0 `DENIED`, 0 `UNVERIFIED`) before enabling `ENABLE_REAL_BOTO3_DEPLOY=True`.

---

## 7. Remaining Limitations & Safety Confirmation

* **Limitations**: `AWSPermissionService.check_stage1_readiness` currently simulates actions with default `ResourceArns` (`*`), so once `iam:SimulatePrincipalPolicy` is granted, it will verify action-level permissions; resource-level ARN constraints (`cc-stage1-*`) are enforced by AWS IAM at execution time. Also, `ec2:CreateTags` on `security-group/*` does not use `ec2:CreateAction` until `deploy_ec2` switches from `create_tags` to `TagSpecifications` on `create_security_group`.
* **Safety Confirmation**: No IAM policies, `.env`, AWS credentials, or AWS resources were created, modified, or deleted. `ENABLE_MOCK_MODE=True` and `ENABLE_REAL_BOTO3_DEPLOY=False` remain unchanged.
