import io
import json
import secrets
import time
import zipfile
from typing import Any, Callable, Dict, List, Optional

from botocore.exceptions import BotoCoreError, ClientError, WaiterError

from core.models import (
    ALBSpec,
    AWSService,
    CloudWatchLogGroupSpec,
    ECRRepositorySpec,
    ECSSpec,
    IAMRoleSpec,
    LambdaSpec,
    NormalizedInfrastructureSpec,
    RDSSpec,
    S3BucketSpec,
    SecurityFinding,
    SecurityGroupSpec,
    SecurityScanResult,
    ServiceResourceItem,
    VPCSpec,
)


def scan_multi_service_spec(spec: NormalizedInfrastructureSpec) -> SecurityScanResult:
    """Deterministic security & cost-risk scan for multi-service specifications."""
    findings: List[SecurityFinding] = []
    remediated: List[SecurityFinding] = []
    unresolved: List[SecurityFinding] = []
    passed = 0

    for item in spec.service_specs:
        cfg = item.config or {}
        res_label = f"{item.service.value}.{item.logical_id}"

        if item.service == AWSService.S3:
            if cfg.get("block_public_access", True):
                passed += 1
                remediated.append(SecurityFinding(
                    rule_id="S3_PUBLIC_ACCESS_BLOCK",
                    title="S3 Bucket Public Access Blocked",
                    severity="HIGH",
                    resource=res_label,
                    status="PASSED",
                    explanation="S3 PublicAccessBlock is enabled.",
                    remediation="Security control is active.",
                    disposition="REMEDIATED",
                ))
            else:
                f = SecurityFinding(
                    rule_id="S3_PUBLIC_ACCESS_BLOCK",
                    title="S3 Bucket Public Access Block Disabled",
                    severity="HIGH",
                    resource=res_label,
                    status="FAILED",
                    explanation="Disabling PublicAccessBlock may expose bucket contents publicly.",
                    remediation="Set block_public_access=true.",
                    disposition="UNRESOLVED",
                )
                unresolved.append(f)
                findings.append(f)

            if cfg.get("encrypted", True):
                passed += 1
            else:
                f = SecurityFinding(
                    rule_id="S3_ENCRYPTION",
                    title="S3 Bucket Encryption Disabled",
                    severity="HIGH",
                    resource=res_label,
                    status="FAILED",
                    explanation="Unencrypted S3 buckets expose objects at rest.",
                    remediation="Enable encrypted=true.",
                    disposition="UNRESOLVED",
                )
                unresolved.append(f)
                findings.append(f)

        elif item.service == AWSService.RDS:
            if not cfg.get("publicly_accessible", False):
                passed += 1
            else:
                f = SecurityFinding(
                    rule_id="RDS_PUBLIC_ACCESS",
                    title="RDS Instance Publicly Accessible",
                    severity="HIGH",
                    resource=res_label,
                    status="FAILED",
                    explanation="Publicly accessible RDS databases increase attack surface.",
                    remediation="Set publicly_accessible=false.",
                    disposition="UNRESOLVED",
                )
                unresolved.append(f)
                findings.append(f)

            if cfg.get("storage_encrypted", True):
                passed += 1
            else:
                f = SecurityFinding(
                    rule_id="RDS_ENCRYPTION",
                    title="RDS Storage Encryption Disabled",
                    severity="HIGH",
                    resource=res_label,
                    status="FAILED",
                    explanation="RDS storage should be encrypted at rest.",
                    remediation="Set storage_encrypted=true.",
                    disposition="UNRESOLVED",
                )
                unresolved.append(f)
                findings.append(f)

        elif item.service == AWSService.SECURITY_GROUP:
            open_admin = False
            for rule in cfg.get("ingress_rules", []):
                fp = rule.get("from_port", 0)
                cidrs = rule.get("cidr_blocks", [])
                if fp in (22, 3389) and ("0.0.0.0/0" in cidrs or "::/0" in cidrs):
                    open_admin = True
            if open_admin:
                f = SecurityFinding(
                    rule_id="SG_OPEN_ADMIN_PORT",
                    title="Unrestricted SSH/RDP Ingress (0.0.0.0/0)",
                    severity="HIGH",
                    resource=res_label,
                    status="FAILED",
                    explanation="Opening port 22 or 3389 to 0.0.0.0/0 exposes administrative ports.",
                    remediation="Restrict CIDR blocks to trusted administrator IPs.",
                    disposition="UNRESOLVED",
                )
                unresolved.append(f)
                findings.append(f)
            else:
                passed += 1

        elif item.service == AWSService.ECR:
            if cfg.get("scan_on_push", True):
                passed += 1

        elif item.service == AWSService.ALB:
            listeners = cfg.get("listeners") or []
            has_https = any(str(l.get("protocol", "")).upper() == "HTTPS" for l in listeners if isinstance(l, dict))
            if has_https:
                passed += 1
            else:
                remediated.append(SecurityFinding(
                    rule_id="ALB_SCHEME_EXPOSURE",
                    title=f"ALB ({cfg.get('scheme', 'internet-facing')}) HTTP Listener",
                    severity="LOW",
                    resource=res_label,
                    status="PASSED",
                    explanation="ALB listener configured; use HTTPS with an ACM certificate for TLS termination in production.",
                    remediation="Attach an ACM certificate ARN and HTTPS listener on port 443 when TLS is required.",
                    disposition="REMEDIATED",
                ))

        elif item.service == AWSService.IAM:
            managed = [str(p) for p in (cfg.get("managed_policy_arns") or [])]
            if any("AdministratorAccess" in p or p.endswith(":policy/*") for p in managed):
                f = SecurityFinding(
                    rule_id="IAM_OVERPERMISSIVE",
                    title="Overly Broad IAM Policy Requested",
                    severity="HIGH",
                    resource=res_label,
                    status="FAILED",
                    explanation="AdministratorAccess or wildcard managed policies violate least privilege.",
                    remediation="Attach only explicitly required scoped policies (e.g. AWSLambdaBasicExecutionRole).",
                    disposition="UNRESOLVED",
                )
                unresolved.append(f)
                findings.append(f)
            else:
                passed += 1

    return SecurityScanResult(
        passed_checks=passed,
        failed_checks=len(findings),
        findings=findings,
        scanner="boto3_multi_service_policy",
        summary=f"Multi-service spec scan: {passed} passed, {len(unresolved)} unresolved.",
        remediated_findings=remediated,
        unresolved_findings=unresolved,
    )


def _resolve_ref(val: Optional[str], ref_map: Dict[str, str]) -> Optional[str]:
    if not val:
        return None
    if val in ref_map:
        return ref_map[val]
    return val


def _resolve_ref_list(vals: Optional[List[str]], ref_map: Dict[str, str]) -> List[str]:
    out: List[str] = []
    for v in vals or []:
        resolved = _resolve_ref(v, ref_map)
        if resolved:
            out.append(resolved)
    return out


def _tag_list(name: str, tags: Dict[str, str]) -> List[Dict[str, str]]:
    res = [{"Key": "Name", "Value": name}]
    for k, v in (tags or {}).items():
        if k != "Name":
            res.append({"Key": str(k), "Value": str(v)})
    return res


