# Cloud-Chat V2 — Phase 3D Report-Only IAM Diagnostic & Least-Privilege Policy Proposal

**Working Directory**: `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Target Account / Role**: `082229155432` · `arn:aws:iam::082229155432:role/CloudChatTerraformDeployRole`  
**Region**: `ap-south-1`  
**Safety Flags**: `ENABLE_MOCK_MODE=True` · `ENABLE_REAL_BOTO3_DEPLOY=False` *(unchanged)*

---

## 1. Inspection of Current Permission-Checking Implementation

`AWSPermissionService.check_stage1_readiness()` in [services/aws_permission_service.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/aws_permission_service.py) performs a strict read-only gate:
1. Verifies active STS identity, `expected_account_id`, and `expected_region`.
2. Converts the STS assumed-role ARN (`arn:aws:sts::082229155432:assumed-role/CloudChatTerraformDeployRole/<session>`) to `arn:aws:iam::082229155432:role/CloudChatTerraformDeployRole` and calls `iam:SimulatePrincipalPolicy` for all 42 `STAGE1_REQUIRED_ACTIONS`.
3. In Phase 3D live verification, `iam:SimulatePrincipalPolicy` was denied (`AccessDenied`), so the service fell back to read-only EC2 `Describe*` and `DryRun=True` probes:
   * **9 `VERIFIED_ALLOWED`**: `ec2:CreateVpc`, `ec2:CreateInternetGateway`, `ec2:DescribeInstances`, `ec2:DescribeImages`, `ec2:DescribeVolumes`, `ec2:DescribeSecurityGroups`, `ec2:DescribeVpcs`, `ec2:DescribeSubnets`, `ec2:DescribeRouteTables`.
   * **0 `VERIFIED_DENIED`**.
   * **33 `UNVERIFIED`**: All IAM write/PassRole/cleanup actions and EC2/VPC mutating/cleanup actions that cannot be verified without `iam:SimulatePrincipalPolicy`.
4. Because `AWSPermissionService` refuses to assume `UNVERIFIED` actions are allowed, `ready` is `False` and real deployment is blocked.

*(Code observation: `deploy_ec2` also calls `iam.create_role(..., Tags=[...])` and `deploy_vpc_item` calls `ec2:CreateTags` on VPC/IGW/Subnets/RouteTables; `iam:TagRole` should be included alongside `iam:CreateRole` in the IAM policy.)*

---

## 2. Exact IAM Permissions Needed by `CloudChatTerraformDeployRole` (Stage 1)

### A. Permission Gate & Read-Only Verification (5 + 1 actions)
* `iam:SimulatePrincipalPolicy` *(scoped to `CloudChatTerraformDeployRole` so Phase 3C/3D gate can verify all actions read-only)*
* `ec2:DescribeAvailabilityZones`, `ec2:DescribeVpcs`, `ec2:DescribeSubnets`, `ec2:DescribeRouteTables`, `ec2:DescribeSecurityGroups`, `ec2:DescribeImages`, `ec2:DescribeInstanceTypes`, `ec2:DescribeInstances`, `ec2:DescribeVolumes`, `ec2:DescribeInternetGateways`

### B. Stage 1 Deployment Permissions (Separated from Cleanup)
* **VPC & Networking**:
  * `ec2:CreateVpc`, `ec2:ModifyVpcAttribute`
  * `ec2:CreateSubnet`, `ec2:ModifySubnetAttribute`
  * `ec2:CreateInternetGateway`, `ec2:AttachInternetGateway`
  * `ec2:CreateRouteTable`, `ec2:CreateRoute`, `ec2:AssociateRouteTable`
* **Security Group & Tagging**:
  * `ec2:CreateSecurityGroup`, `ec2:AuthorizeSecurityGroupEgress`, `ec2:RevokeSecurityGroupEgress`, `ec2:AuthorizeSecurityGroupIngress` *(optional restricted SSH)*, `ec2:CreateTags`
* **IAM Role & Instance Profile (Scoped)**:
  * `iam:CreateRole`, `iam:TagRole`, `iam:AttachRolePolicy`, `iam:CreateInstanceProfile`, `iam:AddRoleToInstanceProfile`, `iam:PassRole`
* **EC2 Launch**:
  * `ec2:RunInstances`

### C. Stage 1 Cleanup Permissions (Separated for Least-Privilege / Optional Toggle)
* **EC2 & VPC Teardown**:
  * `ec2:TerminateInstances`, `ec2:DeleteSecurityGroup`, `ec2:DisassociateRouteTable`, `ec2:DeleteRouteTable`, `ec2:DetachInternetGateway`, `ec2:DeleteInternetGateway`, `ec2:DeleteSubnet`, `ec2:DeleteVpc`
* **IAM Teardown (Scoped)**:
  * `iam:GetInstanceProfile`, `iam:RemoveRoleFromInstanceProfile`, `iam:DeleteInstanceProfile`, `iam:ListAttachedRolePolicies`, `iam:ListRolePolicies`, `iam:DetachRolePolicy`, `iam:DeleteRolePolicy`, `iam:DeleteRole`

---

## 3. `iam:PassRole` Resource Scope & Trust Relationships

### `iam:PassRole` Scope
* **Resource**: `arn:aws:iam::082229155432:role/*-role-*` *(or `arn:aws:iam::082229155432:role/cc-stage1-*` for strict Stage 1 isolation)*
* **Required Condition**:
  ```json
  "Condition": {
    "StringEquals": {
      "iam:PassedToService": "ec2.amazonaws.com"
    }
  }
  ```
* This prevents `CloudChatTerraformDeployRole` from passing arbitrary admin roles or passing roles to unintended AWS services.

### Trust Relationships
1. **Deployment Role (`CloudChatTerraformDeployRole`)**:
   * Trusted principal: the operator's IAM user/role in account `082229155432` (configured in `~/.aws/config` for `cloud-chat-deploy`), action `sts:AssumeRole`.
2. **Created EC2 Execution Role (`*-role-*`)**:
   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {
         "Effect": "Allow",
         "Principal": { "Service": "ec2.amazonaws.com" },
         "Action": "sts:AssumeRole"
       }
     ]
   }
   ```
   * Attached managed policy: `arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore` (enforced via `iam:AttachRolePolicy` condition `iam:PolicyARN`).

---

## 4. Least-Privilege IAM Policy Proposal (Stage 1)

### Policy 1 — Stage 1 Deployment & Permission Gate Policy (No Cleanup)
```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "Stage1PermissionGateSimulation",
      "Effect": "Allow",
      "Action": "iam:SimulatePrincipalPolicy",
      "Resource": "arn:aws:iam::082229155432:role/CloudChatTerraformDeployRole"
    },
    {
      "Sid": "Stage1ReadOnlyDescribe",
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
      "Sid": "Stage1NetworkAndEC2Deploy",
      "Effect": "Allow",
      "Action": [
        "ec2:CreateVpc",
        "ec2:ModifyVpcAttribute",
        "ec2:CreateSubnet",
        "ec2:ModifySubnetAttribute",
        "ec2:CreateInternetGateway",
        "ec2:AttachInternetGateway",
        "ec2:CreateRouteTable",
        "ec2:CreateRoute",
        "ec2:AssociateRouteTable",
        "ec2:CreateSecurityGroup",
        "ec2:AuthorizeSecurityGroupEgress",
        "ec2:RevokeSecurityGroupEgress",
        "ec2:AuthorizeSecurityGroupIngress",
        "ec2:CreateTags",
        "ec2:RunInstances"
      ],
      "Resource": "*",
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
        "arn:aws:iam::082229155432:role/*-role-*",
        "arn:aws:iam::082229155432:instance-profile/*-profile-*"
      ]
    },
    {
      "Sid": "Stage1AttachSSMManagedPolicyOnly",
      "Effect": "Allow",
      "Action": "iam:AttachRolePolicy",
      "Resource": "arn:aws:iam::082229155432:role/*-role-*",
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
      "Resource": "arn:aws:iam::082229155432:role/*-role-*",
      "Condition": {
        "StringEquals": {
          "iam:PassedToService": "ec2.amazonaws.com"
        }
      }
    }
  ]
}
```

### Policy 2 — Stage 1 Cleanup Policy (Separated for Explicit Teardown)
```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "Stage1EC2AndNetworkCleanup",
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
      "Resource": "*",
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
        "arn:aws:iam::082229155432:role/*-role-*",
        "arn:aws:iam::082229155432:instance-profile/*-profile-*"
      ]
    }
  ]
}
```

---

## 5. Safety Confirmation

* **No AWS IAM policies or credentials were modified.**
* **No real AWS resources were created, modified, or deleted.**
* `ENABLE_MOCK_MODE=True` and `ENABLE_REAL_BOTO3_DEPLOY=False` remain unchanged.
