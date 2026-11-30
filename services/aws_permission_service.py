from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import BaseModel, Field

from services.aws_auth_service import AWSAuthService, aws_auth_service


class PermissionStatus(str, Enum):
    VERIFIED_ALLOWED = "VERIFIED_ALLOWED"
    VERIFIED_DENIED = "VERIFIED_DENIED"
    UNVERIFIED = "UNVERIFIED"


class PermissionCheckItem(BaseModel):
    action: str
    category: str
    critical: bool = True
    status: PermissionStatus = PermissionStatus.UNVERIFIED
    source: str = "unavailable"
    detail: str = ""
    resource_arns: List[str] = Field(default_factory=list)
    context_keys: List[str] = Field(default_factory=list)


class PermissionReadinessReport(BaseModel):
    ready: bool = False
    account_id: str = ""
    region: str = ""
    principal_arn: str = ""
    expected_account_id: Optional[str] = None
    expected_region: Optional[str] = None
    account_match: bool = True
    region_match: bool = True
    pass_role_status: PermissionStatus = PermissionStatus.UNVERIFIED
    cleanup_ready: bool = False
    checks: List[PermissionCheckItem] = Field(default_factory=list)
    denied_actions: List[str] = Field(default_factory=list)
    unverified_actions: List[str] = Field(default_factory=list)
    blocking_reasons: List[str] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)
    summary: str = ""


@dataclass(frozen=True)
class SimulationGroup:
    """Action-specific simulation batch with representative ResourceArns and ContextEntries."""

    name: str
    actions: Tuple[str, ...]
    resource_arns: Tuple[str, ...]
    context_entries: Tuple[Dict[str, Any], ...] = field(default_factory=tuple)
    requires_context: bool = False


STAGE1_REQUIRED_ACTIONS: List[Tuple[str, str]] = [
    # VPC & Networking
    ("ec2:CreateVpc", "VPC"),
    ("ec2:ModifyVpcAttribute", "VPC"),
    ("ec2:CreateSubnet", "Subnet"),
    ("ec2:ModifySubnetAttribute", "Subnet"),
    ("ec2:CreateInternetGateway", "IGW"),
    ("ec2:AttachInternetGateway", "IGW"),
    ("ec2:CreateRouteTable", "RouteTable"),
    ("ec2:CreateRoute", "RouteTable"),
    ("ec2:AssociateRouteTable", "RouteTable"),
    # Security Group
    ("ec2:CreateSecurityGroup", "SecurityGroup"),
    ("ec2:AuthorizeSecurityGroupEgress", "SecurityGroup"),
    ("ec2:RevokeSecurityGroupEgress", "SecurityGroup"),
    ("ec2:CreateTags", "SecurityGroup"),
    # IAM Role & Instance Profile
    ("iam:CreateRole", "IAM"),
    ("iam:TagRole", "IAM"),
    ("iam:AttachRolePolicy", "IAM"),
    ("iam:CreateInstanceProfile", "IAM"),
    ("iam:AddRoleToInstanceProfile", "IAM"),
    ("iam:PassRole", "IAM"),
    # EC2 Launch & Read-Only Verification
    ("ec2:RunInstances", "EC2"),
    ("ec2:DescribeAvailabilityZones", "EC2"),
    ("ec2:DescribeInstanceTypes", "EC2"),
    ("ec2:DescribeInternetGateways", "EC2"),
    ("ec2:DescribeInstances", "EC2"),
    ("ec2:DescribeImages", "EC2"),
    ("ec2:DescribeVolumes", "EC2"),
    ("ec2:DescribeSecurityGroups", "EC2"),
    ("ec2:DescribeVpcs", "EC2"),
    ("ec2:DescribeSubnets", "EC2"),
    ("ec2:DescribeRouteTables", "EC2"),
    # Cleanup
    ("ec2:TerminateInstances", "Cleanup"),
    ("ec2:DeleteSecurityGroup", "Cleanup"),
    ("ec2:DisassociateRouteTable", "Cleanup"),
    ("ec2:DeleteRouteTable", "Cleanup"),
    ("ec2:DetachInternetGateway", "Cleanup"),
    ("ec2:DeleteInternetGateway", "Cleanup"),
    ("ec2:DeleteSubnet", "Cleanup"),
    ("ec2:DeleteVpc", "Cleanup"),
    ("iam:GetInstanceProfile", "Cleanup"),
    ("iam:RemoveRoleFromInstanceProfile", "Cleanup"),
    ("iam:DeleteInstanceProfile", "Cleanup"),
    ("iam:ListAttachedRolePolicies", "Cleanup"),
    ("iam:ListRolePolicies", "Cleanup"),
    ("iam:DetachRolePolicy", "Cleanup"),
    ("iam:DeleteRolePolicy", "Cleanup"),
    ("iam:DeleteRole", "Cleanup"),
]

_SSM_MANAGED_POLICY_ARN = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
_STAGE1_REP_ROLE_NAME = "cc-stage1-app-role-00000000"
_STAGE1_REP_PROFILE_NAME = "cc-stage1-app-profile-00000000"
STAGE1_PREFIX = "cc-stage1-"
STAGE1_REGION = "ap-south-1"
STAGE1_INSTANCE_TYPE = "t3.micro"
IAM_NAME_MAX_LEN = 64


def validate_stage1_iam_names(ec2_name: str, deployment_id: str) -> Tuple[bool, str, str, str]:
    """Validates generated Stage 1 IAM role/profile names against Phase 3F patterns and 64-char IAM limits."""
    import re

    clean_name = (ec2_name or "").strip()
    short_id = (deployment_id or "").replace("-", "")[:8]
    if not clean_name.startswith(STAGE1_PREFIX) or len(clean_name) <= len(STAGE1_PREFIX):
        return (
            False,
            "",
            "",
            f"Stage 1 EC2 resource name '{clean_name}' must start with '{STAGE1_PREFIX}' followed by a workload label.",
        )
    if not short_id:
        return False, "", "", "Stage 1 deployment_id must produce a non-empty short ID suffix."

    role_name = f"{clean_name}-role-{short_id}"
    profile_name = f"{clean_name}-profile-{short_id}"

    if len(role_name) > IAM_NAME_MAX_LEN:
        return (
            False,
            role_name,
            profile_name,
            f"Generated Stage 1 IAM role name '{role_name}' ({len(role_name)} chars) exceeds AWS IAM {IAM_NAME_MAX_LEN}-char limit.",
        )
    if len(profile_name) > IAM_NAME_MAX_LEN:
        return (
            False,
            role_name,
            profile_name,
            f"Generated Stage 1 IAM instance profile name '{profile_name}' ({len(profile_name)} chars) exceeds AWS IAM {IAM_NAME_MAX_LEN}-char limit.",
        )

    if not re.fullmatch(r"cc-stage1-[A-Za-z0-9_+=,.@-]+-role-[A-Za-z0-9]+", role_name):
        return (
            False,
            role_name,
            profile_name,
            f"Generated IAM role name '{role_name}' does not match Phase 3F scope 'cc-stage1-*-role-*'.",
        )
    if not re.fullmatch(r"cc-stage1-[A-Za-z0-9_+=,.@-]+-profile-[A-Za-z0-9]+", profile_name):
        return (
            False,
            role_name,
            profile_name,
            f"Generated IAM instance profile name '{profile_name}' does not match Phase 3F scope 'cc-stage1-*-profile-*'.",
        )
    return True, role_name, profile_name, ""