def deploy_vpc_item(
    ec2_client: Any,
    item: ServiceResourceItem,
    ref_map: Dict[str, str],
    record_fn: Callable[[str, str, str], None],
    emit: Callable[[str, str], None],
    region: str = "ap-south-1",
    resource_gate: Optional[Any] = None,
) -> None:
    cfg = VPCSpec.model_validate(item.config)
    stage_label = "Stage 1 (VPC & Networking)"
    step_idx = 0

    def _gate(
        step_key: str,
        operation: str,
        rtype: str,
        rname: str,
        config_dict: Dict[str, Any],
        explanation: str,
    ) -> Optional[str]:
        nonlocal step_idx
        step_idx += 1
        if resource_gate is None:
            return None
        return resource_gate.check_or_pause(
            step_key=step_key,
            step_index=step_idx,
            stage=stage_label,
            operation=operation,
            resource_type=rtype,
            resource_name=rname,
            region=region,
            configuration=config_dict,
            explanation=explanation,
        )

    existing_vpc = _gate(
        "stage1:create_vpc",
        "CreateVpc",
        "vpc",
        cfg.name,
        {"cidr_block": cfg.cidr_block, "enable_dns_support": cfg.enable_dns_support, "enable_dns_hostnames": cfg.enable_dns_hostnames},
        f"Creates dedicated VPC '{cfg.name}' ({cfg.cidr_block}) and configures DNS support/hostnames.",
    )
    if existing_vpc:
        vpc_id = existing_vpc
        emit("VPC", f"Resuming: reusing already-created VPC '{cfg.name}' ({vpc_id}).")
    else:
        emit("VPC", f"Creating VPC '{cfg.name}' ({cfg.cidr_block})...")
        resp = ec2_client.create_vpc(
            CidrBlock=cfg.cidr_block,
            TagSpecifications=[{"ResourceType": "vpc", "Tags": _tag_list(cfg.name, cfg.tags)}],
        )
        vpc_id = resp["Vpc"]["VpcId"]
        if resource_gate is not None:
            resource_gate.mark_created("stage1:create_vpc", vpc_id)
        if cfg.enable_dns_support:
            ec2_client.modify_vpc_attribute(VpcId=vpc_id, EnableDnsSupport={"Value": True})
        if cfg.enable_dns_hostnames:
            ec2_client.modify_vpc_attribute(VpcId=vpc_id, EnableDnsHostnames={"Value": True})
    ref_map[item.logical_id] = vpc_id
    record_fn("vpc", vpc_id, f"aws_vpc.{item.logical_id}")

    igw_id: Optional[str] = None
    if cfg.create_igw:
        igw_name = f"{cfg.name}-igw"
        existing_igw = _gate(
            "stage1:create_igw",
            "CreateInternetGateway",
            "internet_gateway",
            igw_name,
            {"vpc_id": vpc_id},
            f"Creates Internet Gateway '{igw_name}' and attaches it to VPC '{vpc_id}'.",
        )
        if existing_igw:
            igw_id = existing_igw
            emit("VPC", f"Resuming: reusing already-created Internet Gateway '{igw_id}'.")
        else:
            igw_resp = ec2_client.create_internet_gateway(
                TagSpecifications=[{"ResourceType": "internet-gateway", "Tags": _tag_list(igw_name, cfg.tags)}]
            )
            igw_id = igw_resp["InternetGateway"]["InternetGatewayId"]
            ec2_client.attach_internet_gateway(InternetGatewayId=igw_id, VpcId=vpc_id)
            if resource_gate is not None:
                resource_gate.mark_created("stage1:create_igw", igw_id)
            emit("VPC", f"Created and attached Internet Gateway '{igw_id}'.")
        record_fn("internet_gateway", igw_id, f"aws_internet_gateway.{item.logical_id}")

    pub_rt_id: Optional[str] = None
    public_subnets: List[Tuple[str, str]] = []
    for idx, sub in enumerate(cfg.subnets):
        sub_key = f"stage1:create_subnet:{sub.name}"
        sub_vis = "public" if sub.is_public else "private"
        existing_sub = _gate(
            sub_key,
            "CreateSubnet",
            "subnet",
            sub.name,
            {"vpc_id": vpc_id, "cidr_block": sub.cidr_block, "availability_zone": sub.availability_zone, "is_public": sub.is_public},
            f"Creates {sub_vis} subnet '{sub.name}' ({sub.cidr_block}) in VPC '{vpc_id}'"
            + (" and enables MapPublicIpOnLaunch." if sub.is_public else "."),
        )
        if existing_sub:
            sub_id = existing_sub
            emit("SUBNET", f"Resuming: reusing already-created subnet '{sub.name}' ({sub_id}).")
        else:
            sub_kwargs: Dict[str, Any] = {
                "VpcId": vpc_id,
                "CidrBlock": sub.cidr_block,
                "TagSpecifications": [{"ResourceType": "subnet", "Tags": _tag_list(sub.name, sub.tags or cfg.tags)}],
            }
            if sub.availability_zone:
                sub_kwargs["AvailabilityZone"] = sub.availability_zone
            sub_resp = ec2_client.create_subnet(**sub_kwargs)
            sub_id = sub_resp["Subnet"]["SubnetId"]
            if sub.is_public:
                ec2_client.modify_subnet_attribute(SubnetId=sub_id, MapPublicIpOnLaunch={"Value": True})
            if resource_gate is not None:
                resource_gate.mark_created(sub_key, sub_id)
            emit("SUBNET", f"Created subnet '{sub.name}' ({sub_id}, {sub.cidr_block}, public={sub.is_public}).")
        ref_map[f"{item.logical_id}:{sub.name}"] = sub_id
        ref_map[f"{item.logical_id}:subnet_{idx}"] = sub_id
        record_fn("subnet", sub_id, f"aws_subnet.{sub.name}")
        if sub.is_public:
            public_subnets.append((sub.name, sub_id))

    if public_subnets and igw_id:
        rt_name = f"{cfg.name}-public-rt"
        existing_rt = _gate(
            "stage1:create_route_table",
            "CreateRouteTable",
            "route_table",
            rt_name,
            {"vpc_id": vpc_id},
            f"Creates public route table '{rt_name}' in VPC '{vpc_id}'.",
        )
        if existing_rt:
            pub_rt_id = existing_rt
            emit("ROUTE_TABLE", f"Resuming: reusing already-created route table '{pub_rt_id}'.")
        else:
            rt_resp = ec2_client.create_route_table(
                VpcId=vpc_id,
                TagSpecifications=[{"ResourceType": "route-table", "Tags": _tag_list(rt_name, cfg.tags)}],
            )
            pub_rt_id = rt_resp["RouteTable"]["RouteTableId"]
            if resource_gate is not None:
                resource_gate.mark_created("stage1:create_route_table", pub_rt_id)
        record_fn("route_table", pub_rt_id, f"aws_route_table.{item.logical_id}_public")

        existing_route = _gate(
            "stage1:create_route",
            "CreateRoute",
            "route",
            f"{rt_name}:0.0.0.0/0",
            {"route_table_id": pub_rt_id, "destination_cidr": "0.0.0.0/0", "gateway_id": igw_id},
            f"Creates default IPv4 internet route 0.0.0.0/0 -> '{igw_id}' in route table '{pub_rt_id}'.",
        )
        if not existing_route:
            ec2_client.create_route(RouteTableId=pub_rt_id, DestinationCidrBlock="0.0.0.0/0", GatewayId=igw_id)
            if resource_gate is not None:
                resource_gate.mark_created("stage1:create_route", f"{pub_rt_id}:0.0.0.0/0")

        for sub_name, sub_id in public_subnets:
            assoc_key = f"stage1:associate_route_table:{sub_name}"
            existing_assoc = _gate(
                assoc_key,
                "AssociateRouteTable",
                "route_table_association",
                f"{rt_name}->{sub_name}",
                {"route_table_id": pub_rt_id, "subnet_id": sub_id},
                f"Associates public route table '{pub_rt_id}' with public subnet '{sub_name}' ({sub_id}).",
            )
            if not existing_assoc:
                assoc_resp = ec2_client.associate_route_table(RouteTableId=pub_rt_id, SubnetId=sub_id)
                assoc_id = assoc_resp.get("AssociationId", f"{pub_rt_id}:{sub_id}") if isinstance(assoc_resp, dict) else f"{pub_rt_id}:{sub_id}"
                if resource_gate is not None:
                    resource_gate.mark_created(assoc_key, assoc_id)


