# Cloud-Chat V2 — Post-Termination Resource Audit

**Audit Date:** 2026-11-29  
**Mode:** Strictly Read-Only (no AWS changes, no cleanup execution, no source or `.env` modifications)  
**Deployment ID:** `bb65cf13-6a14-4d35-ab00-aea358f31b7c`  
**AWS Account / Region:** `082229155432` / `ap-south-1`  
**VPC:** `vpc-0d7185276e8dfb35c`

---

## 1. EC2 Instance Termination Confirmation

Read-only `ec2:DescribeInstances` confirmed **both** app-server instances are terminated:

| Instance ID | State | Code | Transition Reason | Attached SGs / Profile |
|---|---|---|---|---|
| `i-0c09ac6075dbe193d` | `terminated` | `48` | `User initiated (2026-11-29 08:11:39 GMT)` | `[]` / `None` |
| `i-0f3f32151b3c66516` | `terminated` | `48` | `User initiated (2026-11-29 08:11:39 GMT)` | `[]` / `None` |

Active (non-terminated) instances remaining in `ap-south-1` are only the two pre-existing unrelated instances (`i-0248820d4d81a7316`, `i-0dde873f4e6b244a7`) in `vpc-067c82112084129a7` using `sg-03f226a76857920c3` (`launch-wizard-1`) with no IAM instance profile.

---

## 2. Remaining Resources from Latest Ubuntu Deployment (`bb65cf13-6a14-4d35-ab00-aea358f31b7c`)

| Resource | Type | Live AWS State |
|---|---|---|
| `sg-06a648afc0535bf27` (`ubuntu-testing-sg`) | Security Group | **EXISTS** in `vpc-0d7185276e8dfb35c` |
| `sg-06a05e17448526dd6` (`app-server-sg-bb65cf13`) | Security Group | **EXISTS** in `vpc-0d7185276e8dfb35c` |
| `app-server-role-bb65cf13` | IAM Role | **EXISTS** (`arn:aws:iam::082229155432:role/app-server-role-bb65cf13`) |
| `app-server-profile-bb65cf13` | IAM Instance Profile | **EXISTS** (`arn:aws:iam::082229155432:instance-profile/app-server-profile-bb65cf13`) |
| `vol-00b78c993c31e9d93` | EBS Volume | **DELETED** (`InvalidVolume.NotFound`) |

---

## 3. EBS Volume State & Billability

- `ec2:DescribeVolumes(VolumeIds=["vol-00b78c993c31e9d93"])` returned:
  `InvalidVolume.NotFound: The volume 'vol-00b78c993c31e9d93' does not exist.`
- Because `DeleteOnTermination=True` was configured on `/dev/sda1` at launch, AWS automatically deleted `vol-00b78c993c31e9d93` when `i-0f3f32151b3c66516` terminated.
- **Billable:** **No** — the volume no longer exists.

---

## 4. IAM Role, Instance Profile & Security Group Dependencies

- **IAM Instance Profile (`app-server-profile-bb65cf13`):** Linked only to `app-server-role-bb65cf13`.
- **IAM Role (`app-server-role-bb65cf13`):**
  - Attached managed policy: `arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore`
  - Inline policies: `[]` (none)
  - Associated instance profiles: `["app-server-profile-bb65cf13"]`
- **Security Groups (`sg-06a648afc0535bf27`, `sg-06a05e17448526dd6`):**
  - `ec2:DescribeNetworkInterfaces` filter on both group IDs returned **`[]`** (zero ENIs attached).
- **Attached to any remaining instances?** **No.** Neither the IAM instance profile nor either Security Group is attached to any active EC2 instance or ENI in `ap-south-1`.

---

## 5. Safe Candidates for Cleanup (`bb65cf13-6a14-4d35-ab00-aea358f31b7c`)

All four remaining resources from `bb65cf13-6a14-4d35-ab00-aea358f31b7c` are unattached and safe to clean up (in reverse dependency order):

1. `sg-06a648afc0535bf27` (`ubuntu-testing-sg`)
2. `sg-06a05e17448526dd6` (`app-server-sg-bb65cf13`)
3. `app-server-profile-bb65cf13` (remove role `app-server-role-bb65cf13`, then delete profile)
4. `app-server-role-bb65cf13` (detach `AmazonSSMManagedInstanceCore`, then delete role)

*(Note: `i-0f3f32151b3c66516` and `vol-00b78c993c31e9d93` are already terminated/deleted.)*

---

## 6. Verification That Stage 1 VPC & Networking Will NOT Be Deleted

Confirmed in [`services/deployment_service.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/deployment_service.py#L560-L633) and SQLite:

- `DeploymentService.cleanup_deployment(deployment_id, approved=True)` **only** targets IDs in `record.aws_resource_ids` for that specific `deployment_id`.
- For `bb65cf13-6a14-4d35-ab00-aea358f31b7c`, `aws_resource_ids` is strictly:
  `["sg-06a648afc0535bf27", "app-server-role-bb65cf13", "app-server-profile-bb65cf13", "sg-06a05e17448526dd6", "i-0f3f32151b3c66516"]`.
- Stage 1 networking IDs (`vpc-0d7185276e8dfb35c`, `subnet-0429a10a0483ca837`, `subnet-029d51cfb5f292245`, `rtb-0ea0a05c43df6c920`, `igw-08b7cad4990bca135`) are **not** in `bb65cf13`'s `aws_resource_ids`.
- Live AWS checks confirm `vpc-0d7185276e8dfb35c` (`available`), both subnets (`available`), `igw-08b7cad4990bca135` (`available`), and `rtb-0ea0a05c43df6c920` (`associated`) remain intact.

---

## 7. Application Cleanup Workflow Assessment

Inspected [`services/deployment_service.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/deployment_service.py#L560-L633) and [`services/boto3_service_handlers.py`](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/boto3_service_handlers.py#L774-L953):

- **Approval Gate:** `cleanup_deployment()` enforces `approved=True` and validates AWS account ID parity before deleting anything.
- **Reverse Dependency Ordering:** `CLEANUP_ORDER` runs `ec2_instance` → `security_group` → `iam_instance_profile` → `iam_role`, which cleanly handles unlinking `app-server-role-bb65cf13` from `app-server-profile-bb65cf13`, detaching `AmazonSSMManagedInstanceCore`, and deleting both orphaned Security Groups.
- **Terminated Instance Handling:**
  - While `i-0f3f32151b3c66516` is still visible in AWS `terminated` state, `ec2.terminate_instances()` + `instance_terminated` waiter succeed idempotently.
  - **Non-blocking edge case observed in code:** `cleanup_resources()` catches `ClientError` per resource and continues the loop (so orphaned SGs and IAM resources are still deleted), **but** it does not treat `InvalidInstanceID.NotFound` / `InvalidGroup.NotFound` / `NoSuchEntity` as idempotent success — if `i-0f3f32151b3c66516` ages out of EC2 before cleanup runs, that single step will report `FAILED` and overall status will be `PARTIAL_CLEANUP` even though all remaining resources are cleaned up.
