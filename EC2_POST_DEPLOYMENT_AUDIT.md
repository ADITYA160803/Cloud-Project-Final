# Cloud-Chat V2 — EC2 Post-Deployment Audit (`bb65cf13`)

**Audit Date:** 2026-11-29  
**Mode:** Strictly Read-Only (no source files, `.env`, IAM policies, or AWS resources modified)  
**Full Deployment ID:** `bb65cf13-6a14-4d35-ab00-aea358f31b7c`  
**EC2 Instance ID:** `i-0f3f32151b3c66516`  
**AWS Account / Region / VPC:** `082229155432` / `ap-south-1` / `vpc-0d7185276e8dfb35c`

---

## Executive Summary

- **Two Security Groups were created** (`sg-06a648afc0535bf27` `ubuntu-testing-sg` and `sg-06a05e17448526dd6` `app-server-sg-bb65cf13`), both in `vpc-0d7185276e8dfb35c`. Only `app-server-sg-bb65cf13` was attached to the EC2 instance; `ubuntu-testing-sg` was orphaned.
- **SQLite recorded all 5 created AWS resource IDs** (`aws_resource_ids`) plus the IAM policy attachment in `execution_logs`.
- **Verification UI `Instance ID: unknown` / `Private IP: N/A` bug confirmed** in [`services/boto3_deployer.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/boto3_deployer.py), [`services/deployment_service.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/deployment_service.py), and [`ui/verification_view.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/ui/verification_view.py).
- **Live AWS state:** Instance `i-0f3f32151b3c66516` is currently **`terminated`** (State Code `48`). Both Security Groups, the IAM Role, and the IAM Instance Profile still exist in AWS.
- **SSM Endpoint Reachability:** **Cannot reach public SSM endpoints** under the deployed network configuration (`PublicIp: null` in an IGW-routed subnet with no NAT Gateway and no Cloud-Chat-provisioned SSM VPC Interface Endpoints). Attaching `AmazonSSMManagedInstanceCore` alone does not grant SSM connectivity.

---

## 1. Duplicate Security Group Investigation (`ubuntu-testing-sg` vs `app-server-sg-bb65cf13`)

### Why Two Security Groups Were Created
1. In `normalized_spec`, the AI parser created a `security_group` item in `service_specs`:
   - `logical_id`: `"sg-ubuntu-testing"`, `config.name`: `"ubuntu-testing-sg"`, `vpc_id`: `"vpc-0d7185276e8dfb35c"`
2. However, `normalized_spec.resources[0].network.security_group_ids` was **`[]`** (the AI parser did **not** link `"sg-ubuntu-testing"` into `resources[0].network.security_group_ids`).
3. During `Boto3Deployer.deploy_stack()`:
   - First, `deploy_security_group_item()` created `ubuntu-testing-sg` (`sg-06a648afc0535bf27`) and stored `ref_map["sg-ubuntu-testing"] = "sg-06a648afc0535bf27"`.
   - Next, `_launch_stack_ec2()` called `deploy_ec2()` with `resources[0].network.security_group_ids == []`.
   - Because `existing_sgs` was empty, `deploy_ec2()` created a **second** security group `app-server-sg-bb65cf13` (`sg-06a05e17448526dd6`) and passed only `[sg-06a05e17448526dd6]` to `RunInstances`.

### Were Both Attached to the Instance?
- **No.** Both Security Groups were created in AWS (`vpc-0d7185276e8dfb35c`), but **only `app-server-sg-bb65cf13` (`sg-06a05e17448526dd6`)** was attached at launch. `ubuntu-testing-sg` (`sg-06a648afc0535bf27`) was never attached to `i-0f3f32151b3c66516`.
- Currently in live AWS, `i-0f3f32151b3c66516` is `terminated`, so its `SecurityGroups` list is `[]`, while both SGs still exist in `vpc-0d7185276e8dfb35c`.

---

## 2. SQLite Persistence Audit (`database/cloud_chat.db`)

Record `bb65cf13-6a14-4d35-ab00-aea358f31b7c`:
- **`status`:** `completed`
- **`approval_status`:** `approved`
- **`verification_status`:** `VERIFIED`
- **`aws_resource_ids`:**
  1. `sg-06a648afc0535bf27` (`ubuntu-testing-sg`)
  2. `app-server-role-bb65cf13` (IAM Role)
  3. `app-server-profile-bb65cf13` (IAM Instance Profile)
  4. `sg-06a05e17448526dd6` (`app-server-sg-bb65cf13`)
  5. `i-0f3f32151b3c66516` (EC2 Instance)
- **IAM Policy Attachment:** Recorded in `execution_logs` (`Attaching arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore to 'app-server-role-bb65cf13'... Attached SSM managed policy.`), and verified in live IAM. *(Note: `aws_resource_ids` stores resource IDs/names rather than policy-attachment ARNs, which is expected.)*
- **`verification_details`:** Saved 16 `MATCH` checks and `resources[0].raw_details` (`InstanceId: i-0f3f32151b3c66516`, `PrivateIp: 10.90.2.125`, `State: running`, `PublicIp: null`).

---

## 3. Verification UI Bug (`Instance ID: unknown` and `Private IP: N/A`)

**Confirmed.** Even though `verification_service` verified `i-0f3f32151b3c66516` and the matrix displayed the matching Instance ID, the summary card in [`ui/verification_view.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/ui/verification_view.py) renders `Instance ID: unknown` and `Private IP: N/A` immediately after deployment due to three interacting issues:

1. **`Boto3Deployer.deploy_stack()` omits instance fields** ([`services/boto3_deployer.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/boto3_deployer.py)): Its return dict does not propagate `instance_id`, `security_group_id`, `private_ip`, or `public_ip` from `_launch_stack_ec2()`.
2. **`DeploymentService` defaults missing `instance_id` to `"unknown"`** ([`services/deployment_service.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/deployment_service.py#L473)):
   - `primary_instance_id = deploy_res.get("instance_id") or "unknown"` sets `dep_result["instance_id"] = "unknown"` and `dep_result["private_ip"] = None`.
   - `verify_deployment()` returns `checks` and `overall_status`, but does **not** include `resources` (`raw_details`) in the returned `dep_result["verification"]` dict.
3. **`ui/verification_view.py` trusts `"unknown"` over fallbacks** ([`ui/verification_view.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/ui/verification_view.py#L67-L83)):
   - `dep_result.get("instance_id") != "N/A"` evaluates `"unknown" != "N/A"` as `True`, so `instance_id` becomes `"unknown"` instead of falling back to `rec.aws_resource_ids`.
   - Because `dep_result["verification"]` lacks `resources[0].raw_details`, `inst_raw` is `{}` and `private_ip` resolves to `None`, displaying `N/A`.

---

## 4. Live AWS Read-Only Verification (`ap-south-1`, Account `082229155432`)

Executed via read-only Boto3 calls using profile `cloud-chat-deploy` (`assumed-role/CloudChatTerraformDeployRole`):

| Resource / Property | Live AWS State (Current) | Deployment-Time Recorded State (`verification_details`) |
|---|---|---|
| **EC2 Instance (`i-0f3f32151b3c66516`)** | **`terminated`** (Code `48`), `t3.micro`, `ami-045869cb369530f10` (Ubuntu 22.04), `Tags: Name=app-server, Environment=Testing` | `running`, `t3.micro`, `ami-045869cb369530f10` |
| **IP Addresses** | `PrivateIpAddress: null`, `PublicIpAddress: null` (cleared on termination) | `PrivateIp: 10.90.2.125`, `PublicIp: null` |
| **VPC / Subnet** | `VpcId: null`, `SubnetId: null` (cleared on termination) | `vpc-0d7185276e8dfb35c` / `subnet-029d51cfb5f292245` |
| **IMDSv2 (`MetadataOptions`)** | `HttpTokens: "required"`, `HttpEndpoint: "enabled"`, `HttpPutResponseHopLimit: 1` | `IMDSv2 (HttpTokens): required` (`MATCH`) |
| **Detailed Monitoring** | `Monitoring.State: "enabled"` | `Detailed Monitoring: enabled` (`MATCH`) |
| **Root Volume** | `BlockDeviceMappings: []` (detached/deleted on termination) | `vol-00b78c993c31e9d93`, `/dev/sda1`, `8 GiB`, `gp3`, `Encrypted: True` |
| **SG 1 (`sg-06a648afc0535bf27`)** | Exists: `ubuntu-testing-sg` in `vpc-0d7185276e8dfb35c`; Inbound: none (`[]`); Outbound: TCP `80` & `443` to `0.0.0.0/0` | `MATCH` |
| **SG 2 (`sg-06a05e17448526dd6`)** | Exists: `app-server-sg-bb65cf13` in `vpc-0d7185276e8dfb35c`; Inbound: none (`[]`); Outbound: TCP `80` & `443` to `0.0.0.0/0` | `MATCH` |
| **IAM Instance Profile** | Exists: `app-server-profile-bb65cf13`, linked to `app-server-role-bb65cf13` | Created & propagated |
| **IAM Role & Policies** | Exists: `app-server-role-bb65cf13` (`ec2.amazonaws.com` trust); attached policy: `AmazonSSMManagedInstanceCore` | Created & attached |

---

## 5. SSM Endpoint Reachability Assessment

- **Direct SSM API check:** `ssm:DescribeInstanceInformation` returned `AccessDeniedException` for `CloudChatTerraformDeployRole` (the deploy role lacks `ssm:DescribeInstanceInformation`). `ec2:DescribeVpcEndpoints` and `ec2:DescribeNatGateways` also returned `UnauthorizedOperation`.
- **Network reachability proof (from `describe_subnets` + `describe_route_tables`):**
  - `subnet-029d51cfb5f292245` (`cc-stage1-public-b`, `10.90.2.0/24`) is associated with `rtb-0ea0a05c43df6c920` (`cc-stage1-vpc-public-rt`), whose `0.0.0.0/0` route targets **`igw-08b7cad4990bca135`** (Internet Gateway), not a NAT Gateway.
  - Because `i-0f3f32151b3c66516` was launched with **`PublicIp: null`** (as requested), the Internet Gateway **cannot** route outbound traffic for this instance to public AWS endpoints (`ssm.ap-south-1.amazonaws.com`, `ssmmessages.ap-south-1.amazonaws.com`, `ec2messages.ap-south-1.amazonaws.com`).
  - Cloud-Chat V2 did not provision VPC Interface Endpoints for SSM, and Stage 1 VPC was built without a NAT Gateway.
- **Conclusion:** Having `AmazonSSMManagedInstanceCore` attached is **insufficient** — under this network configuration (`PublicIp: null` on an IGW-routed subnet without SSM VPC endpoints), the instance **cannot reach AWS Systems Manager endpoints**. (Additionally, `i-0f3f32151b3c66516` is currently `terminated`.)