def deploy_security_group_item(
    ec2_client: Any,
    item: ServiceResourceItem,
    ref_map: Dict[str, str],
    record_fn: Callable[[str, str, str], None],
    emit: Callable[[str, str], None],
) -> None:
    cfg = SecurityGroupSpec.model_validate(item.config)
    vpc_id = _resolve_ref(cfg.vpc_ref, ref_map) or cfg.vpc_id
    if not vpc_id:
        raise ValueError(
            f"Security Group '{cfg.name}' ({item.logical_id}) requires an explicit vpc_id or vpc_ref. "
            "Silent fallback to the default VPC is disabled."
        )
    kwargs: Dict[str, Any] = {
        "GroupName": cfg.name,
        "Description": cfg.description or "Managed by Cloud-Chat V2",
        "VpcId": vpc_id,
    }

    emit("SECURITY_GROUP", f"Creating security group '{cfg.name}'...")
    resp = ec2_client.create_security_group(**kwargs)
    sg_id = resp["GroupId"]
    ref_map[item.logical_id] = sg_id
    record_fn("security_group", sg_id, f"aws_security_group.{item.logical_id}")
    ec2_client.create_tags(Resources=[sg_id], Tags=_tag_list(cfg.name, cfg.tags))

    if cfg.ingress_rules:
        perms = []
        for r in cfg.ingress_rules:
            safe_cidrs = [c for c in r.cidr_blocks if not (r.from_port in (22, 3389) and c in ("0.0.0.0/0", "::/0"))]
            if safe_cidrs:
                perms.append({
                    "IpProtocol": r.protocol,
                    "FromPort": r.from_port,
                    "ToPort": r.to_port,
                    "IpRanges": [{"CidrIp": c, "Description": r.description or "Allowed ingress"} for c in safe_cidrs],
                })
        if perms:
            ec2_client.authorize_security_group_ingress(GroupId=sg_id, IpPermissions=perms)

    if cfg.egress_rules:
        try:
            ec2_client.revoke_security_group_egress(
                GroupId=sg_id,
                IpPermissions=[{"IpProtocol": "-1", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}],
            )
        except ClientError:
            pass
        eg_perms = [
            {
                "IpProtocol": r.protocol,
                "FromPort": r.from_port,
                "ToPort": r.to_port,
                "IpRanges": [{"CidrIp": c, "Description": r.description or "Allowed egress"} for c in (r.cidr_blocks or ["0.0.0.0/0"])],
            }
            for r in cfg.egress_rules
        ]
        if eg_perms:
            ec2_client.authorize_security_group_egress(GroupId=sg_id, IpPermissions=eg_perms)


def deploy_iam_role_item(
    iam_client: Any,
    item: ServiceResourceItem,
    ref_map: Dict[str, str],
    record_fn: Callable[[str, str, str], None],
    emit: Callable[[str, str], None],
) -> None:
    cfg = IAMRoleSpec.model_validate(item.config)
    trust = {
        "Version": "2012-10-17",
        "Statement": [{"Effect": "Allow", "Principal": {"Service": cfg.assume_role_service}, "Action": "sts:AssumeRole"}],
    }
    emit("IAM", f"Creating IAM role '{cfg.name}' for {cfg.assume_role_service}...")
    create_role_kwargs: Dict[str, Any] = {
        "RoleName": cfg.name,
        "AssumeRolePolicyDocument": json.dumps(trust),
        "Description": cfg.description,
    }
    if cfg.assume_role_service != "lambda.amazonaws.com":
        create_role_kwargs["Tags"] = _tag_list(cfg.name, cfg.tags)
    resp = iam_client.create_role(**create_role_kwargs)
    role_arn = resp.get("Role", {}).get("Arn") or cfg.name
    ref_map[item.logical_id] = role_arn
    ref_map[f"{item.logical_id}:name"] = cfg.name
    record_fn("iam_role", cfg.name, f"aws_iam_role.{item.logical_id}")

    for policy_arn in cfg.managed_policy_arns:
        iam_client.attach_role_policy(RoleName=cfg.name, PolicyArn=policy_arn)
    for pol_name, pol_doc in (cfg.inline_policies or {}).items():
        iam_client.put_role_policy(RoleName=cfg.name, PolicyName=pol_name, PolicyDocument=json.dumps(pol_doc))

    if cfg.create_instance_profile:
        prof_name = f"{cfg.name}-profile"[:64]
        iam_client.create_instance_profile(InstanceProfileName=prof_name)
        record_fn("iam_instance_profile", prof_name, f"aws_iam_instance_profile.{item.logical_id}")
        iam_client.add_role_to_instance_profile(InstanceProfileName=prof_name, RoleName=cfg.name)
        ref_map[f"{item.logical_id}:profile"] = prof_name


def deploy_s3_item(
    s3_client: Any,
    region: str,
    item: ServiceResourceItem,
    ref_map: Dict[str, str],
    record_fn: Callable[[str, str, str], None],
    emit: Callable[[str, str], None],
) -> None:
    cfg = S3BucketSpec.model_validate(item.config)
    if len(cfg.bucket_name) < 3:
        raise ValueError(f"S3 bucket name '{cfg.bucket_name}' must be between 3 and 63 characters.")

    if ref_map.get(item.logical_id) == cfg.bucket_name:
        emit("S3", f"Reusing S3 bucket '{cfg.bucket_name}' already provisioned in this deployment.")
    else:
        emit("S3", f"Creating S3 bucket '{cfg.bucket_name}' in '{region}'...")
        create_kwargs: Dict[str, Any] = {"Bucket": cfg.bucket_name}
        if region != "us-east-1":
            create_kwargs["CreateBucketConfiguration"] = {"LocationConstraint": region}
        try:
            s3_client.create_bucket(**create_kwargs)
        except ClientError as ce:
            code = (ce.response.get("Error") or {}).get("Code", "")
            if code == "BucketAlreadyOwnedByYou":
                emit("S3", f"Bucket '{cfg.bucket_name}' already owned by this account; verifying configuration.")
            elif code == "BucketAlreadyExists":
                raise ValueError(
                    f"S3 bucket name '{cfg.bucket_name}' is already taken globally by another AWS account. "
                    "Please choose a globally unique bucket name."
                ) from ce
            else:
                raise
        ref_map[item.logical_id] = cfg.bucket_name
        record_fn("s3_bucket", cfg.bucket_name, f"aws_s3_bucket.{item.logical_id}")

    if cfg.block_public_access:
        s3_client.put_public_access_block(
            Bucket=cfg.bucket_name,
            PublicAccessBlockConfiguration={
                "BlockPublicAcls": True,
                "IgnorePublicAcls": True,
                "BlockPublicPolicy": True,
                "RestrictPublicBuckets": True,
            },
        )
    if cfg.encrypted:
        s3_client.put_bucket_encryption(
            Bucket=cfg.bucket_name,
            ServerSideEncryptionConfiguration={
                "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
            },
        )
    if cfg.versioning:
        s3_client.put_bucket_versioning(
            Bucket=cfg.bucket_name,
            VersioningConfiguration={"Status": "Enabled"},
        )
    if cfg.tags:
        s3_client.put_bucket_tagging(
            Bucket=cfg.bucket_name,
            Tagging={"TagSet": [{"Key": str(k), "Value": str(v)} for k, v in cfg.tags.items()]},
        )
    if cfg.lifecycle_rules:
        rules_payload = []
        for idx, rule in enumerate(cfg.lifecycle_rules, start=1):
            r_dict: Dict[str, Any] = {
                "ID": rule.id or f"rule-{idx}",
                "Filter": {"Prefix": rule.prefix or ""},
                "Status": rule.status or "Enabled",
            }
            if rule.expiration_days:
                r_dict["Expiration"] = {"Days": rule.expiration_days}
            if rule.transition_days and rule.transition_storage_class:
                r_dict["Transitions"] = [
                    {"Days": rule.transition_days, "StorageClass": rule.transition_storage_class}
                ]
            rules_payload.append(r_dict)
        s3_client.put_bucket_lifecycle_configuration(
            Bucket=cfg.bucket_name,
            LifecycleConfiguration={"Rules": rules_payload},
        )
    emit(
        "S3",
        f"Configured S3 bucket '{cfg.bucket_name}' (region={region}, encrypted={cfg.encrypted}, "
        f"public_block={cfg.block_public_access}, versioning={cfg.versioning}, lifecycle_rules={len(cfg.lifecycle_rules)}).",
    )