def validate_stage1_deployment_spec(spec: Any, deployment_id: str) -> Tuple[bool, str, str, str]:
    """Enforces Stage 1 lock to dedicated EC2 path, ap-south-1, t3.micro, and cc-stage1- naming."""
    if getattr(spec, "service_specs", None):
        return (
            False,
            "",
            "",
            "Stage 1 deployments are locked to the dedicated EC2 path (Boto3Deployer.deploy_ec2) and cannot use multi-service service_specs / deploy_iam_role_item.",
        )
    resources = getattr(spec, "resources", None) or []
    if len(resources) != 1:
        return (
            False,
            "",
            "",
            f"Stage 1 requires exactly 1 EC2 resource specification, got {len(resources)}.",
        )
    ec2_spec = resources[0]
    spec_region = (getattr(spec, "region", "") or "").strip()
    ec2_region = (getattr(ec2_spec, "region", "") or spec_region).strip()
    if spec_region != STAGE1_REGION or ec2_region != STAGE1_REGION:
        return (
            False,
            "",
            "",
            f"Stage 1 region must be '{STAGE1_REGION}' (got spec.region='{spec_region}', ec2.region='{ec2_region}').",
        )
    inst_type = (getattr(ec2_spec, "instance_type", "") or "").strip()
    if inst_type != STAGE1_INSTANCE_TYPE:
        return (
            False,
            "",
            "",
            f"Stage 1 instance_type must be '{STAGE1_INSTANCE_TYPE}' (got '{inst_type}').",
        )
    return validate_stage1_iam_names(getattr(ec2_spec, "name", ""), deployment_id)


def _ctx_entry(key: str, value: str, key_type: str = "string") -> Dict[str, Any]:
    return {
        "ContextKeyName": key,
        "ContextKeyValues": [value],
        "ContextKeyType": key_type,
    }


def _build_ec2_deploy_simulation_groups(
    account_id: str,
    region: str,
    instance_type: str = "t3.micro",
    role_name: Optional[str] = None,
    profile_name: Optional[str] = None,
) -> List[SimulationGroup]:
    """Builds resource-aware and condition-aware IAM simulation groups for EC2 + VPC + IAM deployment."""
    ec2_prefix = f"arn:aws:ec2:{region}:{account_id}"
    target_role = (role_name or _STAGE1_REP_ROLE_NAME).strip()
    target_profile = (profile_name or _STAGE1_REP_PROFILE_NAME).strip()
    role_arn = f"arn:aws:iam::{account_id}:role/{target_role}"
    profile_arn = f"arn:aws:iam::{account_id}:instance-profile/{target_profile}"
    region_ctx = (_ctx_entry("aws:RequestedRegion", region),)

    return [
        SimulationGroup(
            name="ec2_readonly_describe",
            actions=(
                "ec2:DescribeAvailabilityZones",
                "ec2:DescribeInstanceTypes",
                "ec2:DescribeInternetGateways",
                "ec2:DescribeInstances",
                "ec2:DescribeImages",
                "ec2:DescribeVolumes",
                "ec2:DescribeSecurityGroups",
                "ec2:DescribeVpcs",
                "ec2:DescribeSubnets",
                "ec2:DescribeRouteTables",
            ),
            resource_arns=("*",),
            context_entries=(),
        ),
        SimulationGroup(
            name="vpc_toplevel_create",
            actions=("ec2:CreateVpc", "ec2:CreateInternetGateway"),
            resource_arns=("*",),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="vpc_modify",
            actions=("ec2:ModifyVpcAttribute",),
            resource_arns=(f"{ec2_prefix}:vpc/*",),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="subnet_create",
            actions=("ec2:CreateSubnet",),
            resource_arns=(f"{ec2_prefix}:vpc/*", f"{ec2_prefix}:subnet/*"),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="subnet_modify",
            actions=("ec2:ModifySubnetAttribute",),
            resource_arns=(f"{ec2_prefix}:subnet/*",),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="igw_attach",
            actions=("ec2:AttachInternetGateway",),
            resource_arns=(f"{ec2_prefix}:internet-gateway/*", f"{ec2_prefix}:vpc/*"),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="route_table_create",
            actions=("ec2:CreateRouteTable",),
            resource_arns=(f"{ec2_prefix}:vpc/*", f"{ec2_prefix}:route-table/*"),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="route_create",
            actions=("ec2:CreateRoute",),
            resource_arns=(f"{ec2_prefix}:route-table/*",),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="route_table_associate",
            actions=("ec2:AssociateRouteTable",),
            resource_arns=(f"{ec2_prefix}:route-table/*", f"{ec2_prefix}:subnet/*"),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="security_group_create",
            actions=("ec2:CreateSecurityGroup",),
            resource_arns=(f"{ec2_prefix}:vpc/*", f"{ec2_prefix}:security-group/*"),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="security_group_egress",
            actions=("ec2:AuthorizeSecurityGroupEgress", "ec2:RevokeSecurityGroupEgress"),
            resource_arns=(f"{ec2_prefix}:security-group/*",),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="ec2_run_instances_instance_type",
            actions=("ec2:RunInstances",),
            resource_arns=(f"{ec2_prefix}:instance/*",),
            context_entries=(
                _ctx_entry("aws:RequestedRegion", region),
                _ctx_entry("ec2:InstanceType", instance_type),
            ),
            requires_context=True,
        ),
        SimulationGroup(
            name="ec2_run_instances_dependencies",
            actions=("ec2:RunInstances",),
            resource_arns=(
                f"{ec2_prefix}:volume/*",
                f"{ec2_prefix}:network-interface/*",
                f"{ec2_prefix}:subnet/*",
                f"{ec2_prefix}:security-group/*",
                f"arn:aws:ec2:{region}::image/ami-*",
            ),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="ec2_create_tags_on_creation",
            actions=("ec2:CreateTags",),
            resource_arns=(
                f"{ec2_prefix}:instance/*",
                f"{ec2_prefix}:volume/*",
                f"{ec2_prefix}:network-interface/*",
                f"{ec2_prefix}:vpc/*",
                f"{ec2_prefix}:subnet/*",
                f"{ec2_prefix}:internet-gateway/*",
                f"{ec2_prefix}:route-table/*",
            ),
            context_entries=(
                _ctx_entry("aws:RequestedRegion", region),
                _ctx_entry("ec2:CreateAction", "RunInstances"),
            ),
            requires_context=True,
        ),
        SimulationGroup(
            name="ec2_create_tags_sg",
            actions=("ec2:CreateTags",),
            resource_arns=(f"{ec2_prefix}:security-group/*",),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="iam_role_create",
            actions=("iam:CreateRole", "iam:TagRole"),
            resource_arns=(role_arn,),
            context_entries=(),
        ),
        SimulationGroup(
            name="iam_attach_ssm_policy",
            actions=("iam:AttachRolePolicy",),
            resource_arns=(role_arn,),
            context_entries=(_ctx_entry("iam:PolicyARN", _SSM_MANAGED_POLICY_ARN),),
            requires_context=True,
        ),
        SimulationGroup(
            name="iam_instance_profile_create",
            actions=("iam:CreateInstanceProfile",),
            resource_arns=(profile_arn,),
            context_entries=(),
        ),
        SimulationGroup(
            name="iam_add_role_to_profile",
            actions=("iam:AddRoleToInstanceProfile",),
            resource_arns=(profile_arn,),
            context_entries=(),
        ),
        SimulationGroup(
            name="iam_pass_role_ec2",
            actions=("iam:PassRole",),
            resource_arns=(role_arn,),
            context_entries=(_ctx_entry("iam:PassedToService", "ec2.amazonaws.com"),),
            requires_context=True,
        ),
    ]


