# Cloud-Chat V2 — Phase 3B Final Pre-Deployment Validation Report

**Working Directory**: `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Validation Date**: 2026-11-28  
**Target Account / Region**: `082229155432` · `ap-south-1` · Role `CloudChatTerraformDeployRole`  
**Safety Flags**: `ENABLE_MOCK_MODE=True` · `ENABLE_REAL_BOTO3_DEPLOY=False` *(unchanged)*

---

## Final Readiness Classification

* **Stage 1 (Dedicated VPC + Networking + EC2 with SSM IAM Role)**: **READY WITH LIMITATIONS**
  * **Code & Architecture**: **READY** — All Stage 1 provisioning, incremental tracking, Mock/Real separation, verification, and reverse-order cleanup logic are implemented and verified by mocked tests.
  * **AWS Account Permissions**: **UNVERIFIED / LIMITED** — Core `ec2:CreateVpc`, `CreateSubnet`, `CreateInternetGateway`, `CreateRouteTable`, `CreateSecurityGroup`, and `RunInstances` passed `DryRun=True`, but IAM write/PassRole actions and several EC2 modify/tag/cleanup actions remain unverified against live AWS.

---

## 1. IAM Blocker Analysis

* **Verified Allowed Permissions (Phase 3A)**:
  * `sts:GetCallerIdentity`
  * `ec2:DescribeAvailabilityZones`, `ec2:DescribeVpcs`, `ec2:DescribeSubnets`, `ec2:DescribeRouteTables`, `ec2:DescribeSecurityGroups`, `ec2:DescribeImages`, `ec2:DescribeInstanceTypes`
  * `ec2:CreateVpc`, `ec2:CreateSubnet`, `ec2:CreateInternetGateway`, `ec2:CreateRouteTable`, `ec2:CreateSecurityGroup`, `ec2:RunInstances` (via `DryRun=True` → `DryRunOperation`)
* **Verified Denied Permissions (Phase 3A)**:
  * `ec2:DescribeInstanceTypeOfferings` (`UnauthorizedOperation`)
  * `iam:ListRoles`, `iam:GetRole`, `iam:ListAttachedRolePolicies`, `iam:SimulatePrincipalPolicy` (`AccessDenied`)
* **Unverified Permissions (Not Tested in Phase 3A)**:
  * **EC2/VPC Mutating & Cleanup**: `ec2:ModifyVpcAttribute`, `ec2:AttachInternetGateway`, `ec2:ModifySubnetAttribute`, `ec2:CreateRoute`, `ec2:AssociateRouteTable`, `ec2:CreateTags`, `ec2:AuthorizeSecurityGroupEgress`, `ec2:RevokeSecurityGroupEgress`, `ec2:DescribeInstances`, `ec2:DescribeVolumes`, `ec2:TerminateInstances`, `ec2:DeleteSecurityGroup`, `ec2:DisassociateRouteTable`, `ec2:DeleteRouteTable`, `ec2:DetachInternetGateway`, `ec2:DeleteInternetGateway`, `ec2:DeleteSubnet`, `ec2:DeleteVpc`.
  * **IAM Write & Cleanup**: `iam:CreateRole`, `iam:TagRole`, `iam:AttachRolePolicy`, `iam:CreateInstanceProfile`, `iam:AddRoleToInstanceProfile`, `iam:PassRole`, `iam:GetInstanceProfile`, `iam:RemoveRoleFromInstanceProfile`, `iam:DeleteInstanceProfile`, `iam:ListRolePolicies`, `iam:DetachRolePolicy`, `iam:DeleteRolePolicy`, `iam:DeleteRole`.
* **Using an Existing Instance Profile Without Modifying It**:
  * At the AWS API level, launching EC2 with an existing instance profile does not modify the profile, **but `iam:PassRole` is still strictly required** on the underlying IAM role.
  * Additionally, `Boto3Deployer.deploy_ec2` currently creates a new IAM role and instance profile rather than accepting an existing profile name, and `iam:ListRoles`/`iam:GetRole` are denied so existing profiles cannot be discovered read-only.

---

## 2. Network Architecture Verification (`PHASE_3B_STAGE1_DEPLOYMENT_PLAN.md` & `deploy_vpc_item`)

* **Public Subnet (`10.90.2.0/24`, `ap-south-1b`)**: Configured with `is_public=True`, `MapPublicIpOnLaunch=True`, and explicitly associated with `cc-stage1-vpc-public-rt` (`0.0.0.0/0` → `cc-stage1-vpc-igw`).
* **Private Subnet (`10.90.1.0/24`, `ap-south-1a`)**: Configured with `is_public=False` (`MapPublicIpOnLaunch` not enabled) and has **no** public route table association; it inherits the VPC main route table (local `10.90.0.0/16` routing only, zero Internet Gateway route).
* **Security Group (`cc-stage1-ec2-sg`)**: Zero inbound rules (`ingress` empty); outbound rules scoped to TCP 443 (`0.0.0.0/0`) and TCP 80 (`0.0.0.0/0`), supporting outbound HTTPS to AWS SSM endpoints (`ssm`, `ssmmessages`, `ec2messages`).
* **Public IP Assignment**: Enabled only when launching into the public subnet (`deployment_mode=PUBLIC`, `public_ip=True`); disabled in `PRIVATE` mode.

---

## 3. EC2 & SSM Verification

* **AMI & Architecture**: AL2023 `ami-05521b1f668b4bfd5` (`x86_64`, `RootDeviceName=/dev/xvda`, `State=available`) matches `t3.micro` (`x86_64`) in `ap-south-1`.
* **SSM Agent & Registration**: Official Amazon Linux 2023 AMIs include `amazon-ssm-agent` preinstalled. With `AmazonSSMManagedInstanceCore` attached via `cc-stage1-ec2-role-profile` and outbound TCP 443 via the public subnet + IGW, the instance registers with SSM automatically after boot.
* **Hardening**: `Boto3Deployer.deploy_ec2` enforces `MetadataOptions={"HttpEndpoint": "enabled", "HttpTokens": "required", "HttpPutResponseHopLimit": 1}` (IMDSv2), `EbsOptimized=True`, `Monitoring={"Enabled": True}`, and `Encrypted=True` on the `gp3` root volume using the AMI's resolved `RootDeviceName`.

---

## 4. Deployment & Cleanup Code Inspection

* **Immediate Resource ID Persistence**: Both `deploy_ec2` and `deploy_stack` call `record_resource` / `record_fn` immediately after each AWS resource creation, invoking `on_resource_created` → `DeploymentRepository.update_deployment_record(deployment_id, aws_resource_ids=ids)`.
* **Pre-Existing Resource Protection**: Pre-existing `security_group_ids`, `vpc_id`, and `subnet_id` are never passed to `record_resource` / `record_fn`, so they cannot enter `aws_resource_ids` or `cleanup_deployment`.
* **Termination & Dependency Ordering**: `cleanup_resources` executes `ec2.terminate_instances` + `ec2.get_waiter("instance_terminated").wait(...)` before `ec2.delete_security_group`, and follows `CLEANUP_ORDER` (`ec2_instance` → `security_group` → `iam_instance_profile` → `iam_role` → `route_table` [disassociate non-main first] → `internet_gateway` [detach first] → `subnet` → `vpc`).
* **Partial Failure Recovery & Explicit Approval**: `PARTIALLY_DEPLOYED` preserves partial `aws_resource_ids` and blocks duplicate re-execution; `FAILED` (0 resources) allows retry; `DeploymentService.cleanup_deployment` raises `ApprovalError` unless `approved=True` (gated behind a confirmation checkbox in `ui/verification_view.py`).

---

## 5. Exact Permissions Still Needed From AWS Account Administrator

Before running a live Stage 1 test without `AccessDenied` failures, confirm `CloudChatTerraformDeployRole` has:
1. **IAM Role & Profile**: `iam:CreateRole`, `iam:TagRole`, `iam:AttachRolePolicy`, `iam:CreateInstanceProfile`, `iam:AddRoleToInstanceProfile`, `iam:PassRole` (plus `iam:GetInstanceProfile`, `iam:RemoveRoleFromInstanceProfile`, `iam:DeleteInstanceProfile`, `iam:ListAttachedRolePolicies`, `iam:ListRolePolicies`, `iam:DetachRolePolicy`, `iam:DeleteRolePolicy`, `iam:DeleteRole` for cleanup).
2. **EC2/VPC Mutate & Cleanup**: `ec2:ModifyVpcAttribute`, `ec2:AttachInternetGateway`, `ec2:ModifySubnetAttribute`, `ec2:CreateRoute`, `ec2:AssociateRouteTable`, `ec2:CreateTags`, `ec2:AuthorizeSecurityGroupEgress`, `ec2:RevokeSecurityGroupEgress`, `ec2:DescribeInstances`, `ec2:DescribeVolumes`, `ec2:TerminateInstances`, `ec2:DeleteSecurityGroup`, `ec2:DisassociateRouteTable`, `ec2:DeleteRouteTable`, `ec2:DetachInternetGateway`, `ec2:DeleteInternetGateway`, `ec2:DeleteSubnet`, `ec2:DeleteVpc`.

---

## 6. Test Results

* **Full Pytest Suite** (`python -m pytest -q --tb=short`): **277 passed, 0 failed, 0 skipped**.
* *(All AWS calls in automated tests are mocked; no real AWS resources were created, modified, or deleted.)*