def deploy_cloudwatch_item(
    logs_client: Any,
    cw_client: Any,
    item: ServiceResourceItem,
    ref_map: Dict[str, str],
    record_fn: Callable[[str, str, str], None],
    emit: Callable[[str, str], None],
) -> None:
    cfg = CloudWatchLogGroupSpec.model_validate(item.config)
    emit("CLOUDWATCH", f"Creating CloudWatch Log Group '{cfg.log_group_name}'...")
    try:
        lg_kwargs: Dict[str, Any] = {"logGroupName": cfg.log_group_name}
        if cfg.tags:
            lg_kwargs["tags"] = {str(k): str(v) for k, v in cfg.tags.items()}
        logs_client.create_log_group(**lg_kwargs)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") != "ResourceAlreadyExistsException":
            raise
    ref_map[item.logical_id] = cfg.log_group_name
    record_fn("cloudwatch_log_group", cfg.log_group_name, f"aws_cloudwatch_log_group.{item.logical_id}")

    if cfg.retention_in_days is not None:
        logs_client.put_retention_policy(
            logGroupName=cfg.log_group_name,
            retentionInDays=cfg.retention_in_days,
        )

    if cfg.alarm_name and cfg.alarm_metric_name and cfg.alarm_namespace:
        cw_client.put_metric_alarm(
            AlarmName=cfg.alarm_name,
            MetricName=cfg.alarm_metric_name,
            Namespace=cfg.alarm_namespace,
            Statistic="Sum",
            Period=300,
            EvaluationPeriods=1,
            Threshold=cfg.alarm_threshold if cfg.alarm_threshold is not None else 1.0,
            ComparisonOperator="GreaterThanOrEqualToThreshold",
        )
        record_fn("cloudwatch_alarm", cfg.alarm_name, f"aws_cloudwatch_metric_alarm.{item.logical_id}")


def deploy_ecr_item(
    ecr_client: Any,
    item: ServiceResourceItem,
    ref_map: Dict[str, str],
    record_fn: Callable[[str, str, str], None],
    emit: Callable[[str, str], None],
) -> None:
    cfg = ECRRepositorySpec.model_validate(item.config)
    if item.logical_id in ref_map:
        emit("ECR", f"Reusing ECR repository '{cfg.repository_name}' ({ref_map[item.logical_id]}).")
        return

    emit("ECR", f"Creating ECR repository '{cfg.repository_name}'...")
    try:
        ecr_kwargs: Dict[str, Any] = {
            "repositoryName": cfg.repository_name,
            "imageTagMutability": cfg.image_tag_mutability,
            "imageScanningConfiguration": {"scanOnPush": cfg.scan_on_push},
        }
        if cfg.encrypted:
            ecr_kwargs["encryptionConfiguration"] = {"encryptionType": "AES256"}
        if cfg.tags:
            ecr_kwargs["tags"] = _tag_list(cfg.repository_name, cfg.tags)
        resp = ecr_client.create_repository(**ecr_kwargs)
        repo = resp["repository"]
        record_fn("ecr_repository", cfg.repository_name, f"aws_ecr_repository.{item.logical_id}")
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "RepositoryAlreadyExistsException":
            if not cfg.reuse_existing:
                raise ValueError(
                    f"ECR repository '{cfg.repository_name}' already exists. "
                    "Enable reuse_existing=True to reuse it safely, or choose a new repository name."
                ) from e
            desc = ecr_client.describe_repositories(repositoryNames=[cfg.repository_name])
            repo = desc["repositories"][0]
            emit("ECR", f"Reusing existing ECR repository '{cfg.repository_name}'.")
        else:
            raise

    repo_uri = repo.get("repositoryUri") or cfg.repository_name
    ref_map[item.logical_id] = repo_uri
    emit("ECR", f"ECR repository ready: {repo_uri}")


def deploy_rds_item(
    rds_client: Any,
    item: ServiceResourceItem,
    ref_map: Dict[str, str],
    record_fn: Callable[[str, str, str], None],
    emit: Callable[[str, str], None],
    wait_delay: int = 15,
    wait_attempts: int = 20,
) -> None:
    cfg = RDSSpec.model_validate(item.config)
    subnet_ids = _resolve_ref_list(cfg.subnet_refs, ref_map) + list(cfg.subnet_ids or [])
    sg_ids = _resolve_ref_list(cfg.security_group_refs, ref_map) + list(cfg.security_group_ids or [])

    subnet_group_name = None
    if subnet_ids:
        subnet_group_name = f"{cfg.db_identifier}-subnets"
        emit("RDS", f"Creating DB subnet group '{subnet_group_name}'...")
        try:
            rds_client.create_db_subnet_group(
                DBSubnetGroupName=subnet_group_name,
                DBSubnetGroupDescription=f"Subnet group for {cfg.db_identifier}",
                SubnetIds=subnet_ids,
            )
            record_fn("rds_subnet_group", subnet_group_name, f"aws_db_subnet_group.{item.logical_id}")
        except ClientError as ce:
            code = (ce.response.get("Error") or {}).get("Code", "")
            if "AlreadyExists" in code:
                emit("RDS", f"Reusing existing DB subnet group '{subnet_group_name}'.")
                record_fn("rds_subnet_group", subnet_group_name, f"aws_db_subnet_group.{item.logical_id}")
            else:
                raise

    param_group_name = cfg.parameter_group_name
    if cfg.parameters and not param_group_name:
        param_group_name = f"{cfg.db_identifier}-params"
        eng_major = (cfg.engine_version or ("15" if cfg.engine == "postgres" else "8.0")).split(".")[0]
        family = f"{cfg.engine}{eng_major}"
        emit("RDS", f"Creating DB parameter group '{param_group_name}' ({family})...")
        try:
            rds_client.create_db_parameter_group(
                DBParameterGroupName=param_group_name,
                DBParameterGroupFamily=family,
                Description=f"Parameter group for {cfg.db_identifier}",
            )
        except ClientError as ce:
            if "AlreadyExists" not in (ce.response.get("Error") or {}).get("Code", ""):
                raise
        rds_client.modify_db_parameter_group(
            DBParameterGroupName=param_group_name,
            Parameters=[
                {"ParameterName": str(k), "ParameterValue": str(v), "ApplyMethod": "pending-reboot"}
                for k, v in cfg.parameters.items()
            ],
        )

    master_pw = secrets.token_urlsafe(20)
    kwargs: Dict[str, Any] = {
        "DBInstanceIdentifier": cfg.db_identifier,
        "Engine": cfg.engine,
        "DBInstanceClass": cfg.instance_class,
        "AllocatedStorage": cfg.allocated_storage_gb,
        "StorageType": cfg.storage_type,
        "MasterUsername": cfg.master_username,
        "MasterUserPassword": master_pw,
        "PubliclyAccessible": cfg.publicly_accessible,
        "MultiAZ": cfg.multi_az,
        "StorageEncrypted": cfg.storage_encrypted,
        "BackupRetentionPeriod": cfg.backup_retention_period,
        "DeletionProtection": cfg.deletion_protection,
    }
    if cfg.db_name:
        kwargs["DBName"] = cfg.db_name
    if cfg.engine_version:
        kwargs["EngineVersion"] = cfg.engine_version
    if subnet_group_name:
        kwargs["DBSubnetGroupName"] = subnet_group_name
    if param_group_name:
        kwargs["DBParameterGroupName"] = param_group_name
    if sg_ids:
        kwargs["VpcSecurityGroupIds"] = sg_ids
    if cfg.tags:
        kwargs["Tags"] = _tag_list(cfg.db_identifier, cfg.tags)

    if ref_map.get(item.logical_id) == cfg.db_identifier:
        emit("RDS", f"Reusing RDS instance '{cfg.db_identifier}' already provisioned in this deployment.")
    else:
        emit("RDS", f"Creating RDS {cfg.engine} instance '{cfg.db_identifier}' ({cfg.instance_class}, {cfg.storage_type})...")
        rds_client.create_db_instance(**kwargs)
        ref_map[item.logical_id] = cfg.db_identifier
        record_fn("rds_instance", cfg.db_identifier, f"aws_db_instance.{item.logical_id}")

    waiter = rds_client.get_waiter("db_instance_available")
    waiter.wait(
        DBInstanceIdentifier=cfg.db_identifier,
        WaiterConfig={"Delay": wait_delay, "MaxAttempts": wait_attempts},
    )
    emit("RDS", f"RDS instance '{cfg.db_identifier}' is available.")