def _build_ec2_cleanup_simulation_groups(
    account_id: str,
    region: str,
    role_name: Optional[str] = None,
    profile_name: Optional[str] = None,
) -> List[SimulationGroup]:
    """Builds cleanup IAM simulation groups for EC2 + VPC + IAM resources."""
    ec2_prefix = f"arn:aws:ec2:{region}:{account_id}"
    target_role = (role_name or _STAGE1_REP_ROLE_NAME).strip()
    target_profile = (profile_name or _STAGE1_REP_PROFILE_NAME).strip()
    role_arn = f"arn:aws:iam::{account_id}:role/{target_role}"
    profile_arn = f"arn:aws:iam::{account_id}:instance-profile/{target_profile}"
    region_ctx = (_ctx_entry("aws:RequestedRegion", region),)

    return [
        SimulationGroup(
            name="cleanup_ec2_terminate",
            actions=("ec2:TerminateInstances",),
            resource_arns=(f"{ec2_prefix}:instance/*",),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="cleanup_sg_delete",
            actions=("ec2:DeleteSecurityGroup",),
            resource_arns=(f"{ec2_prefix}:security-group/*",),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="cleanup_route_table",
            actions=("ec2:DisassociateRouteTable", "ec2:DeleteRouteTable"),
            resource_arns=(f"{ec2_prefix}:route-table/*",),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="cleanup_igw_detach",
            actions=("ec2:DetachInternetGateway",),
            resource_arns=(f"{ec2_prefix}:internet-gateway/*", f"{ec2_prefix}:vpc/*"),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="cleanup_igw_delete",
            actions=("ec2:DeleteInternetGateway",),
            resource_arns=(f"{ec2_prefix}:internet-gateway/*",),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="cleanup_subnet_delete",
            actions=("ec2:DeleteSubnet",),
            resource_arns=(f"{ec2_prefix}:subnet/*",),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="cleanup_vpc_delete",
            actions=("ec2:DeleteVpc",),
            resource_arns=(f"{ec2_prefix}:vpc/*",),
            context_entries=region_ctx,
            requires_context=True,
        ),
        SimulationGroup(
            name="cleanup_iam_profile",
            actions=(
                "iam:GetInstanceProfile",
                "iam:RemoveRoleFromInstanceProfile",
                "iam:DeleteInstanceProfile",
            ),
            resource_arns=(profile_arn,),
            context_entries=(),
        ),
        SimulationGroup(
            name="cleanup_iam_role",
            actions=(
                "iam:ListAttachedRolePolicies",
                "iam:ListRolePolicies",
                "iam:DetachRolePolicy",
                "iam:DeleteRolePolicy",
                "iam:DeleteRole",
            ),
            resource_arns=(role_arn,),
            context_entries=(),
        ),
    ]


def build_stage1_simulation_groups(
    account_id: str,
    region: str,
    instance_type: str = "t3.micro",
    role_name: Optional[str] = None,
    profile_name: Optional[str] = None,
) -> List[SimulationGroup]:
    """Builds resource-aware and condition-aware IAM simulation groups for Stage 1."""
    if not account_id or not region:
        return []
    return _build_ec2_deploy_simulation_groups(
        account_id=account_id,
        region=region,
        instance_type=instance_type,
        role_name=role_name,
        profile_name=profile_name,
    ) + _build_ec2_cleanup_simulation_groups(
        account_id=account_id,
        region=region,
        role_name=role_name,
        profile_name=profile_name,
    )


def _s3_bucket_arns_from_configs(s3_configs: List[Dict[str, Any]]) -> Tuple[str, ...]:
    names = [str(c.get("bucket_name")).strip() for c in s3_configs if str(c.get("bucket_name") or "").strip()]
    if names:
        return tuple(dict.fromkeys(f"arn:aws:s3:::{n}" for n in names))
    return ("arn:aws:s3:::*",)


def _build_s3_simulation_groups(
    account_id: str,
    region: str,
    s3_configs: List[Dict[str, Any]],
) -> Tuple[List[SimulationGroup], List[Tuple[str, str]]]:
    """Builds plan-scoped S3 deployment + verification simulation groups and required action list."""
    bucket_arns = _s3_bucket_arns_from_configs(s3_configs)
    create_ctx: List[Dict[str, Any]] = [_ctx_entry("aws:RequestedRegion", region)]
    if region != "us-east-1":
        create_ctx.append(_ctx_entry("s3:LocationConstraint", region))
    bucket_ctx = (
        _ctx_entry("aws:RequestedRegion", region),
        _ctx_entry("aws:ResourceAccount", account_id),
    )

    deploy_actions: List[str] = ["s3:CreateBucket"]
    cfg_actions: List[str] = []
    verify_actions: List[str] = ["s3:ListBucket", "s3:GetBucketLocation"]

    # Always check core security defaults unless explicitly disabled across all buckets
    if any(c.get("block_public_access", True) for c in s3_configs) or not s3_configs:
        cfg_actions.append("s3:PutBucketPublicAccessBlock")
        verify_actions.append("s3:GetBucketPublicAccessBlock")
    if any(c.get("encrypted", True) for c in s3_configs) or not s3_configs:
        cfg_actions.append("s3:PutEncryptionConfiguration")
        verify_actions.append("s3:GetEncryptionConfiguration")
    if any(bool(c.get("versioning")) for c in s3_configs):
        cfg_actions.append("s3:PutBucketVersioning")
        verify_actions.append("s3:GetBucketVersioning")
    if any(bool(c.get("tags")) for c in s3_configs):
        cfg_actions.append("s3:PutBucketTagging")
        verify_actions.append("s3:GetBucketTagging")
    if any(bool(c.get("lifecycle_rules")) for c in s3_configs):
        cfg_actions.append("s3:PutLifecycleConfiguration")
        verify_actions.append("s3:GetLifecycleConfiguration")

    groups: List[SimulationGroup] = [
        SimulationGroup(
            name="s3_bucket_create",
            actions=tuple(deploy_actions),
            resource_arns=bucket_arns,
            context_entries=tuple(create_ctx),
            requires_context=True,
        )
    ]
    if cfg_actions:
        groups.append(
            SimulationGroup(
                name="s3_bucket_configure",
                actions=tuple(cfg_actions),
                resource_arns=bucket_arns,
                context_entries=bucket_ctx,
                requires_context=True,
            )
        )
    groups.append(
        SimulationGroup(
            name="s3_bucket_verify",
            actions=tuple(verify_actions),
            resource_arns=bucket_arns,
            context_entries=bucket_ctx,
            requires_context=True,
        )
    )

    required_actions: List[Tuple[str, str]] = [(a, "S3") for a in (deploy_actions + cfg_actions + verify_actions)]
    return groups, required_actions


