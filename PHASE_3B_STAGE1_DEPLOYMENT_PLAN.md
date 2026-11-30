# Cloud-Chat V2 — Phase 3B Stage 1 Deployment Plan (Dedicated VPC + EC2)

**Working Directory**: `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Target Account / Region**: `082229155432` · `ap-south-1` (`ap-south-1a`, `ap-south-1b`)  
**Safety Status**: `ENABLE_MOCK_MODE=True` · `ENABLE_REAL_BOTO3_DEPLOY=False` *(live execution NOT enabled)*  
**Isolation Guarantee**: Uses a dedicated test VPC (`10.90.0.0/16`); `PrimaryVPC` (`vpc-067c82112084129a7`) and its subnets are **not** modified or deleted.

---

## 1. Exact Resources to Be Created (Stage 1)

| # | Resource Type | Logical Name | Configuration |
| :-: | :--- | :--- | :--- |
| 1 | **VPC** | `cc-stage1-vpc` | CIDR `10.90.0.0/16`, DNS support & DNS hostnames enabled |
| 2 | **Internet Gateway** | `cc-stage1-vpc-igw` | Attached to `cc-stage1-vpc` |
| 3 | **Private Subnet** | `cc-stage1-private-a` | CIDR `10.90.1.0/24`, AZ `ap-south-1a`, `is_public=False` |
| 4 | **Public Subnet** | `cc-stage1-public-b` | CIDR `10.90.2.0/24`, AZ `ap-south-1b`, `is_public=True` (`MapPublicIpOnLaunch=True`) |
| 5 | **Route Table & Association** | `cc-stage1-vpc-public-rt` | `0.0.0.0/0` → `cc-stage1-vpc-igw`, associated with `cc-stage1-public-b` |
| 6 | **Security Group** | `cc-stage1-ec2-sg` | VPC `cc-stage1-vpc`; **0 inbound rules**; outbound TCP 443 (`0.0.0.0/0`) and TCP 80 (`0.0.0.0/0`) |
| 7 | **IAM Role** | `cc-stage1-ec2-role` | Trust policy `ec2.amazonaws.com` + `AmazonSSMManagedInstanceCore` attached |
| 8 | **IAM Instance Profile** | `cc-stage1-ec2-role-profile` | Linked to `cc-stage1-ec2-role` |
| 9 | **EC2 Instance + Root EBS** | `cc-stage1-app` | `t3.micro`, AL2023 `ami-05521b1f668b4bfd5`, 8 GiB `gp3` encrypted root (`/dev/xvda`), `EbsOptimized=True`, `Monitoring=Enabled`, IMDSv2 `HttpTokens=required`, placed in `cc-stage1-public-b` (or `cc-stage1-private-a` for private-only test) |

*(Excluded intentionally from Stage 1: NAT Gateway, Load Balancer, RDS.)*

---

## 2. Deployment Order & Dependencies

1. **VPC** (`cc-stage1-vpc`)
2. **Internet Gateway** (`cc-stage1-vpc-igw`) → attach to VPC
3. **Subnets** (`cc-stage1-private-a` in `ap-south-1a`, `cc-stage1-public-b` in `ap-south-1b`) → **Public Route Table** (`0.0.0.0/0` → IGW) → associate with `cc-stage1-public-b`
4. **Security Group** (`cc-stage1-ec2-sg` in `cc-stage1-vpc`)
5. **IAM Role** (`cc-stage1-ec2-role`) → **Attach Policy** (`AmazonSSMManagedInstanceCore`) → **Instance Profile** (`cc-stage1-ec2-role-profile`)
6. **EC2 Instance** (`cc-stage1-app`) referencing SG, Subnet, and Instance Profile (with IAM propagation retry, `instance_running` waiter, and `describe_instances` refresh)

---

## 3. Required IAM Permissions & EC2/IAM Options

* **EC2 & VPC Permissions (`DryRun` verified)**: `ec2:CreateVpc`, `ec2:ModifyVpcAttribute`, `ec2:CreateInternetGateway`, `ec2:AttachInternetGateway`, `ec2:CreateSubnet`, `ec2:ModifySubnetAttribute`, `ec2:CreateRouteTable`, `ec2:CreateRoute`, `ec2:AssociateRouteTable`, `ec2:CreateSecurityGroup`, `ec2:CreateTags`, `ec2:AuthorizeSecurityGroupEgress`, `ec2:RevokeSecurityGroupEgress`, `ec2:RunInstances`, `ec2:Describe*`.
* **IAM Permissions (Unverified read-only on `CloudChatTerraformDeployRole`)**:
  * Creating the SSM role/profile requires: `iam:CreateRole`, `iam:AttachRolePolicy`, `iam:CreateInstanceProfile`, `iam:AddRoleToInstanceProfile`, `iam:PassRole` (and `iam:TagRole` if tagging roles).
  * **Alternative without creating a new IAM role**:
    * `ec2.run_instances` can launch an EC2 instance **without** `IamInstanceProfile` at the AWS API level, or with a pre-existing instance profile (which still requires `iam:PassRole` on that role, without modifying the role).
    * However, **AWS Systems Manager (SSM) Session Manager requires** an attached IAM instance profile with `AmazonSSMManagedInstanceCore`; without it, SSM connectivity will not register.

---

## 4. Network & SSM Connectivity Design (No NAT Gateway)

* **Outbound & SSM Connectivity**:
  * Placing the test EC2 instance in `cc-stage1-public-b` (`10.90.2.0/24`) with `AssociatePublicIpAddress=True` and the public route table (`0.0.0.0/0` → `cc-stage1-vpc-igw`) provides direct outbound HTTPS (TCP 443) to AWS SSM endpoints (`ssm.ap-south-1.amazonaws.com`, `ssmmessages.ap-south-1.amazonaws.com`, `ec2messages.ap-south-1.amazonaws.com`) **without** a NAT Gateway.
  * Because `cc-stage1-ec2-sg` has **zero inbound rules** (no SSH port 22 or RDP port 3389), the instance has no open inbound attack surface while still supporting SSM Session Manager.
* **Private Subnet (`10.90.1.0/24`)**:
  * Provisioned in `ap-south-1a` to validate multi-AZ subnet creation and route-table isolation (`ISOLATED` classification in `DependencyResolver`). Note: an instance launched into `cc-stage1-private-a` without a NAT Gateway or VPC Endpoints will have no outbound internet/SSM access.

---

## 5. Approximate Costs & Cost Risks

* **VPC, Subnets, IGW, Route Table, Security Group, IAM**: \$0.00.
* **EC2 `t3.micro` + 8 GiB `gp3` + Public IPv4 (for ~1 hour test)**: ~\$0.01–\$0.02 total (compute ~\$0.0114/hr + public IPv4 \$0.005/hr + negligible prorated EBS).
* **Cost Risk**: Leaving the instance or EBS volume running for days/months accrues ~\$10–\$14/month. Immediate cleanup after verification keeps cost to a few cents.

---

## 6. Verification Procedure (`AWSVerificationService`)

1. Automatically triggered after `deploy_ec2` / `deploy_stack` completes in Real Mode (`is_mock=False`).
2. Validates active STS account (`082229155432`) and region (`ap-south-1`).
3. Queries `ec2.describe_instances`, `ec2.describe_volumes`, and `ec2.describe_security_groups` (read-only).
4. Confirms: instance `running`, `t3.micro`, expected AMI `ami-05521b1f668b4bfd5`, `VpcId == cc-stage1-vpc`, `SubnetId`, `gp3` 8 GiB encrypted root volume attached, and zero open SSH/RDP ingress rules.

---

## 7. Expected Resource IDs to Track (Persisted Incrementally in SQLite)

* `vpc-xxxxxxxx` (`aws_vpc`)
* `igw-xxxxxxxx` (`aws_internet_gateway`)
* `subnet-xxxxxxxx` × 2 (`aws_subnet`)
* `rtb-xxxxxxxx` (`aws_route_table`)
* `sg-xxxxxxxx` (`aws_security_group`)
* `cc-stage1-ec2-role` (`aws_iam_role`)
* `cc-stage1-ec2-role-profile` (`aws_iam_instance_profile`)
* `i-xxxxxxxx` (`aws_instance`)

---

## 8. Exact Cleanup Order (Explicit Approval Required)

Executed only via `DeploymentService.cleanup_deployment(deployment_id, approved=True)` using tracked `aws_resource_ids`:
1. `ec2_instance` (`terminate_instances` + `instance_terminated` waiter)
2. `security_group` (`delete_security_group`)
3. `iam_instance_profile` (`remove_role_from_instance_profile` + `delete_instance_profile`)
4. `iam_role` (`detach_role_policy` + `delete_role_policy` + `delete_role`)
5. `route_table` (`disassociate_route_table` + `delete_route_table`)
6. `internet_gateway` (`detach_internet_gateway` + `delete_internet_gateway`)
7. `subnet` × 2 (`delete_subnet`)
8. `vpc` (`delete_vpc`)

---

## 9. Rollback & Failure-Handling Procedure

* **No Auto-Destroy on Failure**: If any step fails (e.g., `iam:CreateRole` `AccessDenied` or `run_instances` failure), `DeploymentService` records `FAILED` (0 resources) or `PARTIALLY_DEPLOYED` (with all created IDs preserved in `aws_resource_ids`).
* **Duplicate Prevention**: `PARTIALLY_DEPLOYED` blocks re-execution of the same `deployment_id` so duplicate VPCs/EC2s cannot be launched accidentally.
* **Recovery**: Inspect the redacted error in `execution_logs` (or `iam_error`), fix the root cause (e.g. missing IAM permission), run explicit cleanup on any partial resources if needed, and initiate a fresh planning/approval cycle.