def deploy_lambda_item(
    lambda_client: Any,
    item: ServiceResourceItem,
    ref_map: Dict[str, str],
    record_fn: Callable[[str, str, str], None],
    emit: Callable[[str, str], None],
    iam_retry_attempts: int = 5,
    iam_retry_delay: float = 2.0,
) -> None:
    import base64
    cfg = LambdaSpec.model_validate(item.config)
    role_arn = _resolve_ref(cfg.role_ref, ref_map) or cfg.role_arn
    if not role_arn:
        raise ValueError(f"Lambda '{cfg.function_name}' requires role_arn or role_ref.")

    kwargs: Dict[str, Any] = {
        "FunctionName": cfg.function_name,
        "Role": role_arn,
        "MemorySize": cfg.memory_size,
        "Timeout": cfg.timeout,
        "Architectures": [cfg.architecture],
        "EphemeralStorage": {"Size": cfg.ephemeral_storage_mb},
    }
    if cfg.description:
        kwargs["Description"] = cfg.description

    zip_bytes: Optional[bytes] = None
    if cfg.image_uri:
        kwargs["PackageType"] = "Image"
        kwargs["Code"] = {"ImageUri": cfg.image_uri}
    elif cfg.zip_bytes_b64:
        zip_bytes = base64.b64decode(cfg.zip_bytes_b64)
        kwargs["Runtime"] = cfg.runtime
        kwargs["Handler"] = cfg.handler
        kwargs["Code"] = {"ZipFile": zip_bytes}
    elif cfg.s3_bucket and cfg.s3_key:
        kwargs["Runtime"] = cfg.runtime
        kwargs["Handler"] = cfg.handler
        kwargs["Code"] = {"S3Bucket": cfg.s3_bucket, "S3Key": cfg.s3_key}
    elif cfg.inline_code:
        mod_name = (cfg.handler.split(".")[0] if "." in cfg.handler else "index") or "index"
        ext = ".js" if cfg.runtime.startswith("nodejs") else ".py"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(f"{mod_name}{ext}", cfg.inline_code)
        zip_bytes = buf.getvalue()
        kwargs["Runtime"] = cfg.runtime
        kwargs["Handler"] = cfg.handler
        kwargs["Code"] = {"ZipFile": zip_bytes}
    else:
        raise ValueError(
            f"Lambda '{cfg.function_name}' requires zip_bytes_b64, inline_code, image_uri, or s3_bucket/s3_key."
        )

    if cfg.environment:
        kwargs["Environment"] = {"Variables": cfg.environment}
    subnet_ids = _resolve_ref_list(cfg.subnet_refs, ref_map) + list(cfg.subnet_ids or [])
    sg_ids = _resolve_ref_list(cfg.security_group_refs, ref_map) + list(cfg.security_group_ids or [])
    if subnet_ids and sg_ids:
        kwargs["VpcConfig"] = {"SubnetIds": subnet_ids, "SecurityGroupIds": sg_ids}
    if cfg.tags:
        kwargs["Tags"] = {str(k): str(v) for k, v in cfg.tags.items()}

    emit("LAMBDA", f"Creating Lambda function '{cfg.function_name}' ({cfg.runtime}, {cfg.architecture})...")
    resp: Dict[str, Any] = {}
    for attempt in range(1, max(1, iam_retry_attempts) + 1):
        try:
            resp = lambda_client.create_function(**kwargs)
            break
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            msg = e.response.get("Error", {}).get("Message", str(e))
            if code == "InvalidParameterValueException" and "role" in msg.lower() and attempt < iam_retry_attempts:
                time.sleep(iam_retry_delay)
                continue
            if code == "ResourceConflictException":
                message = (
                    f"Lambda function '{cfg.function_name}' already exists; "
                    "CREATE-ONLY deployment stopped without modifying it."
                )
                emit("LAMBDA", message)
                raise RuntimeError(message) from e
            raise

    fn_arn = (resp.get("FunctionArn") if isinstance(resp, dict) else None) or cfg.function_name
    ref_map[item.logical_id] = fn_arn
    record_fn("lambda_function", cfg.function_name, f"aws_lambda_function.{item.logical_id}")
    emit("LAMBDA", f"Provisioned Lambda function '{cfg.function_name}' ({fn_arn}).")