def build_plan_simulation_groups(
    spec: Any,
    account_id: str,
    region: str,
) -> Tuple[List[SimulationGroup], List[Tuple[str, str]], List[str]]:
    """Builds plan-scoped IAM simulation groups and required actions for the services in `spec`."""
    if not account_id or not region:
        return [], [], []

    groups: List[SimulationGroup] = []
    required_actions: List[Tuple[str, str]] = []
    seen_actions: set[str] = set()
    services_checked: List[str] = []

    def _add_req(action: str, category: str) -> None:
        if action not in seen_actions:
            seen_actions.add(action)
            required_actions.append((action, category))

    def _add_svc(label: str) -> None:
        if label not in services_checked:
            services_checked.append(label)

    service_specs = list(getattr(spec, "service_specs", None) or [])
    ec2_resources = list(getattr(spec, "resources", None) or [])
    ec2_prefix = f"arn:aws:ec2:{region}:{account_id}"
    region_ctx = (_ctx_entry("aws:RequestedRegion", region),)

    # Group service_specs by service type
    by_svc: Dict[str, List[Dict[str, Any]]] = {}
    for item in service_specs:
        svc_val = getattr(item, "service", None)
        svc_key = svc_val.value if hasattr(svc_val, "value") else str(svc_val or "").lower()
        cfg = getattr(item, "config", None) or {}
        by_svc.setdefault(svc_key, []).append(cfg)

    # S3
    if "s3" in by_svc:
        _add_svc("S3")
        s3_groups, s3_reqs = _build_s3_simulation_groups(account_id, region, by_svc["s3"])
        groups.extend(s3_groups)
        for act, cat in s3_reqs:
            _add_req(act, cat)

    # EC2 (from spec.resources or service_specs)
    if ec2_resources or "ec2" in by_svc:
        _add_svc("EC2")
        inst_type = getattr(ec2_resources[0], "instance_type", "t3.micro") if ec2_resources else "t3.micro"
        ec2_groups = _build_ec2_deploy_simulation_groups(
            account_id=account_id,
            region=region,
            instance_type=inst_type or "t3.micro",
        )
        groups.extend(ec2_groups)
        for act, cat in STAGE1_REQUIRED_ACTIONS:
            if cat != "Cleanup":
                _add_req(act, cat)

    # Standalone VPC (when EC2 is not already adding full VPC groups)
    if "vpc" in by_svc and not (ec2_resources or "ec2" in by_svc):
        _add_svc("VPC")
        vpc_groups = [
            SimulationGroup(
                name="vpc_readonly_describe",
                actions=("ec2:DescribeVpcs", "ec2:DescribeSubnets", "ec2:DescribeInternetGateways", "ec2:DescribeRouteTables"),
                resource_arns=("*",),
                context_entries=(),
            ),
            SimulationGroup(
                name="vpc_toplevel_create",
                actions=("ec2:CreateVpc", "ec2:CreateInternetGateway"),
                resource_arns=("*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            SimulationGroup(
                name="vpc_modify",
                actions=("ec2:ModifyVpcAttribute",),
                resource_arns=(f"{ec2_prefix}:vpc/*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            SimulationGroup(
                name="subnet_create",
                actions=("ec2:CreateSubnet",),
                resource_arns=(f"{ec2_prefix}:vpc/*", f"{ec2_prefix}:subnet/*"),
                context_entries=region_ctx,
                requires_context=True,
            ),
            SimulationGroup(
                name="subnet_modify",
                actions=("ec2:ModifySubnetAttribute",),
                resource_arns=(f"{ec2_prefix}:subnet/*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            SimulationGroup(
                name="igw_attach",
                actions=("ec2:AttachInternetGateway",),
                resource_arns=(f"{ec2_prefix}:internet-gateway/*", f"{ec2_prefix}:vpc/*"),
                context_entries=region_ctx,
                requires_context=True,
            ),
            SimulationGroup(
                name="route_table_create",
                actions=("ec2:CreateRouteTable",),
                resource_arns=(f"{ec2_prefix}:vpc/*", f"{ec2_prefix}:route-table/*"),
                context_entries=region_ctx,
                requires_context=True,
            ),
            SimulationGroup(
                name="route_create",
                actions=("ec2:CreateRoute",),
                resource_arns=(f"{ec2_prefix}:route-table/*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            SimulationGroup(
                name="route_table_associate",
                actions=("ec2:AssociateRouteTable",),
                resource_arns=(f"{ec2_prefix}:route-table/*", f"{ec2_prefix}:subnet/*"),
                context_entries=region_ctx,
                requires_context=True,
            ),
        ]
        groups.extend(vpc_groups)
        for g in vpc_groups:
            for act in g.actions:
                _add_req(act, "VPC")

    # Standalone Security Group
    if "security_group" in by_svc:
        _add_svc("SecurityGroup")
        sg_groups = [
            SimulationGroup(
                name="sg_describe",
                actions=("ec2:DescribeSecurityGroups",),
                resource_arns=("*",),
                context_entries=(),
            ),
            SimulationGroup(
                name="sg_create",
                actions=("ec2:CreateSecurityGroup",),
                resource_arns=(f"{ec2_prefix}:vpc/*", f"{ec2_prefix}:security-group/*"),
                context_entries=region_ctx,
                requires_context=True,
            ),
            SimulationGroup(
                name="sg_rules",
                actions=("ec2:AuthorizeSecurityGroupIngress", "ec2:AuthorizeSecurityGroupEgress", "ec2:RevokeSecurityGroupEgress", "ec2:CreateTags"),
                resource_arns=(f"{ec2_prefix}:security-group/*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
        ]
        groups.extend(sg_groups)
        for g in sg_groups:
            for act in g.actions:
                _add_req(act, "SecurityGroup")

    # Standalone IAM
    if "iam" in by_svc:
        _add_svc("IAM")
        iam_role_arns = tuple(
            f"arn:aws:iam::{account_id}:role/{c.get('name')}" if c.get("name") else f"arn:aws:iam::{account_id}:role/*"
            for c in by_svc["iam"]
        )
        iam_groups = [
            SimulationGroup(
                name="iam_role_create",
                actions=("iam:CreateRole",),
                resource_arns=iam_role_arns,
                context_entries=(),
            ),
            SimulationGroup(
                name="iam_role_verify",
                actions=("iam:GetRole",),
                resource_arns=iam_role_arns,
                context_entries=(),
            ),
        ]
        untagged_lambda_role_arns = {
            f"arn:aws:iam::{account_id}:role/{c.get('name')}"
            for c in by_svc["iam"]
            if c.get("name") and c.get("assume_role_service") == "lambda.amazonaws.com"
        }
        tagged_role_arns = tuple(arn for arn in iam_role_arns if arn not in untagged_lambda_role_arns)
        if tagged_role_arns:
            iam_groups.append(
                SimulationGroup(
                    name="iam_role_tag",
                    actions=("iam:TagRole",),
                    resource_arns=tagged_role_arns,
                    context_entries=(),
                )
            )
        for role_config in by_svc["iam"]:
            role_arn = (
                f"arn:aws:iam::{account_id}:role/{role_config.get('name')}"
                if role_config.get("name")
                else f"arn:aws:iam::{account_id}:role/*"
            )
            for policy_arn in role_config.get("managed_policy_arns") or []:
                iam_groups.append(
                    SimulationGroup(
                        name=f"iam_role_attach_{len(iam_groups)}",
                        actions=("iam:AttachRolePolicy",),
                        resource_arns=(role_arn,),
                        context_entries=(_ctx_entry("iam:PolicyARN", str(policy_arn)),),
                        requires_context=True,
                    )
                )
            if role_config.get("inline_policies"):
                iam_groups.append(
                    SimulationGroup(
                        name=f"iam_role_inline_policy_{len(iam_groups)}",
                        actions=("iam:PutRolePolicy",),
                        resource_arns=(role_arn,),
                        context_entries=(),
                    )
                )
        if any(c.get("create_instance_profile") for c in by_svc["iam"]):
            iam_groups.append(
                SimulationGroup(
                    name="iam_profile_ops",
                    actions=("iam:CreateInstanceProfile", "iam:AddRoleToInstanceProfile", "iam:GetInstanceProfile"),
                    resource_arns=(f"arn:aws:iam::{account_id}:instance-profile/*",),
                    context_entries=(),
                )
            )
        groups.extend(iam_groups)
        for g in iam_groups:
            for act in g.actions:
                _add_req(act, "IAM")

    # RDS
    if "rds" in by_svc:
        _add_svc("RDS")
        rds_groups = [
            SimulationGroup(
                name="rds_db_ops",
                actions=(
                    "rds:CreateDBSubnetGroup",
                    "rds:CreateDBInstance",
                    "rds:DescribeDBInstances",
                    "rds:DescribeDBSubnetGroups",
                    "rds:ListTagsForResource",
                    "rds:AddTagsToResource",
                ),
                resource_arns=(
                    f"arn:aws:rds:{region}:{account_id}:db:*",
                    f"arn:aws:rds:{region}:{account_id}:subgrp:*",
                ),
                context_entries=region_ctx,
                requires_context=True,
            ),
            SimulationGroup(
                name="rds_vpc_describe",
                actions=("ec2:DescribeVpcs", "ec2:DescribeSubnets"),
                resource_arns=("*",),
                context_entries=(),
            ),
        ]
        groups.extend(rds_groups)
        for g in rds_groups:
            for act in g.actions:
                _add_req(act, "RDS")

    # Lambda
    if "lambda" in by_svc:
        _add_svc("Lambda")
        lambda_actions = ["lambda:CreateFunction", "lambda:GetFunction"]
        if any(c.get("tags") for c in by_svc["lambda"]):
            lambda_actions.append("lambda:TagResource")
        lam_groups = [
            SimulationGroup(
                name="lambda_ops",
                actions=tuple(lambda_actions),
                resource_arns=(f"arn:aws:lambda:{region}:{account_id}:function:*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            SimulationGroup(
                name="iam_pass_role_lambda",
                actions=("iam:PassRole",),
                resource_arns=(f"arn:aws:iam::{account_id}:role/*",),
                context_entries=(_ctx_entry("iam:PassedToService", "lambda.amazonaws.com"),),
                requires_context=True,
            ),
        ]
        groups.extend(lam_groups)
        for g in lam_groups:
            for act in g.actions:
                _add_req(act, "Lambda" if not act.startswith("iam:") else "IAM")

    # ECR
    if "ecr" in by_svc:
        _add_svc("ECR")
        ecr_groups = [
            SimulationGroup(
                name="ecr_ops",
                actions=(
                    "ecr:CreateRepository",
                    "ecr:DescribeRepositories",
                    "ecr:PutImageScanningConfiguration",
                    "ecr:ListTagsForResource",
                    "ecr:TagResource",
                ),
                resource_arns=(f"arn:aws:ecr:{region}:{account_id}:repository/*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
        ]
        groups.extend(ecr_groups)
        for g in ecr_groups:
            for act in g.actions:
                _add_req(act, "ECR")

    # ECS
    if "ecs" in by_svc:
        _add_svc("ECS")
        ecs_groups = [
            SimulationGroup(
                name="ecs_ops",
                actions=(
                    "ecs:CreateCluster",
                    "ecs:RegisterTaskDefinition",
                    "ecs:CreateService",
                    "ecs:DescribeClusters",
                    "ecs:DescribeTaskDefinition",
                    "ecs:DescribeServices",
                ),
                resource_arns=("*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            SimulationGroup(
                name="iam_pass_role_ecs",
                actions=("iam:PassRole",),
                resource_arns=(f"arn:aws:iam::{account_id}:role/*",),
                context_entries=(_ctx_entry("iam:PassedToService", "ecs-tasks.amazonaws.com"),),
                requires_context=True,
            ),
        ]
        groups.extend(ecs_groups)
        for g in ecs_groups:
            for act in g.actions:
                _add_req(act, "ECS" if not act.startswith("iam:") else "IAM")

    # ALB
    if "alb" in by_svc:
        _add_svc("ALB")
        alb_groups = [
            SimulationGroup(
                name="alb_ops",
                actions=(
                    "elasticloadbalancing:CreateLoadBalancer",
                    "elasticloadbalancing:CreateTargetGroup",
                    "elasticloadbalancing:CreateListener",
                    "elasticloadbalancing:CreateRule",
                    "elasticloadbalancing:DescribeLoadBalancers",
                    "elasticloadbalancing:DescribeTargetGroups",
                    "elasticloadbalancing:DescribeListeners",
                    "elasticloadbalancing:DescribeRules",
                    "elasticloadbalancing:AddTags",
                ),
                resource_arns=("*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
        ]
        groups.extend(alb_groups)
        for g in alb_groups:
            for act in g.actions:
                _add_req(act, "ALB")

    # CloudWatch
    if "cloudwatch" in by_svc:
        _add_svc("CloudWatch")
        cw_groups = [
            SimulationGroup(
                name="cloudwatch_ops",
                actions=(
                    "logs:CreateLogGroup",
                    "logs:PutRetentionPolicy",
                    "logs:DescribeLogGroups",
                    "cloudwatch:PutMetricAlarm",
                    "cloudwatch:DescribeAlarms",
                ),
                resource_arns=("*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
        ]
        groups.extend(cw_groups)
        for g in cw_groups:
            for act in g.actions:
                _add_req(act, "CloudWatch")

    return groups, required_actions, services_checked


def build_cleanup_simulation_groups(
    resources_to_delete: List[Dict[str, str]],
    account_id: str,
    region: str,
    allow_bucket_force_empty: bool = False,
) -> Tuple[List[SimulationGroup], List[Tuple[str, str]], List[str]]:
    """Builds cleanup-only IAM simulation groups scoped to the tracked resources being deleted."""
    if not account_id or not region or not resources_to_delete:
        return [], [], []

    groups: List[SimulationGroup] = []
    required_actions: List[Tuple[str, str]] = []
    seen_actions: set[str] = set()
    services_checked: List[str] = []

    def _add_group(grp: SimulationGroup, category: str) -> None:
        groups.append(grp)
        if category not in services_checked:
            services_checked.append(category)
        for act in grp.actions:
            if act not in seen_actions:
                seen_actions.add(act)
                required_actions.append((act, category))

    ec2_prefix = f"arn:aws:ec2:{region}:{account_id}"
    region_ctx = (_ctx_entry("aws:RequestedRegion", region),)
    bucket_ctx = (
        _ctx_entry("aws:RequestedRegion", region),
        _ctx_entry("aws:ResourceAccount", account_id),
    )
    rtypes = {str(r.get("type") or "").lower() for r in resources_to_delete}

    if "s3_bucket" in rtypes:
        s3_ids = [str(r.get("id")) for r in resources_to_delete if str(r.get("type") or "").lower() == "s3_bucket" and r.get("id")]
        bucket_arns = tuple(dict.fromkeys(f"arn:aws:s3:::{bid}" for bid in s3_ids)) or ("arn:aws:s3:::*",)
        _add_group(
            SimulationGroup(
                name="cleanup_s3_bucket",
                actions=("s3:ListBucketVersions", "s3:ListBucket", "s3:DeleteBucket"),
                resource_arns=bucket_arns,
                context_entries=bucket_ctx,
                requires_context=True,
            ),
            "S3 Cleanup",
        )
        if allow_bucket_force_empty:
            obj_arns = tuple(f"{b}/*" for b in bucket_arns)
            _add_group(
                SimulationGroup(
                    name="cleanup_s3_objects",
                    actions=("s3:DeleteObject", "s3:DeleteObjectVersion"),
                    resource_arns=obj_arns,
                    context_entries=bucket_ctx,
                    requires_context=True,
                ),
                "S3 Cleanup",
            )

    if "ec2_instance" in rtypes or "instance" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_ec2_terminate",
                actions=("ec2:TerminateInstances",),
                resource_arns=(f"{ec2_prefix}:instance/*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "EC2 Cleanup",
        )
    if "security_group" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_sg_delete",
                actions=("ec2:DeleteSecurityGroup",),
                resource_arns=(f"{ec2_prefix}:security-group/*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "SecurityGroup Cleanup",
        )
    if "route_table" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_route_table",
                actions=("ec2:DisassociateRouteTable", "ec2:DeleteRouteTable"),
                resource_arns=(f"{ec2_prefix}:route-table/*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "VPC Cleanup",
        )
    if "internet_gateway" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_igw_detach",
                actions=("ec2:DetachInternetGateway",),
                resource_arns=(f"{ec2_prefix}:internet-gateway/*", f"{ec2_prefix}:vpc/*"),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "VPC Cleanup",
        )
        _add_group(
            SimulationGroup(
                name="cleanup_igw_delete",
                actions=("ec2:DeleteInternetGateway",),
                resource_arns=(f"{ec2_prefix}:internet-gateway/*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "VPC Cleanup",
        )
    if "subnet" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_subnet_delete",
                actions=("ec2:DeleteSubnet",),
                resource_arns=(f"{ec2_prefix}:subnet/*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "VPC Cleanup",
        )
    if "vpc" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_vpc_delete",
                actions=("ec2:DeleteVpc",),
                resource_arns=(f"{ec2_prefix}:vpc/*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "VPC Cleanup",
        )
    if "iam_instance_profile" in rtypes:
        prof_ids = [str(r.get("id")) for r in resources_to_delete if str(r.get("type") or "").lower() == "iam_instance_profile" and r.get("id")]
        prof_arns = tuple(dict.fromkeys(f"arn:aws:iam::{account_id}:instance-profile/{p}" for p in prof_ids)) or (f"arn:aws:iam::{account_id}:instance-profile/*",)
        _add_group(
            SimulationGroup(
                name="cleanup_iam_profile",
                actions=("iam:GetInstanceProfile", "iam:RemoveRoleFromInstanceProfile", "iam:DeleteInstanceProfile"),
                resource_arns=prof_arns,
                context_entries=(),
            ),
            "IAM Cleanup",
        )
    if "iam_role" in rtypes:
        role_ids = [str(r.get("id")) for r in resources_to_delete if str(r.get("type") or "").lower() == "iam_role" and r.get("id")]
        role_arns = tuple(dict.fromkeys(f"arn:aws:iam::{account_id}:role/{rn}" for rn in role_ids)) or (f"arn:aws:iam::{account_id}:role/*",)
        _add_group(
            SimulationGroup(
                name="cleanup_iam_role",
                actions=("iam:ListAttachedRolePolicies", "iam:ListRolePolicies", "iam:DetachRolePolicy", "iam:DeleteRolePolicy", "iam:DeleteRole"),
                resource_arns=role_arns,
                context_entries=(),
            ),
            "IAM Cleanup",
        )
    if "rds_instance" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_rds_instance",
                actions=("rds:DeleteDBInstance",),
                resource_arns=(f"arn:aws:rds:{region}:{account_id}:db:*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "RDS Cleanup",
        )
    if "rds_subnet_group" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_rds_subnet_group",
                actions=("rds:DeleteDBSubnetGroup",),
                resource_arns=(f"arn:aws:rds:{region}:{account_id}:subgrp:*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "RDS Cleanup",
        )
    if "lambda_function" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_lambda",
                actions=("lambda:DeleteFunction",),
                resource_arns=(f"arn:aws:lambda:{region}:{account_id}:function:*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "Lambda Cleanup",
        )
    if "ecr_repository" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_ecr",
                actions=("ecr:ListImages", "ecr:DeleteRepository"),
                resource_arns=(f"arn:aws:ecr:{region}:{account_id}:repository/*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "ECR Cleanup",
        )
    if "ecs_service" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_ecs_service",
                actions=("ecs:UpdateService", "ecs:DeleteService"),
                resource_arns=("*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "ECS Cleanup",
        )
    if "ecs_cluster" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_ecs_cluster",
                actions=("ecs:DeleteCluster",),
                resource_arns=("*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "ECS Cleanup",
        )
    if "ecs_task_definition" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_ecs_task_def",
                actions=("ecs:DeregisterTaskDefinition",),
                resource_arns=("*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "ECS Cleanup",
        )
    if "alb" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_alb",
                actions=("elasticloadbalancing:DeleteLoadBalancer",),
                resource_arns=("*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "ALB Cleanup",
        )
    if "target_group" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_target_group",
                actions=("elasticloadbalancing:DeleteTargetGroup",),
                resource_arns=("*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "ALB Cleanup",
        )
    if "listener" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_listener",
                actions=("elasticloadbalancing:DeleteListener",),
                resource_arns=("*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "ALB Cleanup",
        )
    if "cloudwatch_log_group" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_cw_log_group",
                actions=("logs:DeleteLogGroup",),
                resource_arns=("*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "CloudWatch Cleanup",
        )
    if "cloudwatch_alarm" in rtypes:
        _add_group(
            SimulationGroup(
                name="cleanup_cw_alarm",
                actions=("cloudwatch:DeleteAlarms",),
                resource_arns=("*",),
                context_entries=region_ctx,
                requires_context=True,
            ),
            "CloudWatch Cleanup",
        )

    return groups, required_actions, services_checked


class AWSPermissionService:
    """Read-only pre-deployment AWS permission readiness gate for Stage 1 (VPC + EC2)."""

    def __init__(self, auth_service: Optional[AWSAuthService] = None):
        self.auth_service = auth_service or aws_auth_service

    @staticmethod
    def _to_iam_principal_arn(sts_arn: str, account_id: str) -> str:
        if ":assumed-role/" in sts_arn:
            role_name = sts_arn.split(":assumed-role/")[1].split("/")[0]
            return f"arn:aws:iam::{account_id}:role/{role_name}"
        return sts_arn

    @staticmethod
    def _aggregate_status(
        existing: Optional[Tuple[PermissionStatus, str, str]],
        incoming: Tuple[PermissionStatus, str, str],
    ) -> Tuple[PermissionStatus, str, str]:
        """Combines results across multiple simulation groups for the same action.

        Priority: VERIFIED_DENIED > UNVERIFIED > VERIFIED_ALLOWED.
        """
        if existing is None:
            return incoming
        rank = {
            PermissionStatus.VERIFIED_ALLOWED: 0,
            PermissionStatus.UNVERIFIED: 1,
            PermissionStatus.VERIFIED_DENIED: 2,
        }
        if rank[incoming[0]] > rank[existing[0]]:
            return incoming
        return existing

    def _simulate_single_resource(
        self,
        iam_client: Any,
        principal_arn: str,
        group: SimulationGroup,
        arn: str,
    ) -> Dict[str, Tuple[PermissionStatus, str, str]]:
        """Runs SimulatePrincipalPolicy for a single ResourceArn with pagination and strict checks."""
        results: Dict[str, Tuple[PermissionStatus, str, str]] = {}
        kwargs: Dict[str, Any] = {
            "PolicySourceArn": principal_arn,
            "ActionNames": list(group.actions),
            "ResourceArns": [arn],
        }
        if group.context_entries:
            kwargs["ContextEntries"] = list(group.context_entries)

        evals: List[Dict[str, Any]] = []
        marker: Optional[str] = None
        while True:
            call_kwargs = dict(kwargs)
            if marker:
                call_kwargs["Marker"] = marker
            sim_resp = iam_client.simulate_principal_policy(**call_kwargs)
            if not isinstance(sim_resp, dict):
                for act in group.actions:
                    results[act] = (
                        PermissionStatus.UNVERIFIED,
                        "iam_simulate",
                        f"Invalid simulator response type for group '{group.name}' on '{arn}'.",
                    )
                return results
            batch = sim_resp.get("EvaluationResults")
            if not isinstance(batch, list):
                for act in group.actions:
                    results[act] = (
                        PermissionStatus.UNVERIFIED,
                        "iam_simulate",
                        f"Missing EvaluationResults in simulator response for group '{group.name}' on '{arn}'.",
                    )
                return results
            evals.extend(batch)
            if sim_resp.get("IsTruncated"):
                next_marker = sim_resp.get("Marker")
                if not next_marker:
                    for act in group.actions:
                        results[act] = (
                            PermissionStatus.UNVERIFIED,
                            "iam_simulate",
                            f"Truncated simulator response without Marker for group '{group.name}' on '{arn}'.",
                        )
                    return results
                marker = next_marker
            else:
                break

        by_action: Dict[str, List[Dict[str, Any]]] = {}
        for ev in evals:
            if isinstance(ev, dict) and ev.get("EvalActionName"):
                by_action.setdefault(str(ev["EvalActionName"]), []).append(ev)

        for act in group.actions:
            act_evals = by_action.get(act, [])
            if not act_evals:
                results[act] = (
                    PermissionStatus.UNVERIFIED,
                    "iam_simulate",
                    f"Missing simulation evaluation result for '{act}' on '{arn}' in group '{group.name}'.",
                )
                continue

            denied_decisions: List[str] = []
            unknown_decisions: List[str] = []
            seen_resource_names = set()
            has_resource_names = False

            for ev in act_evals:
                dec_raw = str(ev.get("EvalDecision", "")).strip()
                dec = dec_raw.lower()
                if ev.get("EvalResourceName"):
                    has_resource_names = True
                    seen_resource_names.add(str(ev["EvalResourceName"]))

                if dec == "allowed":
                    continue
                if dec in ("implicitdeny", "explicitdeny"):
                    res_label = ev.get("EvalResourceName") or arn
                    denied_decisions.append(f"{dec_raw} on {res_label}")
                else:
                    unknown_decisions.append(dec_raw or "missing")

            if denied_decisions:
                results[act] = (
                    PermissionStatus.VERIFIED_DENIED,
                    "iam_simulate",
                    f"Denied by IAM simulation ({'; '.join(denied_decisions[:3])}).",
                )
            elif unknown_decisions:
                results[act] = (
                    PermissionStatus.UNVERIFIED,
                    "iam_simulate",
                    f"Unsupported or incomplete simulator decision ({', '.join(unknown_decisions[:3])}).",
                )
            elif has_resource_names and arn not in seen_resource_names:
                results[act] = (
                    PermissionStatus.UNVERIFIED,
                    "iam_simulate",
                    f"Incomplete resource evaluation; missing simulation for {arn}.",
                )
            else:
                ctx_names = [c["ContextKeyName"] for c in group.context_entries]
                ctx_suffix = f" with context [{', '.join(ctx_names)}]" if ctx_names else ""
                results[act] = (
                    PermissionStatus.VERIFIED_ALLOWED,
                    "iam_simulate",
                    f"Allowed for representative ARN(s) {list(group.resource_arns)}{ctx_suffix}.",
                )

        return results

    def _simulate_group(
        self,
        iam_client: Any,
        principal_arn: str,
        group: SimulationGroup,
    ) -> Dict[str, Tuple[PermissionStatus, str, str]]:
        """Runs SimulatePrincipalPolicy per ResourceArn in the group and aggregates fail-closed."""
        results: Dict[str, Tuple[PermissionStatus, str, str]] = {}

        if not group.resource_arns or (group.requires_context and not group.context_entries):
            for act in group.actions:
                results[act] = (
                    PermissionStatus.UNVERIFIED,
                    "iam_simulate",
                    f"Incomplete simulation inputs for group '{group.name}'.",
                )
            return results

        # Evaluate each ResourceArn separately because AWS SimulatePrincipalPolicy collapses
        # multi-ARN batches into template EvalResourceName placeholders.
        for arn in group.resource_arns:
            per_arn_results = self._simulate_single_resource(iam_client, principal_arn, group, arn)
            for act, outcome in per_arn_results.items():
                results[act] = self._aggregate_status(results.get(act), outcome)

        return results

    def _evaluate_groups(
        self,
        groups: List[SimulationGroup],
        required_actions: List[Tuple[str, str]],
        expected_account_id: Optional[str],
        expected_region: Optional[str],
        require_pass_role: bool,
        require_cleanup_category: bool,
        scope_label: str,
        enable_ec2_fallback_probe: bool = False,
        extra_limitations: Optional[List[str]] = None,
    ) -> PermissionReadinessReport:
        """Shared fail-closed simulation evaluator for Stage 1, plan-scoped, and cleanup gates."""
        identity = self.auth_service.get_active_identity()
        creds = self.auth_service.get_active_credentials()

        if not identity or not identity.is_valid or not creds:
            return PermissionReadinessReport(
                ready=False,
                expected_account_id=expected_account_id,
                expected_region=expected_region,
                account_match=False,
                region_match=False,
                blocking_reasons=["No active authenticated AWS session found."],
                summary="Blocked: No active authenticated AWS session.",
            )

        acct_ok = (expected_account_id is None) or (identity.account_id == expected_account_id)
        reg_ok = (expected_region is None) or (identity.region == expected_region)
        blocking: List[str] = []
        if not acct_ok:
            blocking.append(
                f"AWS Account mismatch: expected '{expected_account_id}', active session is '{identity.account_id}'."
            )
        if not reg_ok:
            blocking.append(
                f"AWS Region mismatch: expected '{expected_region}', active session is '{identity.region}'."
            )

        action_meta: Dict[str, Tuple[List[str], List[str]]] = {}
        for grp in groups:
            ctx_keys = [c["ContextKeyName"] for c in grp.context_entries]
            for act in grp.actions:
                arns, keys = action_meta.setdefault(act, ([], []))
                for arn in grp.resource_arns:
                    if arn not in arns:
                        arns.append(arn)
                for k in ctx_keys:
                    if k not in keys:
                        keys.append(k)

        sim_results: Dict[str, Tuple[PermissionStatus, str, str]] = {}

        # 1. Try resource-aware iam:SimulatePrincipalPolicy across action groups
        try:
            iam_client = self.auth_service.get_boto3_client("iam", region_name=identity.region)
            principal_arn = self._to_iam_principal_arn(identity.arn, identity.account_id)
            for grp in groups:
                grp_res = self._simulate_group(iam_client, principal_arn, grp)
                for act, outcome in grp_res.items():
                    sim_results[act] = self._aggregate_status(sim_results.get(act), outcome)
        except (ClientError, BotoCoreError, Exception) as sim_err:
            # Simulation unavailable (e.g. AccessDenied on iam:SimulatePrincipalPolicy).
            # Never assume unverified actions are allowed; fall back to read-only EC2 probes only when requested.
            sim_results.clear()
            if enable_ec2_fallback_probe:
                sim_err_msg = str(sim_err)
                ec2_client = None
                try:
                    ec2_client = self.auth_service.get_boto3_client("ec2", region_name=identity.region)
                except Exception:
                    ec2_client = None

                if ec2_client is not None:
                    self._probe_ec2_readonly(ec2_client, sim_results, sim_err_msg)

        checks: List[PermissionCheckItem] = []
        denied: List[str] = []
        unverified: List[str] = []
        denied_by_cat: Dict[str, List[str]] = {}
        unverified_by_cat: Dict[str, List[str]] = {}
        pass_role_status = PermissionStatus.UNVERIFIED
        cleanup_ok = True

        for act, cat in required_actions:
            status, source, detail = sim_results.get(
                act,
                (PermissionStatus.UNVERIFIED, "unavailable", "Cannot be verified read-only without iam:SimulatePrincipalPolicy."),
            )
            rep_arns, ctx_keys = action_meta.get(act, ([], []))
            checks.append(
                PermissionCheckItem(
                    action=act,
                    category=cat,
                    critical=True,
                    status=status,
                    source=source,
                    detail=detail,
                    resource_arns=rep_arns,
                    context_keys=ctx_keys,
                )
            )
            if status == PermissionStatus.VERIFIED_DENIED:
                denied.append(act)
                denied_by_cat.setdefault(cat, []).append(act)
            elif status == PermissionStatus.UNVERIFIED:
                unverified.append(act)
                unverified_by_cat.setdefault(cat, []).append(act)

            if act == "iam:PassRole":
                pass_role_status = status
            if require_cleanup_category and cat == "Cleanup" and status != PermissionStatus.VERIFIED_ALLOWED:
                cleanup_ok = False

        if denied:
            if scope_label == "Stage 1":
                blocking.append(f"Denied permissions ({len(denied)}): {', '.join(denied[:8])}" + ("..." if len(denied) > 8 else ""))
            else:
                for cat, acts in denied_by_cat.items():
                    blocking.append(f"Denied {cat} permissions ({len(acts)}): {', '.join(acts[:8])}" + ("..." if len(acts) > 8 else ""))
        if unverified:
            if scope_label == "Stage 1":
                blocking.append(f"Unverified permissions ({len(unverified)}): {', '.join(unverified[:8])}" + ("..." if len(unverified) > 8 else ""))
            else:
                for cat, acts in unverified_by_cat.items():
                    blocking.append(f"Unverified {cat} permissions ({len(acts)}): {', '.join(acts[:8])}" + ("..." if len(acts) > 8 else ""))

        if require_pass_role and pass_role_status != PermissionStatus.VERIFIED_ALLOWED:
            blocking.append(f"iam:PassRole is {pass_role_status.value} (required to pass IAM role to AWS service).")
        if require_cleanup_category and not cleanup_ok:
            blocking.append("One or more resource cleanup permissions are denied or unverified.")
        if not require_cleanup_category and "Cleanup" in scope_label:
            cleanup_ok = not denied and not unverified

        ready = (
            acct_ok
            and reg_ok
            and not denied
            and not unverified
            and (not require_pass_role or pass_role_status == PermissionStatus.VERIFIED_ALLOWED)
            and (not require_cleanup_category or cleanup_ok)
        )
        allowed_cnt = sum(1 for c in checks if c.status == PermissionStatus.VERIFIED_ALLOWED)
        summary = (
            f"Ready: {allowed_cnt}/{len(checks)} {scope_label} permissions verified allowed."
            if ready
            else f"Blocked ({scope_label}): {allowed_cnt} allowed, {len(denied)} denied, {len(unverified)} unverified."
        )

        limitations = list(extra_limitations or [
            f"Simulation uses representative {scope_label} ResourceArns and ContextEntries; a passing simulation does not prove unrestricted access to every possible AWS resource ARN.",
            "iam:SimulatePrincipalPolicy evaluates identity-based policies and does not verify AWS Organizations SCPs, KMS key policies, resource-based policies, or live service capacity/quotas.",
            "A passing permission check does not guarantee deployment success (e.g., global S3 bucket name collisions, subnet CIDR conflicts, or quota limits can still occur).",
        ])

        return PermissionReadinessReport(
            ready=ready,
            account_id=identity.account_id,
            region=identity.region,
            principal_arn=identity.arn,
            expected_account_id=expected_account_id,
            expected_region=expected_region,
            account_match=acct_ok,
            region_match=reg_ok,
            pass_role_status=pass_role_status,
            cleanup_ready=cleanup_ok,
            checks=checks,
            denied_actions=denied,
            unverified_actions=unverified,
            blocking_reasons=blocking,
            limitations=limitations,
            summary=summary,
        )

    def check_stage1_readiness(
        self,
        expected_account_id: Optional[str] = None,
        expected_region: Optional[str] = None,
        instance_type: str = "t3.micro",
        role_name: Optional[str] = None,
        profile_name: Optional[str] = None,
    ) -> PermissionReadinessReport:
        """Evaluates account, region, IAM PassRole, deploy, and cleanup permissions read-only for Stage 1."""
        identity = self.auth_service.get_active_identity()
        creds = self.auth_service.get_active_credentials()
        if not identity or not identity.is_valid or not creds:
            return PermissionReadinessReport(
                ready=False,
                expected_account_id=expected_account_id,
                expected_region=expected_region,
                account_match=False,
                region_match=False,
                blocking_reasons=["No active authenticated AWS session found."],
                summary="Blocked: No active authenticated AWS session.",
            )

        groups = build_stage1_simulation_groups(
            account_id=identity.account_id,
            region=identity.region,
            instance_type=instance_type,
            role_name=role_name,
            profile_name=profile_name,
        )
        return self._evaluate_groups(
            groups=groups,
            required_actions=STAGE1_REQUIRED_ACTIONS,
            expected_account_id=expected_account_id,
            expected_region=expected_region,
            require_pass_role=True,
            require_cleanup_category=True,
            scope_label="Stage 1",
            enable_ec2_fallback_probe=True,
            extra_limitations=[
                "Simulation uses representative Stage 1 ResourceArns and ContextEntries; a passing simulation does not prove unrestricted access to every possible AWS resource ARN.",
                "iam:SimulatePrincipalPolicy evaluates identity-based policies and does not verify AWS Organizations SCPs, KMS key policies, or live EC2 capacity/quotas.",
            ],
        )

    def check_plan_readiness(
        self,
        spec: Any,
        expected_account_id: Optional[str] = None,
        expected_region: Optional[str] = None,
    ) -> PermissionReadinessReport:
        """Evaluates only the deployment and verification IAM permissions required by `spec`."""
        identity = self.auth_service.get_active_identity()
        creds = self.auth_service.get_active_credentials()
        if not identity or not identity.is_valid or not creds:
            return PermissionReadinessReport(
                ready=False,
                expected_account_id=expected_account_id,
                expected_region=expected_region,
                account_match=False,
                region_match=False,
                blocking_reasons=["No active authenticated AWS session found."],
                summary="Blocked: No active authenticated AWS session.",
            )

        groups, required_actions, services_checked = build_plan_simulation_groups(
            spec=spec,
            account_id=identity.account_id,
            region=identity.region,
        )
        if not required_actions:
            return PermissionReadinessReport(
                ready=False,
                account_id=identity.account_id,
                region=identity.region,
                principal_arn=identity.arn,
                expected_account_id=expected_account_id,
                expected_region=expected_region,
                account_match=(expected_account_id is None or identity.account_id == expected_account_id),
                region_match=(expected_region is None or identity.region == expected_region),
                blocking_reasons=["No deployable AWS services found in plan specification for permission verification."],
                summary="Blocked: Empty or unsupported plan specification.",
            )

        has_pass_role = any(act == "iam:PassRole" for act, _ in required_actions)
        scope_label = "+".join(services_checked) if services_checked else "Plan"
        return self._evaluate_groups(
            groups=groups,
            required_actions=required_actions,
            expected_account_id=expected_account_id,
            expected_region=expected_region,
            require_pass_role=has_pass_role,
            require_cleanup_category=False,
            scope_label=scope_label,
            enable_ec2_fallback_probe=("EC2" in services_checked or "VPC" in services_checked),
        )

    def check_cleanup_readiness(
        self,
        resources_to_delete: List[Dict[str, str]],
        expected_account_id: Optional[str] = None,
        expected_region: Optional[str] = None,
        allow_bucket_force_empty: bool = False,
    ) -> PermissionReadinessReport:
        """Evaluates only the cleanup IAM permissions required for `resources_to_delete`."""
        identity = self.auth_service.get_active_identity()
        creds = self.auth_service.get_active_credentials()
        if not identity or not identity.is_valid or not creds:
            return PermissionReadinessReport(
                ready=False,
                expected_account_id=expected_account_id,
                expected_region=expected_region,
                account_match=False,
                region_match=False,
                blocking_reasons=["No active authenticated AWS session found."],
                summary="Blocked: No active authenticated AWS session.",
            )

        groups, required_actions, services_checked = build_cleanup_simulation_groups(
            resources_to_delete=resources_to_delete,
            account_id=identity.account_id,
            region=identity.region,
            allow_bucket_force_empty=allow_bucket_force_empty,
        )
        if not required_actions:
            return PermissionReadinessReport(
                ready=True,
                account_id=identity.account_id,
                region=identity.region,
                principal_arn=identity.arn,
                expected_account_id=expected_account_id,
                expected_region=expected_region,
                account_match=(expected_account_id is None or identity.account_id == expected_account_id),
                region_match=(expected_region is None or identity.region == expected_region),
                cleanup_ready=True,
                summary="Ready: No tracked AWS resources require cleanup permissions.",
            )

        scope_label = "+".join(services_checked) if services_checked else "Cleanup"
        return self._evaluate_groups(
            groups=groups,
            required_actions=required_actions,
            expected_account_id=expected_account_id,
            expected_region=expected_region,
            require_pass_role=False,
            require_cleanup_category=False,
            scope_label=scope_label,
            enable_ec2_fallback_probe=False,
        )

    def _probe_ec2_readonly(
        self,
        ec2_client: Any,
        results: Dict[str, Tuple[PermissionStatus, str, str]],
        fallback_reason: str,
    ) -> None:
        """Performs strictly read-only Describe* and DryRun=True EC2 probes."""
        probes = [
            ("ec2:DescribeAvailabilityZones", "ec2_describe", lambda: ec2_client.describe_availability_zones()),
            ("ec2:DescribeInstanceTypes", "ec2_describe", lambda: ec2_client.describe_instance_types(InstanceTypes=["t3.micro"])),
            ("ec2:DescribeInternetGateways", "ec2_describe", lambda: ec2_client.describe_internet_gateways()),
            ("ec2:DescribeVpcs", "ec2_describe", lambda: ec2_client.describe_vpcs()),
            ("ec2:DescribeSubnets", "ec2_describe", lambda: ec2_client.describe_subnets()),
            ("ec2:DescribeRouteTables", "ec2_describe", lambda: ec2_client.describe_route_tables()),
            ("ec2:DescribeSecurityGroups", "ec2_describe", lambda: ec2_client.describe_security_groups()),
            ("ec2:DescribeImages", "ec2_describe", lambda: ec2_client.describe_images(Owners=["amazon"], Filters=[{"Name": "name", "Values": ["al2023-ami-2023.*-kernel-*-x86_64"]}])),
            ("ec2:DescribeInstances", "ec2_describe", lambda: ec2_client.describe_instances(MaxResults=5)),
            ("ec2:DescribeVolumes", "ec2_describe", lambda: ec2_client.describe_volumes(MaxResults=5)),
            ("ec2:CreateVpc", "ec2_dryrun", lambda: ec2_client.create_vpc(CidrBlock="10.90.0.0/16", DryRun=True)),
            ("ec2:CreateInternetGateway", "ec2_dryrun", lambda: ec2_client.create_internet_gateway(DryRun=True)),
        ]
        for action, src, fn in probes:
            try:
                fn()
                results[action] = (PermissionStatus.VERIFIED_ALLOWED, src, "Read-only probe succeeded.")
            except ClientError as e:
                code = e.response.get("Error", {}).get("Code", "")
                if code == "DryRunOperation":
                    results[action] = (PermissionStatus.VERIFIED_ALLOWED, src, "DryRunOperation confirmed allowed.")
                elif code in ("UnauthorizedOperation", "AccessDenied", "AccessDeniedException"):
                    results[action] = (PermissionStatus.VERIFIED_DENIED, src, f"Denied ({code}).")
                else:
                    results[action] = (PermissionStatus.UNVERIFIED, src, f"Probe inconclusive ({code}); {fallback_reason[:80]}")
            except Exception:
                results[action] = (PermissionStatus.UNVERIFIED, src, "Probe failed.")
