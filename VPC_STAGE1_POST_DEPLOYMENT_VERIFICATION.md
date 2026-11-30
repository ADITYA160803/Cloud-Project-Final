# VPC Stage 1 — Post-Deployment Read-Only Verification

**Date:** 2026-11-28  
**Deployment ID:** `20a1126f-eb76-477f-be41-64aff338210f`  
**Service:** `vpc`  
**Execution Mode:** `real`  
**AWS Account:** `082229155432`  
**AWS Region:** `ap-south-1`  
**Profile:** `cloud-chat-deploy`

---

## Approved Seven-Operation Plan vs. Live AWS State

| # | Planned Operation | Expected | Actual AWS Resource ID | Status |
|---|---|---|---|---|
| 1 | Create VPC `cc-stage1-vpc` CIDR `10.90.0.0/16` | VPC | `vpc-0d7185276e8dfb35c` | ✅ PASS |
| 2 | Create Internet Gateway `cc-stage1-vpc-igw` | IGW | `igw-08b7cad4990bca135` | ✅ PASS |
| 3 | Attach IGW to VPC | Attachment | (sub-operation of IGW; no separate ID) | ✅ PASS |
| 4 | Create private subnet `cc-stage1-private-a` `10.90.1.0/24` `ap-south-1a` | Subnet | `subnet-0429a10a0483ca837` | ✅ PASS |
| 5 | Create public subnet `cc-stage1-public-b` `10.90.2.0/24` `ap-south-1b` | Subnet | `subnet-029d51cfb5f292245` | ✅ PASS |
| 6 | Create public route table `cc-stage1-vpc-public-rt`, add route `0.0.0.0/0 → IGW` | Route Table | `rtb-0ea0a05c43df6c920` | ✅ PASS |
| 7 | Associate public subnet with public route table | Association | `rtbassoc-0d6f13f417b46f847` (sub-operation; not separately persisted in SQLite) | ✅ PASS |

**All 7 planned operations: PASS.**

---

## Detailed Resource Verification

### VPC
- **ID:** `vpc-0d7185276e8dfb35c`
- **Name tag:** `cc-stage1-vpc`
- **CIDR:** `10.90.0.0/16`
- **State:** `available`
- **IsDefault:** `false`
- **DNS Support:** `True`
- **DNS Hostnames:** `True`

### Internet Gateway
- **ID:** `igw-08b7cad4990bca135`
- **Name tag:** `cc-stage1-vpc-igw`
- **State:** `available`
- **Attached to VPC:** `vpc-0d7185276e8dfb35c` ✅

### Subnet — Private
- **ID:** `subnet-0429a10a0483ca837`
- **Name tag:** `cc-stage1-private-a`
- **CIDR:** `10.90.1.0/24`
- **AZ:** `ap-south-1a`
- **MapPublicIpOnLaunch:** `false` ✅ (correctly private)

### Subnet — Public
- **ID:** `subnet-029d51cfb5f292245`
- **Name tag:** `cc-stage1-public-b`
- **CIDR:** `10.90.2.0/24`
- **AZ:** `ap-south-1b`
- **MapPublicIpOnLaunch:** `true` ✅ (correctly public)

### Public Route Table
- **ID:** `rtb-0ea0a05c43df6c920`
- **Name tag:** `cc-stage1-vpc-public-rt`
- **Routes:**
  - `10.90.0.0/16 → local` (State: `active`) ✅
  - `0.0.0.0/0 → igw-08b7cad4990bca135` (State: `active`) ✅
- **Association:** `rtbassoc-0d6f13f417b46f847 → subnet-029d51cfb5f292245` (`cc-stage1-public-b`) ✅

### Auto-Created Main Route Table (Expected AWS Behaviour)
- **ID:** `rtb-09fc0b83211354c4b`
- **Main:** `true`
- **Routes:** `10.90.0.0/16 → local` only (no public route)
- **Note:** AWS automatically creates a main route table for every new VPC. This was not part of the approved plan and requires no action.

---

## EC2 Instance Check
- **EC2 instances in VPC `vpc-0d7185276e8dfb35c`:** `[]` — **zero instances created** ✅
- This was a VPC-only deployment. No EC2 resource was included in the approved plan or deployed.

---

## PrimaryVPC Preservation Check
- **PrimaryVPC ID:** `vpc-067c82112084129a7`
- **State:** `available`
- **CIDR:** `10.0.0.0/16`
- **Tags:** `Name=PrimaryVPC`, `ManagedBy=cloud-chat`, `Environment=generated`
- **Verdict:** Completely untouched by this deployment. ✅

---

## SQLite Deployment Tracking Analysis

**Deployment record** (`deployment_id=20a1126f-eb76-477f-be41-64aff338210f`):