def deploy_ecs_item(
    ecs_client: Any,
    region: str,
    item: ServiceResourceItem,
    ref_map: Dict[str, str],
    record_fn: Callable[[str, str, str], None],
    emit: Callable[[str, str], None],
) -> None:
    cfg = ECSSpec.model_validate(item.config)
    image = _resolve_ref(cfg.ecr_ref, ref_map) or cfg.image
    if not image:
        raise ValueError(f"ECS '{cfg.service_name}' requires image or ecr_ref.")
    exec_role = _resolve_ref(cfg.execution_role_ref, ref_map) or cfg.execution_role_arn
    task_role = _resolve_ref(cfg.task_role_ref, ref_map) or cfg.task_role_arn
    log_group = _resolve_ref(cfg.log_group_ref, ref_map) or cfg.log_group_name

    emit("ECS", f"Creating ECS cluster '{cfg.cluster_name}'...")
    cluster_kwargs: Dict[str, Any] = {"clusterName": cfg.cluster_name}
    if cfg.tags:
        cluster_kwargs["tags"] = [{"key": str(k), "value": str(v)} for k, v in cfg.tags.items()]
    ecs_client.create_cluster(**cluster_kwargs)
    record_fn("ecs_cluster", cfg.cluster_name, f"aws_ecs_cluster.{item.logical_id}")

    container_def: Dict[str, Any] = {
        "name": cfg.container_name,
        "image": image,
        "essential": True,
        "portMappings": [{"containerPort": cfg.container_port, "protocol": "tcp"}],
    }
    if cfg.environment:
        container_def["environment"] = [
            {"name": str(k), "value": str(v)} for k, v in cfg.environment.items()
        ]
    if cfg.health_check:
        container_def["healthCheck"] = cfg.health_check
    if log_group:
        container_def["logConfiguration"] = {
            "logDriver": "awslogs",
            "options": {
                "awslogs-group": log_group,
                "awslogs-region": region,
                "awslogs-stream-prefix": cfg.container_name,
            },
        }

    td_kwargs: Dict[str, Any] = {
        "family": cfg.task_family,
        "networkMode": "awsvpc",
        "requiresCompatibilities": ["FARGATE"],
        "cpu": cfg.cpu,
        "memory": cfg.memory,
        "containerDefinitions": [container_def],
    }
    if exec_role:
        td_kwargs["executionRoleArn"] = exec_role
    if task_role:
        td_kwargs["taskRoleArn"] = task_role
    if cfg.tags:
        td_kwargs["tags"] = [{"key": str(k), "value": str(v)} for k, v in cfg.tags.items()]
    td_resp = ecs_client.register_task_definition(**td_kwargs)
    td_arn = td_resp.get("taskDefinition", {}).get("taskDefinitionArn") or cfg.task_family
    if td_arn:
        record_fn("ecs_task_definition", td_arn, f"aws_ecs_task_definition.{item.logical_id}")

    subnet_ids = _resolve_ref_list(cfg.subnet_refs, ref_map) + list(cfg.subnet_ids or [])
    sg_ids = _resolve_ref_list(cfg.security_group_refs, ref_map) + list(cfg.security_group_ids or [])
    tg_arn = None
    if cfg.target_group_ref:
        tg_arn = _resolve_ref(f"{cfg.target_group_ref}:tg", ref_map) or _resolve_ref(cfg.target_group_ref, ref_map)
    elif cfg.target_group_arn:
        tg_arn = cfg.target_group_arn

    if subnet_ids:
        net_cfg: Dict[str, Any] = {
            "awsvpcConfiguration": {
                "subnets": subnet_ids,
                "assignPublicIp": "ENABLED" if cfg.assign_public_ip else "DISABLED",
            }
        }
        if sg_ids:
            net_cfg["awsvpcConfiguration"]["securityGroups"] = sg_ids
        svc_kwargs: Dict[str, Any] = {
            "cluster": cfg.cluster_name,
            "serviceName": cfg.service_name,
            "taskDefinition": td_arn,
            "desiredCount": cfg.desired_count,
            "launchType": "FARGATE",
            "networkConfiguration": net_cfg,
        }
        if tg_arn:
            svc_kwargs["loadBalancers"] = [
                {
                    "targetGroupArn": tg_arn,
                    "containerName": cfg.load_balancer_container_name or cfg.container_name,
                    "containerPort": cfg.load_balancer_container_port or cfg.container_port,
                }
            ]
        if cfg.tags:
            svc_kwargs["tags"] = [{"key": str(k), "value": str(v)} for k, v in cfg.tags.items()]
        ecs_client.create_service(**svc_kwargs)
        record_fn("ecs_service", f"{cfg.cluster_name}/{cfg.service_name}", f"aws_ecs_service.{item.logical_id}")
        svc_desc = ecs_client.describe_services(cluster=cfg.cluster_name, services=[cfg.service_name])
        svc_status = "ACTIVE"
        if isinstance(svc_desc, dict) and svc_desc.get("services"):
            svc_status = svc_desc["services"][0].get("status", "ACTIVE")
        emit("ECS", f"Created ECS Fargate service '{cfg.service_name}' in cluster '{cfg.cluster_name}' (status={svc_status}).")


def deploy_alb_item(
    elbv2_client: Any,
    item: ServiceResourceItem,
    ref_map: Dict[str, str],
    record_fn: Callable[[str, str, str], None],
    emit: Callable[[str, str], None],
) -> None:
    cfg = ALBSpec.model_validate(item.config)
    vpc_id = _resolve_ref(cfg.vpc_ref, ref_map) or cfg.vpc_id
    if not vpc_id:
        raise ValueError(f"ALB '{cfg.name}' requires vpc_id or vpc_ref.")
    subnet_ids = _resolve_ref_list(cfg.subnet_refs, ref_map) + list(cfg.subnet_ids or [])
    if len(subnet_ids) < 2:
        raise ValueError(f"ALB '{cfg.name}' requires at least 2 subnets across 2 Availability Zones.")
    sg_ids = _resolve_ref_list(cfg.security_group_refs, ref_map) + list(cfg.security_group_ids or [])

    # 1. Create Target Group(s)
    tg_arns: Dict[str, str] = {}
    default_tg_arn: Optional[str] = None
    for tg in cfg.target_groups:
        emit("ALB", f"Creating target group '{tg.name}' ({tg.protocol}:{tg.port}, target_type={tg.target_type})...")
        tg_kwargs: Dict[str, Any] = {
            "Name": tg.name,
            "Protocol": tg.protocol,
            "Port": tg.port,
            "VpcId": vpc_id,
            "TargetType": tg.target_type,
            "HealthCheckProtocol": tg.health_check_protocol,
            "HealthCheckPath": tg.health_check_path,
            "HealthCheckIntervalSeconds": tg.health_check_interval_seconds,
            "HealthCheckTimeoutSeconds": tg.health_check_timeout_seconds,
            "HealthyThresholdCount": tg.healthy_threshold_count,
            "UnhealthyThresholdCount": tg.unhealthy_threshold_count,
        }
        if cfg.tags:
            tg_kwargs["Tags"] = _tag_list(tg.name, cfg.tags)
        tg_resp = elbv2_client.create_target_group(**tg_kwargs)
        tg_arn = tg_resp["TargetGroups"][0]["TargetGroupArn"]
        tg_arns[tg.name] = tg_arn
        if default_tg_arn is None:
            default_tg_arn = tg_arn
        ref_map[f"{item.logical_id}:tg:{tg.name}"] = tg_arn
        record_fn("alb_target_group", tg_arn, f"aws_lb_target_group.{tg.name}")

    if default_tg_arn:
        ref_map[f"{item.logical_id}:tg"] = default_tg_arn

    # 2. Create Application Load Balancer
    emit("ALB", f"Creating Application Load Balancer '{cfg.name}' (scheme={cfg.scheme})...")
    lb_kwargs: Dict[str, Any] = {
        "Name": cfg.name,
        "Subnets": subnet_ids,
        "Scheme": cfg.scheme,
        "Type": "application",
        "IpAddressType": cfg.ip_address_type,
    }
    if sg_ids:
        lb_kwargs["SecurityGroups"] = sg_ids
    if cfg.tags:
        lb_kwargs["Tags"] = _tag_list(cfg.name, cfg.tags)
    lb_resp = elbv2_client.create_load_balancer(**lb_kwargs)
    lb_obj = lb_resp["LoadBalancers"][0]
    lb_arn = lb_obj["LoadBalancerArn"]
    dns_name = lb_obj.get("DNSName", "")
    ref_map[item.logical_id] = lb_arn
    ref_map[f"{item.logical_id}:dns"] = dns_name
    record_fn("alb", lb_arn, f"aws_lb.{item.logical_id}")

    # 3. Create Listener(s) and optional Listener Rules
    for idx, lst in enumerate(cfg.listeners, start=1):
        target_arn = tg_arns.get(lst.target_group_name or "") or default_tg_arn
        if not target_arn:
            raise ValueError(f"ALB '{cfg.name}' listener {lst.protocol}:{lst.port} has no target group.")
        lst_kwargs: Dict[str, Any] = {
            "LoadBalancerArn": lb_arn,
            "Protocol": lst.protocol,
            "Port": lst.port,
            "DefaultActions": [{"Type": "forward", "TargetGroupArn": target_arn}],
        }
        if lst.protocol == "HTTPS" and lst.certificate_arn:
            lst_kwargs["Certificates"] = [{"CertificateArn": lst.certificate_arn}]
        lst_resp = elbv2_client.create_listener(**lst_kwargs)
        lst_arn = lst_resp["Listeners"][0]["ListenerArn"]
        record_fn("alb_listener", lst_arn, f"aws_lb_listener.{item.logical_id}_{idx}")

        for r_idx, rule in enumerate(lst.rules, start=1):
            conditions = []
            if rule.path_patterns:
                conditions.append({"Field": "path-pattern", "Values": list(rule.path_patterns)})
            if rule.host_headers:
                conditions.append({"Field": "host-header", "Values": list(rule.host_headers)})
            rule_tg = tg_arns.get(rule.target_group_name or "") or target_arn
            if conditions:
                rule_resp = elbv2_client.create_rule(
                    ListenerArn=lst_arn,
                    Conditions=conditions,
                    Priority=rule.priority,
                    Actions=[{"Type": "forward", "TargetGroupArn": rule_tg}],
                )
                rule_arn = rule_resp["Rules"][0]["RuleArn"]
                record_fn("alb_listener_rule", rule_arn, f"aws_lb_listener_rule.{item.logical_id}_{idx}_{r_idx}")

    # 4. Describe ALB to confirm state and DNS
    desc = elbv2_client.describe_load_balancers(LoadBalancerArns=[lb_arn])
    if isinstance(desc, dict) and desc.get("LoadBalancers"):
        lb_desc = desc["LoadBalancers"][0]
        dns_name = lb_desc.get("DNSName") or dns_name
        ref_map[f"{item.logical_id}:dns"] = dns_name
        state = (lb_desc.get("State") or {}).get("Code", "active")
        emit("ALB", f"ALB '{cfg.name}' provisioned (state={state}, dns={dns_name}).")


