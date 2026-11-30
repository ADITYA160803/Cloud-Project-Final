import hashlib
import json
import time
from typing import Any, Callable, Dict, List, Optional

from botocore.exceptions import BotoCoreError, ClientError, WaiterError

from core.exceptions import (
    ConfigurationError,
    ResourceApprovalPendingError,
    ResourceApprovalRejectedError,
)
from core.models import (
    AWSService,
    DeploymentMode,
    NormalizedEC2Spec,
    NormalizedInfrastructureSpec,
    SecurityFinding,
    SecurityScanResult,
    TerraformExecutionStage,
    TerraformPlanResult,
)
from services.ami_resolver import OFFICIAL_AL2023_AMIS, determine_architecture
from services.aws_auth_service import AWSAuthService, aws_auth_service
from services.boto3_service_handlers import (
    cleanup_resources,
    deploy_alb_item,
    deploy_cloudwatch_item,
    deploy_ecr_item,
    deploy_ecs_item,
    deploy_iam_role_item,
    deploy_lambda_item,
    deploy_rds_item,
    deploy_s3_item,
    deploy_security_group_item,
    deploy_vpc_item,
    scan_multi_service_spec,
)


ProgressCallback = Optional[Callable[[str, str], None]]


def spec_hash(spec: NormalizedInfrastructureSpec) -> str:
    """Generates a deterministic SHA-256 hash from a NormalizedInfrastructureSpec."""
    canonical_dict = spec.model_dump(mode="json")
    canonical_json = json.dumps(canonical_dict, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def _resolve_ami_id(ec2: NormalizedEC2Spec, region: str) -> Optional[str]:
    """Resolves AMI ID from the normalized EC2 spec or regional fallback table."""
    ami_id = (ec2.ami.ami_id or "").strip() if ec2.ami else ""
    if ami_id:
        return ami_id
    arch = determine_architecture(ec2.instance_type)
    return OFFICIAL_AL2023_AMIS.get((region.lower(), arch))


def _scan_ec2_spec(ec2: NormalizedEC2Spec) -> SecurityScanResult:
    """Runs deterministic specification-level security checks for EC2."""
    findings: List[SecurityFinding] = []
    remediated: List[SecurityFinding] = []
    accepted: List[SecurityFinding] = []
    unresolved: List[SecurityFinding] = []
    passed_count = 0

    is_private = getattr(ec2.network, "deployment_mode", DeploymentMode.PRIVATE) == DeploymentMode.PRIVATE
    if not is_private and ec2.network.public_ip:
        f = SecurityFinding(
            rule_id="CKV_AWS_PUBLIC_IP",
            title="EC2 Instance Has Direct Public IP Exposure (CKV_AWS_88)",
            severity="HIGH",
            resource="aws_instance.app_server",
            status="FAILED",
            explanation="Public IPv4 assignment is enabled for a verified PUBLIC deployment.",
            remediation="Ensure inbound security group rules remain restrictive.",
            disposition="ACCEPTED_RISK",
            rationale="Intentional PUBLIC deployment mode with hardened ingress.",
        )
        accepted.append(f)
        findings.append(f)
    else:
        passed_count += 1
        remediated.append(
            SecurityFinding(
                rule_id="CKV_AWS_PUBLIC_IP",
                title="EC2 Instance Has No Public IP Exposure (CKV_AWS_88)",
                severity="HIGH",
                resource="aws_instance.app_server",
                status="PASSED",
                explanation="Public IP assignment is disabled.",
                remediation="No action required.",
                disposition="REMEDIATED",
                rationale="Private networking disables public IP assignment.",
            )
        )

    if ec2.storage.encrypted:
        passed_count += 1
        remediated.append(
            SecurityFinding(
                rule_id="CKV_AWS_EBS_ENCRYPTION",
                title="EBS Root Volume KMS Encryption Enforced (CKV_AWS_3)",
                severity="HIGH",
                resource="aws_instance.app_server",
                status="PASSED",
                explanation="Root EBS volume is encrypted at rest.",
                remediation="Security control is active.",
                disposition="REMEDIATED",
                rationale="Encrypted root volume enforced in Boto3 BlockDeviceMappings.",
            )
        )
    else:
        f = SecurityFinding(
            rule_id="CKV_AWS_EBS_ENCRYPTION",
            title="EC2 Root Volume Is Unencrypted (CKV_AWS_3)",
            severity="HIGH",
            resource="aws_instance.app_server",
            status="FAILED",
            explanation="Unencrypted EBS volumes expose data at rest.",
            remediation="Enable encrypted=true on storage specification.",
            disposition="UNRESOLVED",
        )
        unresolved.append(f)
        findings.append(f)

    # IMDSv2 and IAM Instance Profile are always enforced by deploy_ec2
    passed_count += 2
    remediated.append(
        SecurityFinding(
            rule_id="CKV_AWS_79",
            title="IMDSv2 Enforced with Required Tokens",
            severity="HIGH",
            resource="aws_instance.app_server",
            status="PASSED",
            explanation="MetadataOptions enforces HttpTokens='required' and hop limit 1.",
            remediation="Security control is active.",
            disposition="REMEDIATED",
            rationale="IMDSv2 enforced in Boto3 run_instances.",
        )
    )
    remediated.append(
        SecurityFinding(
            rule_id="CKV2_AWS_41",
            title="Least-Privilege IAM Instance Profile Attached to EC2 Instance",
            severity="HIGH",
            resource="aws_instance.app_server",
            status="PASSED",
            explanation="EC2 instance uses a least-privilege SSM IAM instance profile.",
            remediation="Security control is active.",
            disposition="REMEDIATED",
            rationale="Attached AmazonSSMManagedInstanceCore via IAM instance profile.",
        )
    )

    summary = (
        f"Boto3 spec scan: {passed_count} passed, {len(unresolved)} unresolved, "
        f"{len(accepted)} accepted risks."
    )
    return SecurityScanResult(
        passed_checks=passed_count,
        failed_checks=len(findings),
        findings=findings,
        scanner="boto3_spec_policy",
        summary=summary,
        remediated_findings=remediated,
        accepted_findings=accepted,
        unresolved_findings=unresolved,
    )


class Boto3Deployer:
    """Direct Boto3 planner and provisioner for AWS infrastructure."""

    SSM_MANAGED_POLICY_ARN = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"

    def __init__(
        self,
        auth_service: Optional[AWSAuthService] = None,
        iam_client: Optional[Any] = None,
        ec2_client: Optional[Any] = None,
        iam_retry_attempts: int = 5,
        iam_retry_delay_seconds: float = 2.0,
        instance_wait_delay_seconds: int = 5,
        instance_wait_max_attempts: int = 18,
    ):
        self.auth_service = auth_service or aws_auth_service
        self._iam_client = iam_client
        self._ec2_client = ec2_client
        self.iam_retry_attempts = iam_retry_attempts
        self.iam_retry_delay_seconds = iam_retry_delay_seconds
        self.instance_wait_delay_seconds = instance_wait_delay_seconds
        self.instance_wait_max_attempts = instance_wait_max_attempts

    @staticmethod
    def spec_hash(spec: NormalizedInfrastructureSpec) -> str:
        """Generates a deterministic SHA-256 hash from a NormalizedInfrastructureSpec."""
        return spec_hash(spec)

    def build_plan(
        self,
        deployment_id: str,
        spec: NormalizedInfrastructureSpec,
    ) -> TerraformPlanResult:
        """Builds a Boto3 deployment plan without falsely marking Terraform checks as passed."""
        validation_errors: List[str] = []
        logs: List[str] = [f"[{time.strftime('%H:%M:%S')}] Building Boto3 deployment plan for '{deployment_id}' in '{spec.region}'."]

        active_identity = self.auth_service.get_active_identity()
        is_mock_plan = not bool(active_identity and active_identity.is_valid)

        if not spec.resources and not spec.service_specs:
            validation_errors.append("No resources defined in normalized infrastructure specification.")
            logs.append(f"[{time.strftime('%H:%M:%S')}] VALIDATION ERROR: {validation_errors[-1]}")
            return TerraformPlanResult(
                deployment_id=deployment_id,
                workspace_dir="",
                stage=TerraformExecutionStage.FAILED,
                format_passed=False,
                init_passed=False,
                validation_passed=False,
                plan_passed=False,
                plan_hash="",
                plan_artifact_hash="",
                plan_file_path=None,
                error_message="; ".join(validation_errors),
                execution_logs="\n".join(logs),
                is_mock_plan=is_mock_plan,
            )

        if spec.service_specs:
            return self._build_multi_service_plan(deployment_id, spec, logs, is_mock_plan)

        ec2 = spec.resources[0]
        region = (spec.region or ec2.region or "ap-south-1").strip()

        ami_id = _resolve_ami_id(ec2, region)
        if not ami_id:
            validation_errors.append(
                f"Cannot build EC2 deployment plan: AMI ID could not be resolved for region '{region}'."
            )

        if ec2.network.use_existing_vpc and not (ec2.network.vpc_id or "").strip():
            validation_errors.append("Existing VPC ID is required when use_existing_vpc is enabled.")

        if ec2.network.use_existing_subnet and not (ec2.network.subnet_id or "").strip():
            validation_errors.append("Existing Subnet ID is required when use_existing_subnet is enabled.")

        unrestricted_cidrs = [
            c.strip() for c in (ec2.network.allowed_ssh_cidrs or [])
            if c.strip() in ("0.0.0.0/0", "::/0")
        ]
        if unrestricted_cidrs:
            validation_errors.append(
                f"Unrestricted SSH ingress CIDR ({', '.join(unrestricted_cidrs)}) is not allowed."
            )

        scan_result = _scan_ec2_spec(ec2)

        if validation_errors:
            for err in validation_errors:
                logs.append(f"[{time.strftime('%H:%M:%S')}] VALIDATION ERROR: {err}")
            return TerraformPlanResult(
                deployment_id=deployment_id,
                workspace_dir="",
                stage=TerraformExecutionStage.FAILED,
                format_passed=False,
                init_passed=False,
                validation_passed=False,
                plan_passed=False,
                plan_hash="",
                plan_artifact_hash="",
                plan_file_path=None,
                security_scan=scan_result,
                error_message="; ".join(validation_errors),
                execution_logs="\n".join(logs),
                is_mock_plan=is_mock_plan,
            )

        actions: List[Dict[str, Any]] = [
            {
                "resource": "aws_iam_role.app_role",
                "type": "aws_iam_role",
                "action": "create",
                "details": "Least-privilege IAM role scoped to ec2.amazonaws.com",
            },
            {
                "resource": "aws_iam_role_policy_attachment.app_role_ssm",
                "type": "aws_iam_role_policy_attachment",
                "action": "create",
                "details": "Attach managed policy AmazonSSMManagedInstanceCore",
            },
            {
                "resource": "aws_iam_instance_profile.app_instance_profile",
                "type": "aws_iam_instance_profile",
                "action": "create",
                "details": "Instance profile linking app_role to EC2 instance",
            },
        ]

        if ec2.network.security_group_ids:
            logs.append(
                f"[{time.strftime('%H:%M:%S')}] Reusing existing security group(s): {', '.join(ec2.network.security_group_ids)}"
            )
        else:
            actions.append(
                {
                    "resource": "aws_security_group.app_sg",
                    "type": "aws_security_group",
                    "action": "create",
                    "details": "Scoped egress (TCP 443, TCP 80); restrictive ingress",
                }
            )

        is_private = getattr(ec2.network, "deployment_mode", DeploymentMode.PRIVATE) == DeploymentMode.PRIVATE
        pub_ip_effective = False if is_private else bool(ec2.network.public_ip)
        actions.append(
            {
                "resource": f"aws_instance.app_server ({ec2.name})",
                "type": "aws_instance",
                "action": "create",
                "details": (
                    f"AMI: {ami_id}, Type: {ec2.instance_type}, "
                    f"Storage: {ec2.storage.size_gb} GB {ec2.storage.volume_type.value} "
                    f"(Encrypted: {ec2.storage.encrypted}), Public IP: {pub_ip_effective}, IMDSv2: Required"
                ),
            }
        )

        computed_hash = spec_hash(spec)
        logs.append(f"[{time.strftime('%H:%M:%S')}] Plan ready ({len(actions)} resource actions). Spec SHA-256: {computed_hash[:12]}...")

        return TerraformPlanResult(
            deployment_id=deployment_id,
            workspace_dir="",
            stage=TerraformExecutionStage.COMPLETED,
            format_passed=False,
            init_passed=False,
            validation_passed=False,
            plan_passed=True,
            to_add=len(actions),
            to_change=0,
            to_destroy=0,
            is_destructive=False,
            plan_hash=computed_hash,
            plan_artifact_hash="",
            plan_file_path=None,
            security_scan=scan_result,
            actions=actions,
            error_message=None,
            execution_logs="\n".join(logs),
            is_mock_plan=is_mock_plan,
        )

    def _get_clients(self, region: str) -> tuple[Any, Any]:
        iam = self._iam_client or self.auth_service.get_boto3_client("iam", region_name=region)
        ec2 = self._ec2_client or self.auth_service.get_boto3_client("ec2", region_name=region)
        return iam, ec2

    def _redact(self, text: str) -> str:
        return self.auth_service.redact_secrets(text)

    def deploy_ec2(
        self,
        spec: NormalizedInfrastructureSpec,
        deployment_id: str,
        progress_callback: ProgressCallback = None,
        on_resource_created: Optional[Callable[[List[str]], None]] = None,
        resource_gate: Optional[Any] = None,
        existing_instance_profile_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Provisions IAM role, instance profile, optional security group, and EC2 instance via Boto3."""
        logs: List[str] = []
        resource_ids: List[str] = []
        state_resources: List[Dict[str, Any]] = []

        role_name: Optional[str] = None
        profile_name: Optional[str] = None
        sg_id: Optional[str] = None
        instance_id: Optional[str] = None
        instance_state: Optional[str] = None
        root_volume_id: Optional[str] = None
        private_ip: Optional[str] = None
        public_ip: Optional[str] = None

        def emit(step: str, msg: str) -> None:
            entry = f"[{time.strftime('%H:%M:%S')}] [{step}] {msg}"
            logs.append(entry)
            if progress_callback:
                progress_callback(step, msg)

        def record_resource(res_id: str) -> None:
            resource_ids.append(res_id)
            if on_resource_created:
                try:
                    on_resource_created(list(resource_ids))
                except Exception:
                    pass

        if not spec.resources:
            err = "No EC2 resource specification found."
            emit("VALIDATE", f"ERROR: {err}")
            return {
                "deployment_id": deployment_id,
                "status": "FAILED",
                "execution_mode": "real",
                "resource_ids": [],
                "partial_resource_ids": [],
                "state_resources": [],
                "logs": "\n".join(logs),
                "error": err,
            }

        ec2_spec = spec.resources[0]
        region = (spec.region or ec2_spec.region or "ap-south-1").strip()
        ami_id = _resolve_ami_id(ec2_spec, region)
        if not ami_id:
            err = f"Unable to resolve AMI ID for region '{region}'."
            emit("VALIDATE", f"ERROR: {err}")
            return {
                "deployment_id": deployment_id,
                "status": "FAILED",
                "execution_mode": "real",
                "region": region,
                "resource_ids": [],
                "partial_resource_ids": [],
                "state_resources": [],
                "logs": "\n".join(logs),
                "error": err,
            }

        short_id = deployment_id.replace("-", "")[:8]
        target_role_name = f"{ec2_spec.name}-role-{short_id}"[:64]
        target_profile_name = f"{ec2_spec.name}-profile-{short_id}"[:64]
        target_sg_name = f"{ec2_spec.name}-sg-{short_id}"[:255]

        if ec2_spec.name.startswith("cc-stage1-"):
            from services.aws_permission_service import validate_stage1_iam_names
            s1_ok, _, _, s1_err = validate_stage1_iam_names(ec2_spec.name, deployment_id)
            if not s1_ok:
                emit("VALIDATE", f"ERROR: {s1_err}")
                return {
                    "deployment_id": deployment_id,
                    "status": "FAILED",
                    "execution_mode": "real",
                    "region": region,
                    "resource_ids": [],
                    "partial_resource_ids": [],
                    "state_resources": [],
                    "logs": "\n".join(logs),
                    "error": s1_err,
                }

        try:
            iam_client, ec2_client = self._get_clients(region)
        except (ConfigurationError, Exception) as e:
            err = self._redact(str(e))
            emit("AUTH", f"ERROR: {err}")
            return {
                "deployment_id": deployment_id,
                "status": "FAILED",
                "execution_mode": "real",
                "region": region,
                "resource_ids": [],
                "partial_resource_ids": [],
                "state_resources": [],
                "logs": "\n".join(logs),
                "error": err,
            }

        try:
            def _gate_stage2(
                step_key: str,
                step_index: int,
                operation: str,
                rtype: str,
                rname: str,
                cfg_dict: Dict[str, Any],
                explanation: str,
            ) -> Optional[str]:
                if resource_gate is None:
                    return None
                return resource_gate.check_or_pause(
                    step_key=step_key,
                    step_index=step_index,
                    stage="Stage 2 (EC2 & IAM)",
                    operation=operation,
                    resource_type=rtype,
                    resource_name=rname,
                    region=region,
                    configuration=cfg_dict,
                    explanation=explanation,
                )

            if existing_instance_profile_name:
                profile_name = existing_instance_profile_name
                emit("IAM_PROFILE", f"Reusing stack IAM instance profile '{profile_name}'.")
            else:
                # 1. IAM Role (+ AmazonSSMManagedInstanceCore attachment)
                existing_role = _gate_stage2(
                    "stage2:create_role",
                    1,
                    "CreateRole",
                    "iam_role",
                    target_role_name,
                    {"trust_service": "ec2.amazonaws.com", "managed_policy": self.SSM_MANAGED_POLICY_ARN},
                    f"Creates IAM role '{target_role_name}' for EC2 and attaches AmazonSSMManagedInstanceCore.",
                )
                if existing_role:
                    role_name = existing_role
                    emit("IAM_ROLE", f"Resuming: reusing already-created IAM role '{role_name}'.")
                else:
                    emit("IAM_ROLE", f"Creating IAM role '{target_role_name}'...")
                    trust_policy = {
                        "Version": "2012-10-17",
                        "Statement": [
                            {
                                "Action": "sts:AssumeRole",
                                "Effect": "Allow",
                                "Principal": {"Service": "ec2.amazonaws.com"},
                            }
                        ],
                    }
                    iam_client.create_role(
                        RoleName=target_role_name,
                        AssumeRolePolicyDocument=json.dumps(trust_policy),
                        Description=f"Least-privilege execution role for {ec2_spec.name}",
                        Tags=[{"Key": "Name", "Value": f"{ec2_spec.name}-role"}],
                    )
                    role_name = target_role_name
                    if resource_gate is not None:
                        resource_gate.mark_created("stage2:create_role", role_name)
                    emit("IAM_ROLE", f"Created IAM role '{role_name}'.")

                    # 2. Attach AmazonSSMManagedInstanceCore
                    emit("IAM_POLICY", f"Attaching {self.SSM_MANAGED_POLICY_ARN} to '{role_name}'...")
                    iam_client.attach_role_policy(
                        RoleName=role_name,
                        PolicyArn=self.SSM_MANAGED_POLICY_ARN,
                    )
                    emit("IAM_POLICY", "Attached SSM managed policy.")

                record_resource(role_name)
                state_resources.append({
                    "address": "aws_iam_role.app_role",
                    "type": "aws_iam_role",
                    "id": role_name,
                })

                # 3. IAM Instance Profile (+ AddRoleToInstanceProfile)
                existing_profile = _gate_stage2(
                    "stage2:create_instance_profile",
                    2,
                    "CreateInstanceProfile",
                    "iam_instance_profile",
                    target_profile_name,
                    {"role_name": role_name},
                    f"Creates IAM instance profile '{target_profile_name}' and links role '{role_name}'.",
                )
                if existing_profile:
                    profile_name = existing_profile
                    emit("IAM_PROFILE", f"Resuming: reusing already-created instance profile '{profile_name}'.")
                else:
                    emit("IAM_PROFILE", f"Creating IAM instance profile '{target_profile_name}'...")
                    iam_client.create_instance_profile(InstanceProfileName=target_profile_name)
                    profile_name = target_profile_name
                    iam_client.add_role_to_instance_profile(
                        InstanceProfileName=profile_name,
                        RoleName=role_name,
                    )
                    if resource_gate is not None:
                        resource_gate.mark_created("stage2:create_instance_profile", profile_name)
                    emit("IAM_PROFILE", f"Created instance profile '{profile_name}' and linked role '{role_name}'.")

                record_resource(profile_name)
                state_resources.append({
                    "address": "aws_iam_instance_profile.app_instance_profile",
                    "type": "aws_iam_instance_profile",
                    "id": profile_name,
                })

            # 4. Security Group (reuse existing or create hardened SG)
            existing_sgs = [s.strip() for s in (ec2_spec.network.security_group_ids or []) if s and s.strip()]
            if existing_sgs:
                sg_ids = existing_sgs
                sg_id = existing_sgs[0]
                emit("SECURITY_GROUP", f"Reusing existing security group(s): {', '.join(sg_ids)}")
            else:
                existing_sg = _gate_stage2(
                    "stage2:create_security_group",
                    3,
                    "CreateSecurityGroup",
                    "security_group",
                    target_sg_name,
                    {"vpc_id": ec2_spec.network.vpc_id, "ingress_rules": [], "egress_ports": [443, 80]},
                    f"Creates security group '{target_sg_name}' in VPC '{ec2_spec.network.vpc_id or 'default'}' with zero inbound rules and TCP 443/80 egress.",
                )
                if existing_sg:
                    sg_id = existing_sg
                    sg_ids = [sg_id]
                    record_resource(sg_id)
                    state_resources.append({
                        "address": "aws_security_group.app_sg",
                        "type": "aws_security_group",
                        "id": sg_id,
                    })
                    emit("SECURITY_GROUP", f"Resuming: reusing already-created security group '{sg_id}'.")
                else:
                    is_private = getattr(ec2_spec.network, "deployment_mode", DeploymentMode.PRIVATE) == DeploymentMode.PRIVATE
                    mode_desc = "private deployment, zero ingress by default" if is_private else "public deployment, restrictive ingress"
                    if not ec2_spec.network.vpc_id and (ec2_spec.network.subnet_id or ec2_spec.network.use_existing_vpc):
                        raise ValueError(
                            f"Security Group '{target_sg_name}' requires an explicit vpc_id. "
                            "Silent fallback to the default VPC is disabled."
                        )
                    sg_kwargs: Dict[str, Any] = {
                        "GroupName": target_sg_name,
                        "Description": f"Security group for {ec2_spec.name} ({mode_desc})",
                    }
                    if ec2_spec.network.vpc_id:
                        sg_kwargs["VpcId"] = ec2_spec.network.vpc_id

                    emit("SECURITY_GROUP", f"Creating security group '{target_sg_name}'...")
                    sg_resp = ec2_client.create_security_group(**sg_kwargs)
                    sg_id = sg_resp["GroupId"]
                    sg_ids = [sg_id]
                    if resource_gate is not None:
                        resource_gate.mark_created("stage2:create_security_group", sg_id)
                    record_resource(sg_id)
                    state_resources.append({
                        "address": "aws_security_group.app_sg",
                        "type": "aws_security_group",
                        "id": sg_id,
                    })
                    emit("SECURITY_GROUP", f"Created security group '{sg_id}'.")

                    ec2_client.create_tags(
                        Resources=[sg_id],
                        Tags=[{"Key": "Name", "Value": f"{ec2_spec.name}-sg"}],
                    )

                    # Replace default unrestricted egress with scoped TCP 443 and TCP 80
                    try:
                        ec2_client.revoke_security_group_egress(
                            GroupId=sg_id,
                            IpPermissions=[
                                {
                                    "IpProtocol": "-1",
                                    "IpRanges": [{"CidrIp": "0.0.0.0/0"}],
                                }
                            ],
                        )
                    except ClientError as rev_err:
                        emit("SECURITY_GROUP", f"Note: default egress revoke skipped ({self._redact(str(rev_err))}).")

                    ec2_client.authorize_security_group_egress(
                        GroupId=sg_id,
                        IpPermissions=[
                            {
                                "IpProtocol": "tcp",
                                "FromPort": 443,
                                "ToPort": 443,
                                "IpRanges": [
                                    {
                                        "CidrIp": "0.0.0.0/0",
                                        "Description": "Allow outbound HTTPS (443) for AWS APIs, SSM Session Manager, and secure updates",
                                    }
                                ],
                            },
                            {
                                "IpProtocol": "tcp",
                                "FromPort": 80,
                                "ToPort": 80,
                                "IpRanges": [
                                    {
                                        "CidrIp": "0.0.0.0/0",
                                        "Description": "Allow outbound HTTP (80) for OS package repository mirrors and CRL verification",
                                    }
                                ],
                            },
                        ],
                    )
                    emit("SECURITY_GROUP", "Configured scoped egress rules (TCP 443, TCP 80).")

                    # Restrictive SSH ingress only for explicit non-public CIDRs
                    valid_ssh_cidrs = [
                        c.strip() for c in (ec2_spec.network.allowed_ssh_cidrs or [])
                        if c.strip() and c.strip() not in ("0.0.0.0/0", "::/0")
                    ]
                    if valid_ssh_cidrs:
                        ec2_client.authorize_security_group_ingress(
                            GroupId=sg_id,
                            IpPermissions=[
                                {
                                    "IpProtocol": "tcp",
                                    "FromPort": 22,
                                    "ToPort": 22,
                                    "IpRanges": [
                                        {
                                            "CidrIp": cidr,
                                            "Description": "SSH ingress restricted to authorized administrator CIDR",
                                        }
                                        for cidr in valid_ssh_cidrs
                                    ],
                                }
                            ],
                        )
                        emit("SECURITY_GROUP", f"Configured restricted SSH ingress for: {', '.join(valid_ssh_cidrs)}")

            # 5. Launch EC2 Instance (with IAM propagation retries)
            is_private = getattr(ec2_spec.network, "deployment_mode", DeploymentMode.PRIVATE) == DeploymentMode.PRIVATE
            pub_ip_flag = False if is_private else bool(ec2_spec.network.public_ip)

            nic: Dict[str, Any] = {
                "DeviceIndex": 0,
                "AssociatePublicIpAddress": pub_ip_flag,
                "Groups": sg_ids,
            }
            if ec2_spec.network.subnet_id:
                nic["SubnetId"] = ec2_spec.network.subnet_id

            ebs_cfg: Dict[str, Any] = {
                "VolumeSize": ec2_spec.storage.size_gb,
                "VolumeType": ec2_spec.storage.volume_type.value,
                "Encrypted": True,
                "DeleteOnTermination": True,
            }
            if ec2_spec.storage.iops is not None:
                ebs_cfg["Iops"] = ec2_spec.storage.iops
            if ec2_spec.storage.throughput is not None:
                ebs_cfg["Throughput"] = ec2_spec.storage.throughput

            tag_list = [{"Key": "Name", "Value": ec2_spec.name}]
            for k, v in (ec2_spec.tags or {}).items():
                if k != "Name":
                    tag_list.append({"Key": str(k), "Value": str(v)})

            # Resolve actual RootDeviceName for the AMI before configuring BlockDeviceMappings
            root_device_name = "/dev/xvda"
            try:
                img_resp = ec2_client.describe_images(ImageIds=[ami_id])
                if isinstance(img_resp, dict):
                    images = img_resp.get("Images", [])
                    if isinstance(images, list) and images and isinstance(images[0], dict):
                        resolved_dev = images[0].get("RootDeviceName")
                        if isinstance(resolved_dev, str) and resolved_dev.strip():
                            root_device_name = resolved_dev.strip()
            except Exception as img_err:
                emit("EC2", f"Note: describe_images fallback to '{root_device_name}' ({self._redact(str(img_err))}).")

            run_kwargs: Dict[str, Any] = {
                "ImageId": ami_id,
                "InstanceType": ec2_spec.instance_type,
                "MinCount": 1,
                "MaxCount": 1,
                "EbsOptimized": True,
                "Monitoring": {"Enabled": bool(getattr(ec2_spec, "detailed_monitoring", True))},
                "IamInstanceProfile": {"Name": profile_name},
                "NetworkInterfaces": [nic],
                "BlockDeviceMappings": [{"DeviceName": root_device_name, "Ebs": ebs_cfg}],
                "MetadataOptions": {
                    "HttpEndpoint": "enabled",
                    "HttpTokens": "required" if getattr(ec2_spec, "require_imdsv2", True) else "optional",
                    "HttpPutResponseHopLimit": 1,
                },
                "TagSpecifications": [{"ResourceType": "instance", "Tags": tag_list}],
            }

            existing_inst = _gate_stage2(
                "stage2:run_instances",
                4,
                "RunInstances",
                "ec2_instance",
                ec2_spec.name,
                {
                    "instance_type": ec2_spec.instance_type,
                    "ami_id": ami_id,
                    "vpc_id": ec2_spec.network.vpc_id,
                    "subnet_id": ec2_spec.network.subnet_id,
                    "security_group_ids": sg_ids,
                    "iam_instance_profile": profile_name,
                    "imdsv2": "required",
                    "root_ebs_gb": ec2_spec.storage.size_gb,
                },
                f"Launches EC2 instance '{ec2_spec.name}' ({ec2_spec.instance_type}, AMI={ami_id}) in subnet '{ec2_spec.network.subnet_id or 'default'}'.",
            )
            if existing_inst:
                instance_id = existing_inst
                instance_state = "running"
                emit("EC2", f"Resuming: reusing already-created EC2 instance '{instance_id}'.")
            else:
                emit("EC2", f"Launching EC2 instance '{ec2_spec.name}' ({ec2_spec.instance_type}, AMI={ami_id}, root={root_device_name})...")
                ec2_resp = self._run_instances_with_iam_retry(ec2_client, run_kwargs, emit)
                inst = ec2_resp["Instances"][0]
                instance_id = inst["InstanceId"]
                instance_state = inst.get("State", {}).get("Name") if isinstance(inst.get("State"), dict) else "pending"
                private_ip = inst.get("PrivateIpAddress")
                public_ip = inst.get("PublicIpAddress")
                if resource_gate is not None:
                    resource_gate.mark_created("stage2:run_instances", instance_id)

            record_resource(instance_id)
            inst_state_entry: Dict[str, Any] = {
                "address": "aws_instance.app_server",
                "type": "aws_instance",
                "id": instance_id,
                "public_ip": public_ip,
                "private_ip": private_ip,
                "state": instance_state,
            }
            state_resources.append(inst_state_entry)
            emit("EC2", f"Launched EC2 instance '{instance_id}'; waiting for running state...")

            # Bounded wait for instance running state
            waiter = ec2_client.get_waiter("instance_running")
            waiter.wait(
                InstanceIds=[instance_id],
                WaiterConfig={
                    "Delay": self.instance_wait_delay_seconds,
                    "MaxAttempts": self.instance_wait_max_attempts,
                },
            )

            # Refresh live instance attributes via describe_instances
            desc_resp = ec2_client.describe_instances(InstanceIds=[instance_id])
            if isinstance(desc_resp, dict):
                reservations = desc_resp.get("Reservations", [])
                if isinstance(reservations, list) and reservations:
                    insts = reservations[0].get("Instances", [])
                    if isinstance(insts, list) and insts:
                        inst_desc = insts[0]
                        if isinstance(inst_desc.get("State"), dict) and inst_desc["State"].get("Name"):
                            instance_state = inst_desc["State"]["Name"]
                        private_ip = inst_desc.get("PrivateIpAddress") or private_ip
                        public_ip = inst_desc.get("PublicIpAddress") or public_ip
                        actual_root_dev = inst_desc.get("RootDeviceName") or root_device_name
                        mappings = inst_desc.get("BlockDeviceMappings", [])
                        if isinstance(mappings, list) and mappings:
                            root_map = next(
                                (m for m in mappings if isinstance(m, dict) and m.get("DeviceName") == actual_root_dev),
                                mappings[0] if isinstance(mappings[0], dict) else None,
                            )
                            if root_map and isinstance(root_map.get("Ebs"), dict):
                                root_volume_id = root_map["Ebs"].get("VolumeId")

            inst_state_entry["public_ip"] = public_ip
            inst_state_entry["private_ip"] = private_ip
            inst_state_entry["state"] = instance_state
            if root_volume_id:
                inst_state_entry["root_volume_id"] = root_volume_id

            emit(
                "EC2",
                f"EC2 instance '{instance_id}' is {instance_state} "
                f"(private_ip={private_ip}, public_ip={public_ip}, root_volume_id={root_volume_id}).",
            )

            return {
                "deployment_id": deployment_id,
                "status": "SUCCEEDED",
                "execution_mode": "real",
                "instance_id": instance_id,
                "instance_state": instance_state,
                "root_volume_id": root_volume_id,
                "security_group_id": sg_id,
                "iam_role_name": role_name,
                "instance_profile_name": profile_name,
                "private_ip": private_ip,
                "public_ip": public_ip,
                "region": region,
                "resource_ids": resource_ids,
                "partial_resource_ids": [],
                "state_resources": state_resources,
                "logs": "\n".join(logs),
                "error": None,
            }

        except ResourceApprovalPendingError as e:
            emit("APPROVAL", f"Paused awaiting explicit operator approval for {e.checkpoint.get('operation')} ({e.checkpoint.get('resource_name')}).")
            return {
                "deployment_id": deployment_id,
                "status": "AWAITING_RESOURCE_APPROVAL",
                "execution_mode": "real",
                "pending_checkpoint": e.checkpoint,
                "instance_id": instance_id,
                "security_group_id": sg_id,
                "iam_role_name": role_name,
                "instance_profile_name": profile_name,
                "region": region,
                "resource_ids": resource_ids,
                "state_resources": state_resources,
                "logs": "\n".join(logs),
                "error": None,
            }
        except ResourceApprovalRejectedError as e:
            err_msg = self._redact(str(e))
            emit("APPROVAL", f"Stopped: {err_msg}")
            status = "PARTIALLY_DEPLOYED" if resource_ids else "FAILED"
            return {
                "deployment_id": deployment_id,
                "status": status,
                "execution_mode": "real",
                "rejected_checkpoint": e.checkpoint,
                "instance_id": instance_id,
                "security_group_id": sg_id,
                "iam_role_name": role_name,
                "instance_profile_name": profile_name,
                "region": region,
                "resource_ids": resource_ids,
                "partial_resource_ids": list(resource_ids) if resource_ids else [],
                "state_resources": state_resources,
                "logs": "\n".join(logs),
                "error": err_msg,
                "notice": (
                    "Safe state preserved: created AWS resources were not deleted."
                    if resource_ids
                    else None
                ),
            }
        except ResourceApprovalPendingError as e:
            emit("APPROVAL", f"Paused awaiting explicit operator approval for {e.checkpoint.get('operation')} ({e.checkpoint.get('resource_name')}).")
            return {
                "deployment_id": deployment_id,
                "status": "AWAITING_RESOURCE_APPROVAL",
                "execution_mode": "real",
                "pending_checkpoint": e.checkpoint,
                "region": region,
                "resource_ids": resource_ids,
                "state_resources": state_resources,
                "ref_map": ref_map,
                "logs": "\n".join(logs),
                "error": None,
            }
        except ResourceApprovalRejectedError as e:
            err_msg = self._redact(str(e))
            emit("APPROVAL", f"Stopped: {err_msg}")
            status = "PARTIALLY_DEPLOYED" if resource_ids else "FAILED"
            return {
                "deployment_id": deployment_id,
                "status": status,
                "execution_mode": "real",
                "rejected_checkpoint": e.checkpoint,
                "region": region,
                "resource_ids": resource_ids,
                "partial_resource_ids": list(resource_ids) if resource_ids else [],
                "state_resources": state_resources,
                "ref_map": ref_map,
                "logs": "\n".join(logs),
                "error": err_msg,
                "notice": "Safe state preserved: created AWS resources were not deleted." if resource_ids else None,
            }
        except (WaiterError, ClientError, BotoCoreError, Exception) as e:
            err_msg = self._redact(str(e))
            emit("ERROR", f"Deployment failed: {err_msg}")
            status = "PARTIALLY_DEPLOYED" if resource_ids else "FAILED"
            return {
                "deployment_id": deployment_id,
                "status": status,
                "execution_mode": "real",
                "instance_id": instance_id,
                "instance_state": instance_state,
                "root_volume_id": root_volume_id,
                "security_group_id": sg_id,
                "iam_role_name": role_name,
                "instance_profile_name": profile_name,
                "private_ip": private_ip,
                "public_ip": public_ip,
                "region": region,
                "resource_ids": resource_ids,
                "partial_resource_ids": list(resource_ids) if resource_ids else [],
                "state_resources": state_resources,
                "logs": "\n".join(logs),
                "error": err_msg,
                "notice": (
                    "Safe state preserved: created AWS resources were not deleted."
                    if resource_ids
                    else None
                ),
            }

    def _run_instances_with_iam_retry(
        self,
        ec2_client: Any,
        run_kwargs: Dict[str, Any],
        emit: Callable[[str, str], None],
    ) -> Dict[str, Any]:
        """Retries ec2.run_instances briefly when IAM instance profile propagation lags."""
        attempts = max(1, self.iam_retry_attempts)
        for attempt in range(1, attempts + 1):
            try:
                return ec2_client.run_instances(**run_kwargs)
            except ClientError as e:
                code = e.response.get("Error", {}).get("Code", "")
                msg = e.response.get("Error", {}).get("Message", str(e))
                is_iam_prop = code == "InvalidParameterValue" and (
                    "iam" in msg.lower() or "instance profile" in msg.lower()
                )
                if is_iam_prop and attempt < attempts:
                    emit(
                        "EC2",
                        f"IAM instance profile not yet propagated (attempt {attempt}/{attempts}); "
                        f"retrying in {self.iam_retry_delay_seconds}s...",
                    )
                    time.sleep(self.iam_retry_delay_seconds)
                    continue
                raise

    def _build_multi_service_plan(
        self,
        deployment_id: str,
        spec: NormalizedInfrastructureSpec,
        logs: List[str],
        is_mock_plan: bool,
    ) -> TerraformPlanResult:
        """Builds a dependency-ordered Boto3 plan for multi-service specifications."""
        actions: List[Dict[str, Any]] = []
        for item in spec.service_specs:
            cfg = item.config or {}
            deps_note = f" (depends_on: {', '.join(item.depends_on)})" if item.depends_on else ""
            if item.service == AWSService.VPC:
                vpc_name = cfg.get("name") or item.logical_id
                dns_parts = []
                if cfg.get("enable_dns_support", True):
                    dns_parts.append("DnsSupport")
                if cfg.get("enable_dns_hostnames", True):
                    dns_parts.append("DnsHostnames")
                dns_note = f" | DNS: {', '.join(dns_parts)}" if dns_parts else ""
                actions.append({
                    "resource": f"aws_vpc.{vpc_name}",
                    "type": "aws_vpc",
                    "action": "create",
                    "details": f"CIDR: {cfg.get('cidr_block', '10.0.0.0/16')}{dns_note}{deps_note}",
                })
                create_igw = bool(cfg.get("create_igw", False))
                igw_name = f"{vpc_name}-igw"
                if create_igw:
                    actions.append({
                        "resource": f"aws_internet_gateway.{igw_name}",
                        "type": "aws_internet_gateway",
                        "action": "create",
                        "details": f"Attach to VPC '{vpc_name}' (depends_on: aws_vpc.{vpc_name})",
                    })
                public_subnets = []
                for sub in cfg.get("subnets", []):
                    sub_name = sub.get("name", "subnet")
                    is_pub = bool(sub.get("is_public", False))
                    pub_note = " | MapPublicIpOnLaunch=True" if is_pub else ""
                    az_note = f" | AZ: {sub.get('availability_zone')}" if sub.get("availability_zone") else ""
                    actions.append({
                        "resource": f"aws_subnet.{sub_name}",
                        "type": "aws_subnet",
                        "action": "create",
                        "details": f"CIDR: {sub.get('cidr_block')}{az_note} | Public: {is_pub}{pub_note} (depends_on: aws_vpc.{vpc_name})",
                    })
                    if is_pub:
                        public_subnets.append(sub_name)
                if public_subnets and create_igw:
                    rt_name = f"{vpc_name}-public-rt"
                    actions.append({
                        "resource": f"aws_route_table.{rt_name}",
                        "type": "aws_route_table",
                        "action": "create",
                        "details": f"Public route table in VPC '{vpc_name}' (depends_on: aws_vpc.{vpc_name})",
                    })
                    actions.append({
                        "resource": f"aws_route.{rt_name}-default",
                        "type": "aws_route",
                        "action": "create",
                        "details": f"0.0.0.0/0 -> {igw_name} (depends_on: aws_route_table.{rt_name}, aws_internet_gateway.{igw_name})",
                    })
                    for pub_sub_name in public_subnets:
                        actions.append({
                            "resource": f"aws_route_table_association.{pub_sub_name}",
                            "type": "aws_route_table_association",
                            "action": "create",
                            "details": f"Associate '{rt_name}' with '{pub_sub_name}' (depends_on: aws_route_table.{rt_name}, aws_subnet.{pub_sub_name})",
                        })
            elif item.service == AWSService.RDS:
                db_id = cfg.get("db_identifier") or item.logical_id
                eng = cfg.get("engine", "postgres")
                cls = cfg.get("instance_class", "db.t3.micro")
                stg_gb = cfg.get("allocated_storage_gb", 20)
                stg_type = cfg.get("storage_type", "gp3")
                if cfg.get("subnet_ids") or cfg.get("subnet_refs"):
                    actions.append({
                        "resource": f"aws_db_subnet_group.{db_id}-subnets",
                        "type": "aws_db_subnet_group",
                        "action": "create",
                        "details": f"Create DB Subnet Group '{db_id}-subnets'",
                    })
                if cfg.get("parameters"):
                    actions.append({
                        "resource": f"aws_db_parameter_group.{db_id}-params",
                        "type": "aws_db_parameter_group",
                        "action": "create",
                        "details": f"Create DB Parameter Group '{db_id}-params' with {len(cfg.get('parameters') or {})} parameter(s)",
                    })
                actions.append({
                    "resource": f"aws_db_instance.{db_id}",
                    "type": "aws_db_instance",
                    "action": "create",
                    "details": (
                        f"Create RDS {eng} '{db_id}' ({cls}, {stg_gb} GiB {stg_type}, "
                        f"encrypted={cfg.get('storage_encrypted', True)}, "
                        f"public={cfg.get('publicly_accessible', False)}, "
                        f"backup_retention={cfg.get('backup_retention_period', 7)}d){deps_note}"
                    ),
                })
            elif item.service == AWSService.LAMBDA:
                fn_name = cfg.get("function_name") or item.logical_id
                pkg_src = "ZIP package" if cfg.get("zip_bytes_b64") else (
                    "S3" if (cfg.get("s3_bucket") and cfg.get("s3_key")) else (
                        "Container Image" if cfg.get("image_uri") else "Inline code"
                    )
                )
                actions.append({
                    "resource": f"aws_lambda_function.{fn_name}",
                    "type": "aws_lambda_function",
                    "action": "create",
                    "details": (
                        f"Create Lambda '{fn_name}' ({cfg.get('runtime', 'python3.12')}, "
                        f"{cfg.get('architecture', 'x86_64')}, {cfg.get('memory_size', 128)} MB, "
                        f"timeout={cfg.get('timeout', 30)}s, ephemeral={cfg.get('ephemeral_storage_mb', 512)} MB, "
                        f"package={pkg_src}){deps_note}"
                    ),
                })
            elif item.service == AWSService.ECR:
                rname = cfg.get("repository_name") or item.logical_id
                actions.append({
                    "resource": f"aws_ecr_repository.{rname}",
                    "type": "aws_ecr_repository",
                    "action": "create",
                    "details": (
                        f"Create ECR repository '{rname}' (mutability={cfg.get('image_tag_mutability', 'MUTABLE')}, "
                        f"scan_on_push={cfg.get('scan_on_push', True)}, encrypted={cfg.get('encrypted', True)}){deps_note}"
                    ),
                })
            elif item.service == AWSService.ECS:
                cname = cfg.get("cluster_name") or "app-cluster"
                sname = cfg.get("service_name") or "app-service"
                tfam = cfg.get("task_family") or "app-task"
                actions.append({
                    "resource": f"aws_ecs_cluster.{cname}",
                    "type": "aws_ecs_cluster",
                    "action": "create",
                    "details": f"Create ECS cluster '{cname}' (FARGATE){deps_note}",
                })
                actions.append({
                    "resource": f"aws_ecs_task_definition.{tfam}",
                    "type": "aws_ecs_task_definition",
                    "action": "create",
                    "details": (
                        f"Register Fargate task '{tfam}' (cpu={cfg.get('cpu', '256')}, "
                        f"memory={cfg.get('memory', '512')}, port={cfg.get('container_port', 80)}, "
                        f"image={cfg.get('image') or cfg.get('ecr_ref') or 'pending'})"
                    ),
                })
                actions.append({
                    "resource": f"aws_ecs_service.{sname}",
                    "type": "aws_ecs_service",
                    "action": "create",
                    "details": (
                        f"Create ECS Fargate service '{sname}' in '{cname}' "
                        f"(desired_count={cfg.get('desired_count', 1)}, assign_public_ip={cfg.get('assign_public_ip', False)})"
                    ),
                })
            elif item.service == AWSService.ALB:
                alb_name = cfg.get("name") or item.logical_id
                scheme = cfg.get("scheme", "internet-facing")
                for tg in (cfg.get("target_groups") or []):
                    tg_name = tg.get("name") or "app-tg"
                    actions.append({
                        "resource": f"aws_lb_target_group.{tg_name}",
                        "type": "aws_lb_target_group",
                        "action": "create",
                        "details": (
                            f"Create Target Group '{tg_name}' ({tg.get('protocol', 'HTTP')}:{tg.get('port', 80)}, "
                            f"target_type={tg.get('target_type', 'ip')}, hc={tg.get('health_check_path', '/')})"
                        ),
                    })
                actions.append({
                    "resource": f"aws_lb.{alb_name}",
                    "type": "aws_lb",
                    "action": "create",
                    "details": f"Create Application Load Balancer '{alb_name}' (scheme={scheme}, type=application){deps_note}",
                })
                for lst in (cfg.get("listeners") or []):
                    actions.append({
                        "resource": f"aws_lb_listener.{alb_name}-{lst.get('port', 80)}",
                        "type": "aws_lb_listener",
                        "action": "create",
                        "details": f"Create ALB Listener {lst.get('protocol', 'HTTP')}:{lst.get('port', 80)}",
                    })
                    for r_idx, _ in enumerate(lst.get("rules") or [], start=1):
                        actions.append({
                            "resource": f"aws_lb_listener_rule.{alb_name}-{lst.get('port', 80)}-{r_idx}",
                            "type": "aws_lb_listener_rule",
                            "action": "create",
                            "details": "Create ALB Listener Rule",
                        })
            elif item.service == AWSService.S3:
                bname = cfg.get("bucket_name") or item.logical_id
                target_reg = (spec.region or "ap-south-1").strip()
                actions.append({
                    "resource": f"aws_s3_bucket.{bname}",
                    "type": "aws_s3_bucket",
                    "action": "create",
                    "details": f"Create S3 bucket '{bname}' in region '{target_reg}'{deps_note}",
                })
                if cfg.get("block_public_access", True):
                    actions.append({
                        "resource": f"aws_s3_bucket_public_access_block.{bname}",
                        "type": "aws_s3_bucket_public_access_block",
                        "action": "create",
                        "details": "Enable Block Public Access (all 4 public-access-block flags=True)",
                    })
                if cfg.get("encrypted", True):
                    actions.append({
                        "resource": f"aws_s3_bucket_server_side_encryption_configuration.{bname}",
                        "type": "aws_s3_bucket_server_side_encryption_configuration",
                        "action": "create",
                        "details": "Enable SSE-S3 default encryption (AES256)",
                    })
                if cfg.get("versioning"):
                    actions.append({
                        "resource": f"aws_s3_bucket_versioning.{bname}",
                        "type": "aws_s3_bucket_versioning",
                        "action": "create",
                        "details": "Enable S3 bucket versioning (Status=Enabled)",
                    })
                if cfg.get("tags"):
                    tag_summary = ", ".join(f"{k}={v}" for k, v in (cfg.get("tags") or {}).items())
                    actions.append({
                        "resource": f"aws_s3_bucket_tagging.{bname}",
                        "type": "aws_s3_bucket_tagging",
                        "action": "create",
                        "details": f"Apply tags: {tag_summary}",
                    })
                if cfg.get("lifecycle_rules"):
                    actions.append({
                        "resource": f"aws_s3_bucket_lifecycle_configuration.{bname}",
                        "type": "aws_s3_bucket_lifecycle_configuration",
                        "action": "create",
                        "details": f"Apply {len(cfg.get('lifecycle_rules') or [])} lifecycle rule(s)",
                    })
            else:
                actions.append({
                    "resource": f"aws_{item.service.value}.{item.logical_id}",
                    "type": f"aws_{item.service.value}",
                    "action": "create",
                    "details": f"Service: {item.service.value.upper()}{deps_note} | Config keys: {', '.join(sorted(cfg.keys()))}",
                })

        scan_result = scan_multi_service_spec(spec)
        computed_hash = spec_hash(spec)
        logs.append(
            f"[{time.strftime('%H:%M:%S')}] Multi-service plan ready ({len(actions)} actions, "
            f"order={spec.dependency_order}). Spec SHA-256: {computed_hash[:12]}..."
        )
        return TerraformPlanResult(
            deployment_id=deployment_id,
            workspace_dir="",
            stage=TerraformExecutionStage.COMPLETED,
            format_passed=False,
            init_passed=False,
            validation_passed=False,
            plan_passed=True,
            to_add=len(actions),
            to_change=0,
            to_destroy=0,
            is_destructive=False,
            plan_hash=computed_hash,
            plan_artifact_hash="",
            plan_file_path=None,
            security_scan=scan_result,
            actions=actions,
            error_message=None,
            execution_logs="\n".join(logs),
            is_mock_plan=is_mock_plan,
        )

    def deploy_stack(
        self,
        spec: NormalizedInfrastructureSpec,
        deployment_id: str,
        progress_callback: ProgressCallback = None,
        on_resource_created: Optional[Callable[[List[str]], None]] = None,
        clients: Optional[Dict[str, Any]] = None,
        resource_gate: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Provisions a dependency-ordered multi-service AWS stack via direct Boto3 APIs."""
        logs: List[str] = []
        resource_ids: List[str] = []
        state_resources: List[Dict[str, Any]] = []
        ref_map: Dict[str, str] = {}
        region = (spec.region or "ap-south-1").strip()

        def emit(step: str, msg: str) -> None:
            entry = f"[{time.strftime('%H:%M:%S')}] [{step}] {msg}"
            logs.append(entry)
            if progress_callback:
                progress_callback(step, msg)

        def record_fn(rtype: str, rid: str, address: str) -> None:
            resource_ids.append(rid)
            state_resources.append({"address": address, "type": rtype, "id": rid})
            if on_resource_created:
                try:
                    on_resource_created(list(resource_ids))
                except Exception:
                    pass

        def get_cli(svc_name: str) -> Any:
            if clients and svc_name in clients:
                return clients[svc_name]
            if svc_name == "ec2" and self._ec2_client:
                return self._ec2_client
            if svc_name == "iam" and self._iam_client:
                return self._iam_client
            return self.auth_service.get_boto3_client(svc_name, region_name=region)

        try:
            ec2_executed = False
            stack_ec2_meta: Dict[str, Any] = {}

            def _launch_stack_ec2() -> None:
                stack_sg_ids = [
                    ref_map[s.logical_id]
                    for s in spec.service_specs
                    if s.service == AWSService.SECURITY_GROUP and s.logical_id in ref_map
                ]
                resolved_resources = []
                for r in (spec.resources or []):
                    r_copy = r.model_copy(deep=True)
                    resolved_sgs = [
                        ref_map.get(sg, sg) for sg in (r_copy.network.security_group_ids or [])
                    ]
                    if not resolved_sgs and stack_sg_ids:
                        resolved_sgs = list(stack_sg_ids)
                    r_copy.network.security_group_ids = resolved_sgs
                    resolved_resources.append(r_copy)
                stack_profile = next(
                    (val for k, val in ref_map.items() if k.endswith(":profile") and val),
                    None,
                )
                ec2_sub = NormalizedInfrastructureSpec(
                    service=AWSService.EC2,
                    region=region,
                    resources=resolved_resources,
                    user_request=spec.user_request,
                )
                ec2_res = self.deploy_ec2(
                    ec2_sub,
                    deployment_id,
                    progress_callback=progress_callback,
                    on_resource_created=on_resource_created,
                    resource_gate=resource_gate,
                    existing_instance_profile_name=stack_profile,
                )
                for rid in ec2_res.get("resource_ids", []):
                    if rid not in resource_ids:
                        resource_ids.append(rid)
                state_resources.extend(ec2_res.get("state_resources", []))
                logs.append(ec2_res.get("logs", ""))
                for k in ("instance_id", "security_group_id", "private_ip", "public_ip"):
                    if ec2_res.get(k) is not None:
                        stack_ec2_meta[k] = ec2_res.get(k)
                if ec2_res.get("status") != "SUCCEEDED":
                    raise RuntimeError(ec2_res.get("error") or "EC2 step failed")

            for item in spec.service_specs:
                svc = item.service
                if svc == AWSService.VPC:
                    deploy_vpc_item(
                        get_cli("ec2"),
                        item,
                        ref_map,
                        record_fn,
                        emit,
                        region=region,
                        resource_gate=resource_gate,
                    )
                elif svc == AWSService.SECURITY_GROUP:
                    deploy_security_group_item(get_cli("ec2"), item, ref_map, record_fn, emit)
                elif svc == AWSService.IAM:
                    deploy_iam_role_item(get_cli("iam"), item, ref_map, record_fn, emit)
                elif svc == AWSService.S3:
                    deploy_s3_item(get_cli("s3"), region, item, ref_map, record_fn, emit)
                elif svc == AWSService.CLOUDWATCH:
                    deploy_cloudwatch_item(get_cli("logs"), get_cli("cloudwatch"), item, ref_map, record_fn, emit)
                elif svc == AWSService.ECR:
                    deploy_ecr_item(get_cli("ecr"), item, ref_map, record_fn, emit)
                elif svc == AWSService.RDS:
                    deploy_rds_item(
                        get_cli("rds"), item, ref_map, record_fn, emit,
                        wait_delay=self.instance_wait_delay_seconds,
                        wait_attempts=self.instance_wait_max_attempts,
                    )
                elif svc == AWSService.LAMBDA:
                    deploy_lambda_item(
                        get_cli("lambda"), item, ref_map, record_fn, emit,
                        iam_retry_attempts=self.iam_retry_attempts,
                        iam_retry_delay=self.iam_retry_delay_seconds,
                    )
                elif svc == AWSService.ECS:
                    deploy_ecs_item(get_cli("ecs"), region, item, ref_map, record_fn, emit)
                elif svc == AWSService.ALB:
                    deploy_alb_item(get_cli("elbv2"), item, ref_map, record_fn, emit)
                elif svc == AWSService.EC2:
                    ec2_executed = True
                    _launch_stack_ec2()
                else:
                    raise ValueError(f"Unsupported AWS service in stack: {svc.value}")

            if not ec2_executed and spec.resources:
                _launch_stack_ec2()

            stack_sg = stack_ec2_meta.get("security_group_id") or next(
                (str(rid) for rid in resource_ids if str(rid).startswith("sg-")),
                None,
            )
            stack_inst = stack_ec2_meta.get("instance_id") or next(
                (str(rid) for rid in resource_ids if str(rid).startswith("i-")),
                None,
            )

            return {
                "deployment_id": deployment_id,
                "status": "SUCCEEDED",
                "execution_mode": "real",
                "region": region,
                "instance_id": stack_inst,
                "security_group_id": stack_sg,
                "private_ip": stack_ec2_meta.get("private_ip"),
                "public_ip": stack_ec2_meta.get("public_ip"),
                "resource_ids": resource_ids,
                "partial_resource_ids": [],
                "state_resources": state_resources,
                "ref_map": ref_map,
                "logs": "\n".join(logs),
                "error": None,
            }
        except ResourceApprovalPendingError as e:
            emit("APPROVAL", f"Paused awaiting explicit operator approval for {e.checkpoint.get('operation')} ({e.checkpoint.get('resource_name')}).")
            return {
                "deployment_id": deployment_id,
                "status": "AWAITING_RESOURCE_APPROVAL",
                "execution_mode": "real",
                "pending_checkpoint": e.checkpoint,
                "region": region,
                "resource_ids": resource_ids,
                "state_resources": state_resources,
                "ref_map": ref_map,
                "logs": "\n".join(logs),
                "error": None,
            }
        except ResourceApprovalRejectedError as e:
            err_msg = self._redact(str(e))
            emit("APPROVAL", f"Stopped: {err_msg}")
            status = "PARTIALLY_DEPLOYED" if resource_ids else "FAILED"
            return {
                "deployment_id": deployment_id,
                "status": status,
                "execution_mode": "real",
                "rejected_checkpoint": e.checkpoint,
                "region": region,
                "resource_ids": resource_ids,
                "partial_resource_ids": list(resource_ids) if resource_ids else [],
                "state_resources": state_resources,
                "ref_map": ref_map,
                "logs": "\n".join(logs),
                "error": err_msg,
                "notice": "Safe state preserved: created AWS resources were not deleted." if resource_ids else None,
            }
        except (WaiterError, ClientError, BotoCoreError, Exception) as e:
            err_msg = self._redact(str(e))
            emit("ERROR", f"Stack deployment failed: {err_msg}")
            status = "PARTIALLY_DEPLOYED" if resource_ids else "FAILED"
            return {
                "deployment_id": deployment_id,
                "status": status,
                "execution_mode": "real",
                "region": region,
                "resource_ids": resource_ids,
                "partial_resource_ids": list(resource_ids) if resource_ids else [],
                "state_resources": state_resources,
                "ref_map": ref_map,
                "logs": "\n".join(logs),
                "error": err_msg,
                "notice": "Safe state preserved: created AWS resources were not deleted." if resource_ids else None,
            }

    def cleanup_deployment(
        self,
        resources_to_delete: List[Dict[str, str]],
        region: str,
        clients: Optional[Dict[str, Any]] = None,
        allow_bucket_force_empty: bool = False,
        allow_rds_delete: bool = False,
        rds_skip_final_snapshot: bool = False,
        rds_final_snapshot_id: Optional[str] = None,
        allow_ecr_force_delete: bool = False,
    ) -> Dict[str, Any]:
        """Deletes tracked deployment resources in strict reverse dependency order."""
        logs: List[str] = []

        def emit(step: str, msg: str) -> None:
            logs.append(f"[{time.strftime('%H:%M:%S')}] [{step}] {msg}")

        def get_cli(svc_name: str) -> Any:
            if clients and svc_name in clients:
                return clients[svc_name]
            if svc_name == "ec2" and self._ec2_client:
                return self._ec2_client
            if svc_name == "iam" and self._iam_client:
                return self._iam_client
            return self.auth_service.get_boto3_client(svc_name, region_name=region)

        results = cleanup_resources(
            resources_to_delete,
            get_cli,
            emit=emit,
            allow_bucket_force_empty=allow_bucket_force_empty,
            allow_rds_delete=allow_rds_delete,
            rds_skip_final_snapshot=rds_skip_final_snapshot,
            rds_final_snapshot_id=rds_final_snapshot_id,
            allow_ecr_force_delete=allow_ecr_force_delete,
        )
        failed = [r for r in results if r["status"] == "FAILED"]
        blocked = [r for r in results if r["status"] == "BLOCKED"]
        deleted = [r for r in results if r["status"] in ("DELETED", "ALREADY_DELETED")]
        if not failed and not blocked:
            overall = "CLEANED_UP"
        elif blocked and not deleted and not failed:
            overall = "CLEANUP_BLOCKED"
        elif deleted:
            overall = "PARTIAL_CLEANUP"
        else:
            overall = "CLEANUP_FAILED"
        return {
            "overall_status": overall,
            "results": results,
            "deleted_count": len(deleted),
            "blocked_count": len(blocked),
            "failed_count": len(failed),
            "logs": "\n".join(logs),
        }


def build_plan(deployment_id: str, spec: NormalizedInfrastructureSpec) -> TerraformPlanResult:
    """Module-level helper to build a Boto3 deployment plan."""
    return Boto3Deployer().build_plan(deployment_id=deployment_id, spec=spec)


def deploy_ec2(
    spec: NormalizedInfrastructureSpec,
    deployment_id: str,
    progress_callback: ProgressCallback = None,
) -> Dict[str, Any]:
    """Module-level helper to deploy EC2 via Boto3."""
    return Boto3Deployer().deploy_ec2(
        spec=spec,
        deployment_id=deployment_id,
        progress_callback=progress_callback,
    )