| Field | Value |
|---|---|
| `service` | `vpc` |
| `status` | `completed` |
| `execution_mode` | `real` |
| `aws_account_id` | `082229155432` |
| `aws_region` | `ap-south-1` |
| `verification_status` | `VERIFIED` |

**Tracked resource IDs (5 of 7 operations):**

```json
[
  "vpc-0d7185276e8dfb35c",
  "igw-08b7cad4990bca135",
  "subnet-0429a10a0483ca837",
  "subnet-029d51cfb5f292245",
  "rtb-0ea0a05c43df6c920"
]
```

**Two operations not tracked as separate IDs:**
- **IGW attachment** (operation 3): Attachment state is a property of the IGW object itself, not a separately addressable AWS resource ID.
- **Route table association** (operation 7): `rtbassoc-0d6f13f417b46f847` was created but not persisted in SQLite. The association is a sub-resource of the route table `rtb-0ea0a05c43df6c920` which is tracked.

This is expected behaviour for the current implementation. All 5 trackable, independently addressable AWS resource IDs are correctly persisted.

---

## UI Bug Analysis

### Bug 1 — EC2 "RUNNING" Card with Unknown Instance ID

**Symptom:** The verification UI renders a green `RUNNING` badge under "Compute (EC2 Instance)" with instance ID `"None provisioned"` even though no EC2 instance was deployed.

**Root cause:** [`ui/verification_view.py` lines ~170–207](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/ui/verification_view.py#L170-L207) unconditionally renders an EC2 compute card for every deployment result, regardless of deployment type. When `instance_id is None` (as it is for VPC-only), the helper `_mock_tag(None)` returns the string `"None provisioned"`, but the green `RUNNING` state badge is applied regardless.

**Fix needed:** Guard the EC2 card rendering with a check for whether an EC2 resource is actually present in the deployment plan (e.g., `if instance_id is not None:`).

---

### Bug 2 — VPC / Subnet IDs Show as "Not available"

**Symptom:** The verification UI shows `VPC ID: Not available` and `Subnet ID: Not available` even though the VPC and subnets were successfully deployed and their IDs are in SQLite.

**Root cause:** [`ui/verification_view.py` lines ~213–240](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/ui/verification_view.py#L213-L240) reads VPC and subnet IDs exclusively from `plan_result.normalized_spec.resources[0].network.vpc_id` and `.subnet_id`. For a VPC-only deployment, `normalized_spec.resources` is `[]` (no EC2/compute resources), so the index access fails and both values fall through to the `"Not available"` default. The actual resource IDs are present in the SQLite record but are never read by the UI.

**Fix needed:** For VPC-only deployments, read VPC and subnet IDs from the SQLite-tracked `aws_resource_ids` list rather than from `resources[0].network`.

---

### Bug 3 — `VERIFIED` Status with Zero Actual Checks

**Symptom:** `verification_status = VERIFIED` and `verification_details.summary = "All 0 live AWS infrastructure properties verified"` with an empty `checks` array.

**Root cause:** The `AWSVerificationService` multi-service (VPC-only) code path does not currently call any live AWS `describe_vpcs` / `describe_subnets` / `describe_route_tables` checks. It records a no-op verification pass. The database column `verification_status` is set to `VERIFIED` after a function that runs zero checks returns successfully.

**Fix needed:** Implement a live VPC verification function in `AWSVerificationService` that calls `describe_vpcs`, `describe_internet_gateways`, `describe_subnets`, and `describe_route_tables` for each tracked resource ID and records the results in `verification_details.checks`.

---

## Summary

| Check | Result |
|---|---|
| All 7 planned operations deployed | ✅ PASS |
| VPC CIDR, DNS support, DNS hostnames | ✅ PASS |
| IGW created and attached | ✅ PASS |
| Private subnet CIDR, AZ, no public IP | ✅ PASS |
| Public subnet CIDR, AZ, public IP on launch | ✅ PASS |
| Public route table with `0.0.0.0/0 → IGW` | ✅ PASS |
| Public subnet associated with public route table | ✅ PASS |
| No EC2 instance created | ✅ PASS |
| PrimaryVPC untouched | ✅ PASS |
| SQLite: 5 resource IDs persisted | ✅ PASS (2 sub-ops have no separate AWS ID) |
| UI EC2 "RUNNING" bug | ⚠️ BUG (unconditional EC2 card render) |
| UI VPC/Subnet "Not available" bug | ⚠️ BUG (reads only from `resources[0].network`) |
| AWSVerificationService runs 0 actual checks | ⚠️ BUG (no-op multi-service verification) |

**Deployment result: Correct and complete. All 7 infrastructure operations succeeded and match the approved plan. Three UI/verification bugs were identified — none affect actual AWS state.**

---

*Verification performed read-only. No AWS resources were created, modified, or deleted during this verification task.*