# Reverse dependency cleanup order (most dependent -> foundational)
CLEANUP_ORDER = [
    "ecs_service",
    "ecs_task_definition",
    "ecs_cluster",
    "alb_listener_rule",
    "alb_listener",
    "alb",
    "alb_target_group",
    "lambda_function",
    "ec2_instance",
    "rds_instance",
    "rds_subnet_group",
    "ecr_repository",
    "s3_bucket",
    "cloudwatch_alarm",
    "cloudwatch_log_group",
    "security_group",
    "iam_instance_profile",
    "iam_role",
    "route_table",
    "internet_gateway",
    "subnet",
    "vpc",
]


def infer_resource_type(resource_id: str) -> str:
    if resource_id.startswith("i-"):
        return "ec2_instance"
    if resource_id.startswith("sg-"):
        return "security_group"
    if resource_id.startswith("vpc-"):
        return "vpc"
    if resource_id.startswith("subnet-"):
        return "subnet"
    if resource_id.startswith("igw-"):
        return "internet_gateway"
    if resource_id.startswith("rtb-"):
        return "route_table"
    if "-profile-" in resource_id or resource_id.endswith("-profile"):
        return "iam_instance_profile"
    if "-role-" in resource_id or resource_id.endswith("-role"):
        return "iam_role"
    if resource_id.startswith("/"):
        return "cloudwatch_log_group"
    if ":listener-rule/" in resource_id:
        return "alb_listener_rule"
    if ":listener/" in resource_id:
        return "alb_listener"
    if ":loadbalancer/app/" in resource_id:
        return "alb"
    if ":targetgroup/" in resource_id:
        return "alb_target_group"
    return "unknown"


def cleanup_resources(
    resources_to_delete: List[Dict[str, str]],
    get_client_fn: Callable[[str], Any],
    emit: Optional[Callable[[str, str], None]] = None,
    allow_bucket_force_empty: bool = True,
    allow_rds_delete: bool = True,
    rds_skip_final_snapshot: bool = True,
    rds_final_snapshot_id: Optional[str] = None,
    allow_ecr_force_delete: bool = True,
) -> List[Dict[str, Any]]:
    """Deletes tracked AWS resources in strict reverse dependency order."""
    order_idx = {rtype: i for i, rtype in enumerate(CLEANUP_ORDER)}
    sorted_res = sorted(
        resources_to_delete,
        key=lambda r: order_idx.get(r.get("type", "unknown"), 999),
    )

    results: List[Dict[str, Any]] = []
    for res in sorted_res:
        rtype = res.get("type", "unknown")
        rid = res.get("id", "")
        if not rid or rtype == "unknown":
            results.append({"type": rtype, "id": rid, "status": "SKIPPED", "error": "Unknown resource type"})
            continue

        try:
            if rtype == "ecs_service":
                ecs = get_client_fn("ecs")
                cluster, svc = rid.split("/", 1) if "/" in rid else ("default", rid)
                ecs.update_service(cluster=cluster, service=svc, desiredCount=0)
                ecs.delete_service(cluster=cluster, service=svc, force=True)
            elif rtype == "ecs_task_definition":
                get_client_fn("ecs").deregister_task_definition(taskDefinition=rid)
            elif rtype == "ecs_cluster":
                ecs = get_client_fn("ecs")
                svcs_resp = ecs.list_services(cluster=rid)
                tasks_resp = ecs.list_tasks(cluster=rid)
                has_svcs = isinstance(svcs_resp, dict) and bool(svcs_resp.get("serviceArns"))
                has_tasks = isinstance(tasks_resp, dict) and bool(tasks_resp.get("taskArns"))
                if has_svcs or has_tasks:
                    msg = f"ECS cluster '{rid}' is not empty (contains active services or tasks)."
                    if emit:
                        emit("CLEANUP", f"BLOCKED: {msg}")
                    results.append({"type": rtype, "id": rid, "status": "BLOCKED", "error": msg})
                    continue
                ecs.delete_cluster(cluster=rid)
            elif rtype == "alb_listener_rule":
                get_client_fn("elbv2").delete_rule(RuleArn=rid)
            elif rtype == "alb_listener":
                get_client_fn("elbv2").delete_listener(ListenerArn=rid)
            elif rtype == "alb":
                get_client_fn("elbv2").delete_load_balancer(LoadBalancerArn=rid)
            elif rtype == "alb_target_group":
                get_client_fn("elbv2").delete_target_group(TargetGroupArn=rid)
            elif rtype == "lambda_function":
                get_client_fn("lambda").delete_function(FunctionName=rid)
            elif rtype == "ec2_instance":
                ec2 = get_client_fn("ec2")
                ec2.terminate_instances(InstanceIds=[rid])
                ec2.get_waiter("instance_terminated").wait(InstanceIds=[rid], WaiterConfig={"Delay": 5, "MaxAttempts": 18})
            elif rtype == "rds_instance":
                rds = get_client_fn("rds")
                desc_resp = rds.describe_db_instances(DBInstanceIdentifier=rid)
                dbs = desc_resp.get("DBInstances", []) if isinstance(desc_resp, dict) else []
                if dbs and isinstance(dbs[0], dict) and dbs[0].get("DeletionProtection") is True:
                    msg = (
                        f"RDS instance '{rid}' has DeletionProtection enabled. "
                        "Disable deletion protection explicitly before cleanup."
                    )
                    if emit:
                        emit("CLEANUP", f"BLOCKED: {msg}")
                    results.append({"type": rtype, "id": rid, "status": "BLOCKED", "error": msg})
                    continue
                if not allow_rds_delete:
                    msg = (
                        f"RDS instance '{rid}' cleanup blocked: explicit confirmation of final snapshot "
                        "or skip-final-snapshot is required before deleting database data."
                    )
                    if emit:
                        emit("CLEANUP", f"BLOCKED: {msg}")
                    results.append({"type": rtype, "id": rid, "status": "BLOCKED", "error": msg})
                    continue
                del_kwargs: Dict[str, Any] = {"DBInstanceIdentifier": rid}
                if rds_final_snapshot_id:
                    del_kwargs["SkipFinalSnapshot"] = False
                    del_kwargs["FinalDBSnapshotIdentifier"] = rds_final_snapshot_id
                else:
                    del_kwargs["SkipFinalSnapshot"] = bool(rds_skip_final_snapshot)
                rds.delete_db_instance(**del_kwargs)
                rds.get_waiter("db_instance_deleted").wait(DBInstanceIdentifier=rid, WaiterConfig={"Delay": 15, "MaxAttempts": 20})
            elif rtype == "rds_subnet_group":
                get_client_fn("rds").delete_db_subnet_group(DBSubnetGroupName=rid)
            elif rtype == "ecr_repository":
                ecr = get_client_fn("ecr")
                if not allow_ecr_force_delete:
                    imgs = ecr.list_images(repositoryName=rid, maxResults=1)
                    if isinstance(imgs, dict) and bool(imgs.get("imageIds")):
                        msg = (
                            f"ECR repository '{rid}' contains images; force-deletion is blocked "
                            "without explicit confirmation."
                        )
                        if emit:
                            emit("CLEANUP", f"BLOCKED: {msg}")
                        results.append({"type": rtype, "id": rid, "status": "BLOCKED", "error": msg})
                        continue
                    ecr.delete_repository(repositoryName=rid, force=False)
                else:
                    ecr.delete_repository(repositoryName=rid, force=True)
            elif rtype == "s3_bucket":
                s3 = get_client_fn("s3")
                if not allow_bucket_force_empty:
                    ver_check = s3.list_object_versions(Bucket=rid, MaxKeys=1)
                    obj_check = s3.list_objects_v2(Bucket=rid, MaxKeys=1)
                    has_versions = isinstance(ver_check, dict) and bool(
                        ver_check.get("Versions") or ver_check.get("DeleteMarkers")
                    )
                    has_objects = isinstance(obj_check, dict) and bool(obj_check.get("Contents"))
                    if has_versions or has_objects:
                        msg = (
                            f"Bucket '{rid}' contains objects or versions; force-deletion of user data is blocked. "
                            "Empty the bucket explicitly before cleanup."
                        )
                        if emit:
                            emit("CLEANUP", f"BLOCKED: {msg}")
                        results.append({"type": rtype, "id": rid, "status": "BLOCKED", "error": msg})
                        continue

                # 1. Paginated deletion of all object versions & delete markers (for versioned buckets)
                ver_kwargs: Dict[str, Any] = {"Bucket": rid}
                while True:
                    ver_resp = s3.list_object_versions(**ver_kwargs)
                    if not isinstance(ver_resp, dict):
                        break
                    to_del = [
                        {"Key": v["Key"], "VersionId": v["VersionId"]}
                        for v in ver_resp.get("Versions", [])
                        if v.get("Key") and v.get("VersionId")
                    ] + [
                        {"Key": m["Key"], "VersionId": m["VersionId"]}
                        for m in ver_resp.get("DeleteMarkers", [])
                        if m.get("Key") and m.get("VersionId")
                    ]
                    if to_del:
                        for i in range(0, len(to_del), 1000):
                            s3.delete_objects(Bucket=rid, Delete={"Objects": to_del[i:i + 1000]})
                    if not ver_resp.get("IsTruncated"):
                        break
                    if ver_resp.get("NextKeyMarker"):
                        ver_kwargs["KeyMarker"] = ver_resp["NextKeyMarker"]
                    if ver_resp.get("NextVersionIdMarker"):
                        ver_kwargs["VersionIdMarker"] = ver_resp["NextVersionIdMarker"]

                # 2. Paginated deletion of any remaining unversioned objects
                list_kwargs: Dict[str, Any] = {"Bucket": rid}
                while True:
                    obj_resp = s3.list_objects_v2(**list_kwargs)
                    if not isinstance(obj_resp, dict):
                        break
                    objs = [{"Key": o["Key"]} for o in obj_resp.get("Contents", []) if o.get("Key")]
                    if objs:
                        for i in range(0, len(objs), 1000):
                            s3.delete_objects(Bucket=rid, Delete={"Objects": objs[i:i + 1000]})
                    if not obj_resp.get("IsTruncated") or not obj_resp.get("NextContinuationToken"):
                        break
                    list_kwargs["ContinuationToken"] = obj_resp["NextContinuationToken"]

                s3.delete_bucket(Bucket=rid)
            elif rtype == "cloudwatch_alarm":
                get_client_fn("cloudwatch").delete_alarms(AlarmNames=[rid])
            elif rtype == "cloudwatch_log_group":
                get_client_fn("logs").delete_log_group(logGroupName=rid)
            elif rtype == "security_group":
                get_client_fn("ec2").delete_security_group(GroupId=rid)
            elif rtype == "iam_instance_profile":
                iam = get_client_fn("iam")
                prof = iam.get_instance_profile(InstanceProfileName=rid).get("InstanceProfile", {})
                for role in prof.get("Roles", []):
                    iam.remove_role_from_instance_profile(InstanceProfileName=rid, RoleName=role["RoleName"])
                iam.delete_instance_profile(InstanceProfileName=rid)
            elif rtype == "iam_role":
                iam = get_client_fn("iam")
                for pol in iam.list_attached_role_policies(RoleName=rid).get("AttachedPolicies", []):
                    iam.detach_role_policy(RoleName=rid, PolicyArn=pol["PolicyArn"])
                for inl in iam.list_role_policies(RoleName=rid).get("PolicyNames", []):
                    iam.delete_role_policy(RoleName=rid, PolicyName=inl)
                iam.delete_role(RoleName=rid)
            elif rtype == "route_table":
                ec2 = get_client_fn("ec2")
                rts = ec2.describe_route_tables(RouteTableIds=[rid]).get("RouteTables", [])
                for rt in rts:
                    for assoc in rt.get("Associations", []):
                        if not assoc.get("Main") and assoc.get("RouteTableAssociationId"):
                            ec2.disassociate_route_table(AssociationId=assoc["RouteTableAssociationId"])
                ec2.delete_route_table(RouteTableId=rid)
            elif rtype == "internet_gateway":
                ec2 = get_client_fn("ec2")
                igws = ec2.describe_internet_gateways(InternetGatewayIds=[rid]).get("InternetGateways", [])
                for igw in igws:
                    for att in igw.get("Attachments", []):
                        if att.get("VpcId"):
                            ec2.detach_internet_gateway(InternetGatewayId=rid, VpcId=att["VpcId"])
                ec2.delete_internet_gateway(InternetGatewayId=rid)
            elif rtype == "subnet":
                get_client_fn("ec2").delete_subnet(SubnetId=rid)
            elif rtype == "vpc":
                get_client_fn("ec2").delete_vpc(VpcId=rid)

            if emit:
                emit("CLEANUP", f"Deleted {rtype} '{rid}'.")
            results.append({"type": rtype, "id": rid, "status": "DELETED", "error": None})
        except (WaiterError, ClientError, BotoCoreError, Exception) as e:
            err_code = ""
            if isinstance(e, ClientError):
                err_code = (e.response.get("Error") or {}).get("Code", "")
            not_found_codes = {
                "InvalidInstanceID.NotFound",
                "InvalidGroup.NotFound",
                "NoSuchEntity",
                "InvalidSubnetID.NotFound",
                "InvalidVpcID.NotFound",
                "InvalidRouteTableID.NotFound",
                "InvalidInternetGatewayID.NotFound",
                "ResourceNotFoundException",
                "NoSuchBucket",
                "DBInstanceNotFound",
                "DBSubnetGroupNotFoundFault",
                "RepositoryNotFoundException",
                "LoadBalancerNotFound",
                "ListenerNotFound",
                "TargetGroupNotFound",
                "RuleNotFound",
            }
            if err_code in not_found_codes:
                if emit:
                    emit("CLEANUP", f"Already absent in AWS ({err_code}): {rtype} '{rid}'.")
                results.append({"type": rtype, "id": rid, "status": "ALREADY_DELETED", "error": None})
            else:
                err_str = str(e)
                if emit:
                    emit("CLEANUP", f"Failed to delete {rtype} '{rid}': {err_str}")
                results.append({"type": rtype, "id": rid, "status": "FAILED", "error": err_str})

    return results
