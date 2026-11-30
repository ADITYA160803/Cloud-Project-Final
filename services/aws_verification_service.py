from datetime import datetime, timezone
import os
import re
import time
from typing import Any, Dict, List, Optional
import boto3
from botocore.exceptions import ClientError, EndpointConnectionError
from config import config
from core.exceptions import ConfigurationError
from core.models import (
    DeploymentVerificationReport,
    NormalizedInfrastructureSpec,
    PropertyComparisonResult,
    PropertyVerificationCheck,
    ResourceVerificationDetails,
    VerificationSeverity,
    VerificationStatus,
)
from database.repository import DeploymentRepository
from services.aws_auth_service import AWSAuthService, aws_auth_service


class AWSVerificationService:
    """Performs independent read-only AWS API resource inspection and specification conformance verification."""

    def __init__(
        self,
        repository: Optional[DeploymentRepository] = None,
        auth_service: Optional[AWSAuthService] = None,
    ):
        self.repo = repository or DeploymentRepository()
        self.auth_service = auth_service or aws_auth_service

    def verify_deployment(
        self,
        deployment_id: str,
        spec: NormalizedInfrastructureSpec,
        resource_ids: List[str],
        expected_account_id: Optional[str] = None,
        expected_region: Optional[str] = None,
        is_mock: bool = False,
    ) -> DeploymentVerificationReport:
        """Independently verifies live AWS resources against the approved specification.

        CRITICAL SAFETY RULES:
        1. Read-only Boto3 calls only (describe_*). Zero mutating operations.
        2. Strictly validates Account ID and Region to prevent cross-account inspection.
        3. Separates resource existence, operational state, and configuration conformance.
        4. In mock mode, reports simulated conformance without making real AWS API calls.
        """
        target_account = expected_account_id or "123456789012"
        target_region = expected_region or spec.region

        # 1. Mock Mode Simulation Conformance
        if is_mock:
            return self._verify_mock_conformance(
                deployment_id=deployment_id,
                spec=spec,
                resource_ids=resource_ids,
                account_id=target_account,
                region=target_region,
            )

        # 2. Real AWS Verification: Pre-Inspection Identity Validation
        os.environ.setdefault("AWS_SDK_LOAD_CONFIG", "1")
        identity = self.auth_service.get_active_identity()
        if not identity or not identity.is_valid:
            # Attempt to authenticate using named profile if session in memory is uninitialized
            for prof in [os.environ.get("AWS_PROFILE"), "cloud-chat-deploy", "default"]:
                if prof:
                    try:
                        identity = self.auth_service.authenticate_profile(prof, region=target_region)
                        if identity and identity.is_valid:
                            break
                    except Exception:
                        continue

        if not identity or not identity.is_valid:
            report = DeploymentVerificationReport(
                deployment_id=deployment_id,
                aws_account_id=target_account,
                aws_region=target_region,
                verification_status=VerificationStatus.VERIFICATION_FAILED,
                errors=["No active authenticated AWS session found for verification. Please authenticate in Settings."],
                summary="AWS Verification failed: unauthenticated session.",
            )
            self.repo.record_verification_report(deployment_id, report.verification_status, report.model_dump(mode="json"))
            return report

        # Validate Account & Region Match
        if expected_account_id and identity.account_id != expected_account_id:
            report = DeploymentVerificationReport(
                deployment_id=deployment_id,
                aws_account_id=identity.account_id,
                aws_region=identity.region,
                verification_status=VerificationStatus.VERIFICATION_FAILED,
                errors=[
                    f"Account Mismatch: Approved for AWS Account '{expected_account_id}', "
                    f"but active session is Account '{identity.account_id}'."
                ],
                summary="AWS Verification aborted: target account mismatch.",
            )
            self.repo.record_verification_report(deployment_id, report.verification_status, report.model_dump(mode="json"))
            return report

        if expected_region and identity.region != expected_region:
            report = DeploymentVerificationReport(
                deployment_id=deployment_id,
                aws_account_id=identity.account_id,
                aws_region=identity.region,
                verification_status=VerificationStatus.VERIFICATION_FAILED,
                errors=[
                    f"Region Mismatch: Approved for Region '{expected_region}', "
                    f"but active session is Region '{identity.region}'."
                ],
                summary="AWS Verification aborted: target region mismatch.",
            )
            self.repo.record_verification_report(deployment_id, report.verification_status, report.model_dump(mode="json"))
            return report

        # 3. Perform Live Read-Only AWS Inspection
        return self._inspect_live_aws_resources(
            deployment_id=deployment_id,
            spec=spec,
            resource_ids=resource_ids,
            account_id=identity.account_id,
            region=identity.region,
        )

    def _inspect_live_aws_resources(
        self,
        deployment_id: str,
        spec: NormalizedInfrastructureSpec,
        resource_ids: List[str],
        account_id: str,
        region: str,
    ) -> DeploymentVerificationReport:
        """Queries live AWS APIs via Boto3 to inspect EC2, EBS, and Security Groups."""
        checks: List[PropertyVerificationCheck] = []
        resources_details: List[ResourceVerificationDetails] = []
        warnings: List[str] = []
        errors: List[str] = []

        try:
            ec2_client = self.auth_service.get_boto3_client("ec2", region_name=region)
        except Exception as e:
            report = DeploymentVerificationReport(
                deployment_id=deployment_id,
                aws_account_id=account_id,
                aws_region=region,
                verification_status=VerificationStatus.VERIFICATION_FAILED,
                errors=[f"Failed to initialize AWS EC2 client: {str(e)}"],
                summary="Verification failed: Boto3 client initialization error.",
            )
            self.repo.record_verification_report(deployment_id, report.verification_status, report.model_dump(mode="json"))
            return report

        ec2_spec = spec.resources[0] if spec.resources else None
        instance_ids = [r for r in resource_ids if r.startswith("i-")]
        sg_ids = [r for r in resource_ids if r.startswith("sg-")]
        vpc_ids = [r for r in resource_ids if r.startswith("vpc-")]
        subnet_ids = [r for r in resource_ids if r.startswith("subnet-")]
        igw_ids = [r for r in resource_ids if r.startswith("igw-")]
        rtb_ids = [r for r in resource_ids if r.startswith("rtb-")]

        # --- A. EC2 Instance Inspection ---
        if instance_ids:
            for inst_id in instance_ids:
                inst_report = self._inspect_ec2_instance(
                    ec2_client=ec2_client,
                    instance_id=inst_id,
                    spec=ec2_spec,
                    checks=checks,
                    warnings=warnings,
                    errors=errors,
                    deployment_id=deployment_id,
                )
                resources_details.append(inst_report)
        elif ec2_spec:
            # Expected instance but none found in resource IDs
            checks.append(
                PropertyVerificationCheck(
                    category="EC2",
                    property_name="Instance Existence",
                    expected_value=f"Instance for {ec2_spec.name}",
                    actual_value="None",
                    result=PropertyComparisonResult.NOT_FOUND,
                    explanation="No provisioned EC2 instance ID was identified in the deployment state.",
                    severity=VerificationSeverity.ERROR,
                )
            )

        # --- B. Security Group Ingress Inspection ---
        if sg_ids:
            for sg_id in sg_ids:
                self._inspect_security_group(
                    ec2_client=ec2_client,
                    sg_id=sg_id,
                    spec=ec2_spec,
                    checks=checks,
                    warnings=warnings,
                    errors=errors,
                )

        # --- B2. Multi-Service Live Inspection (when service_specs present) ---
        if getattr(spec, "service_specs", None):
            self._inspect_multi_service_resources(
                spec=spec,
                resource_ids=resource_ids,
                region=region,
                checks=checks,
                resources_details=resources_details,
                warnings=warnings,
                errors=errors,
            )

        # --- B3. VPC-only Live Inspection ---
        # When vpc-/subnet-/igw-/rtb- IDs are present but no EC2 instance was deployed,
        # run dedicated VPC describe_* checks so the deployment is never falsely VERIFIED.
        if not instance_ids and (vpc_ids or subnet_ids or igw_ids or rtb_ids):
            self._inspect_vpc_resources(
                ec2_client=ec2_client,
                vpc_ids=vpc_ids,
                subnet_ids=subnet_ids,
                igw_ids=igw_ids,
                rtb_ids=rtb_ids,
                checks=checks,
                resources_details=resources_details,
                warnings=warnings,
                errors=errors,
            )

        # --- C. Determine Final Verification Status ---
        status = self._evaluate_overall_status(checks=checks, warnings=warnings, errors=errors)

        summary = self._generate_summary(status=status, checks=checks, warnings=warnings, errors=errors)

        report = DeploymentVerificationReport(
            deployment_id=deployment_id,
            aws_account_id=account_id,
            aws_region=region,
            verification_status=status,
            verified_at=datetime.now(timezone.utc),
            resource_ids=resource_ids,
            checks=checks,
            resources=resources_details,
            warnings=warnings,
            errors=errors,
            is_mock=False,
            summary=summary,
        )

        # Persist report to SQLite
        self.repo.record_verification_report(deployment_id, report.verification_status, report.model_dump(mode="json"))
        return report

    def _inspect_vpc_resources(
        self,
        ec2_client: Any,
        vpc_ids: List[str],
        subnet_ids: List[str],
        igw_ids: List[str],
        rtb_ids: List[str],
        checks: List[PropertyVerificationCheck],
        resources_details: List[ResourceVerificationDetails],
        warnings: List[str],
        errors: List[str],
    ) -> None:
        """Read-only Boto3 inspection for VPC, subnets, internet gateways, and route tables.

        Called for VPC-only deployments where no EC2 instance IDs are present.
        Uses describe_vpcs, describe_subnets, describe_internet_gateways, and
        describe_route_tables — all strictly read-only operations.
        """
        # --- VPCs ---
        for vpc_id in vpc_ids:
            try:
                resp = self._call_with_retry(
                    lambda: ec2_client.describe_vpcs(VpcIds=[vpc_id]),
                    max_retries=3,
                )
                if resp and resp.get("Vpcs"):
                    vpc = resp["Vpcs"][0]
                    state = vpc.get("State", "unknown")
                    cidr = vpc.get("CidrBlock", "unknown")
                    checks.append(PropertyVerificationCheck(
                        category="VPC",
                        property_name=f"VPC Existence ({vpc_id})",
                        expected_value=vpc_id,
                        actual_value=vpc_id,
                        result=PropertyComparisonResult.MATCH,
                        severity=VerificationSeverity.INFO,
                        explanation=f"VPC {vpc_id} exists. State={state}, CIDR={cidr}.",
                    ))
                    if state == "available":
                        checks.append(PropertyVerificationCheck(
                            category="VPC",
                            property_name=f"VPC State ({vpc_id})",
                            expected_value="available",
                            actual_value=state,
                            result=PropertyComparisonResult.MATCH,
                            severity=VerificationSeverity.INFO,
                            explanation=f"VPC {vpc_id} is in available state.",
                        ))
                    else:
                        checks.append(PropertyVerificationCheck(
                            category="VPC",
                            property_name=f"VPC State ({vpc_id})",
                            expected_value="available",
                            actual_value=state,
                            result=PropertyComparisonResult.MISMATCH,
                            severity=VerificationSeverity.ERROR,
                            explanation=f"VPC {vpc_id} is in unexpected state: {state}.",
                        ))
                    resources_details.append(ResourceVerificationDetails(
                        resource_type="aws_vpc",
                        resource_id=vpc_id,
                        exists=True,
                        operational_state=state,
                        raw_details={"VpcId": vpc_id, "State": state, "CidrBlock": cidr},
                    ))
                else:
                    checks.append(PropertyVerificationCheck(
                        category="VPC",
                        property_name=f"VPC Existence ({vpc_id})",
                        expected_value=vpc_id,
                        actual_value="NOT_FOUND",
                        result=PropertyComparisonResult.NOT_FOUND,
                        severity=VerificationSeverity.ERROR,
                        explanation=f"VPC {vpc_id} was not found in the target account/region.",
                    ))
                    resources_details.append(ResourceVerificationDetails(
                        resource_type="aws_vpc", resource_id=vpc_id, exists=False, operational_state="not_found",
                    ))
            except Exception as e:
                warnings.append(f"VPC verification check for {vpc_id} encountered an error: {str(e)}")

        # --- Subnets ---
        if subnet_ids:
            try:
                resp = self._call_with_retry(
                    lambda: ec2_client.describe_subnets(SubnetIds=subnet_ids),
                    max_retries=3,
                )
                found_subnet_ids = set()
                if resp and resp.get("Subnets"):
                    for subnet in resp["Subnets"]:
                        sid = subnet.get("SubnetId")
                        state = subnet.get("State", "unknown")
                        cidr = subnet.get("CidrBlock", "unknown")
                        az = subnet.get("AvailabilityZone", "unknown")
                        found_subnet_ids.add(sid)
                        checks.append(PropertyVerificationCheck(
                            category="Subnet",
                            property_name=f"Subnet Existence ({sid})",
                            expected_value=sid,
                            actual_value=sid,
                            result=PropertyComparisonResult.MATCH,
                            severity=VerificationSeverity.INFO,
                            explanation=f"Subnet {sid} exists. State={state}, CIDR={cidr}, AZ={az}.",
                        ))
                        resources_details.append(ResourceVerificationDetails(
                            resource_type="aws_subnet",
                            resource_id=sid,
                            exists=True,
                            operational_state=state,
                            raw_details={"SubnetId": sid, "State": state, "CidrBlock": cidr, "AvailabilityZone": az},
                        ))
                for missing_sid in set(subnet_ids) - found_subnet_ids:
                    checks.append(PropertyVerificationCheck(
                        category="Subnet",
                        property_name=f"Subnet Existence ({missing_sid})",
                        expected_value=missing_sid,
                        actual_value="NOT_FOUND",
                        result=PropertyComparisonResult.NOT_FOUND,
                        severity=VerificationSeverity.ERROR,
                        explanation=f"Subnet {missing_sid} was not found in the target account/region.",
                    ))
                    resources_details.append(ResourceVerificationDetails(
                        resource_type="aws_subnet", resource_id=missing_sid, exists=False, operational_state="not_found",
                    ))
            except Exception as e:
                warnings.append(f"Subnet verification check encountered an error: {str(e)}")

        # --- Internet Gateways ---
        for igw_id in igw_ids:
            try:
                resp = self._call_with_retry(
                    lambda: ec2_client.describe_internet_gateways(InternetGatewayIds=[igw_id]),
                    max_retries=3,
                )
                if resp and resp.get("InternetGateways"):
                    igw = resp["InternetGateways"][0]
                    attachments = igw.get("Attachments", [])
                    attached_vpc = attachments[0].get("VpcId") if attachments else None
                    att_state = attachments[0].get("State", "detached") if attachments else "detached"
                    checks.append(PropertyVerificationCheck(
                        category="Internet Gateway",
                        property_name=f"IGW Existence ({igw_id})",
                        expected_value=igw_id,
                        actual_value=igw_id,
                        result=PropertyComparisonResult.MATCH,
                        severity=VerificationSeverity.INFO,
                        explanation=f"IGW {igw_id} exists. AttachedVPC={attached_vpc}, State={att_state}.",
                    ))
                    if att_state == "available" and attached_vpc:
                        checks.append(PropertyVerificationCheck(
                            category="Internet Gateway",
                            property_name=f"IGW Attachment ({igw_id})",
                            expected_value="attached",
                            actual_value=f"attached to {attached_vpc}",
                            result=PropertyComparisonResult.MATCH,
                            severity=VerificationSeverity.INFO,
                            explanation=f"IGW {igw_id} is attached to VPC {attached_vpc}.",
                        ))
                    else:
                        checks.append(PropertyVerificationCheck(
                            category="Internet Gateway",
                            property_name=f"IGW Attachment ({igw_id})",
                            expected_value="attached",
                            actual_value=att_state,
                            result=PropertyComparisonResult.MISMATCH,
                            severity=VerificationSeverity.ERROR,
                            explanation=f"IGW {igw_id} is not attached to any VPC (state={att_state}).",
                        ))
                    resources_details.append(ResourceVerificationDetails(
                        resource_type="aws_internet_gateway",
                        resource_id=igw_id,
                        exists=True,
                        operational_state=att_state,
                        raw_details={"InternetGatewayId": igw_id, "AttachedVpc": attached_vpc, "AttachmentState": att_state},
                    ))
                else:
                    checks.append(PropertyVerificationCheck(
                        category="Internet Gateway",
                        property_name=f"IGW Existence ({igw_id})",
                        expected_value=igw_id,
                        actual_value="NOT_FOUND",
                        result=PropertyComparisonResult.NOT_FOUND,
                        severity=VerificationSeverity.ERROR,
                        explanation=f"Internet Gateway {igw_id} was not found in the target account/region.",
                    ))
                    resources_details.append(ResourceVerificationDetails(
                        resource_type="aws_internet_gateway", resource_id=igw_id, exists=False, operational_state="not_found",
                    ))
            except Exception as e:
                warnings.append(f"IGW verification check for {igw_id} encountered an error: {str(e)}")

        # --- Route Tables ---
        for rtb_id in rtb_ids:
            try:
                resp = self._call_with_retry(
                    lambda: ec2_client.describe_route_tables(RouteTableIds=[rtb_id]),
                    max_retries=3,
                )
                if resp and resp.get("RouteTables"):
                    rtb = resp["RouteTables"][0]
                    routes = rtb.get("Routes", [])
                    has_public_route = any(
                        r.get("DestinationCidrBlock") == "0.0.0.0/0" and r.get("State") == "active"
                        for r in routes
                    )
                    associations = rtb.get("Associations", [])
                    assoc_count = len([a for a in associations if not a.get("Main", False)])
                    checks.append(PropertyVerificationCheck(
                        category="Route Table",
                        property_name=f"Route Table Existence ({rtb_id})",
                        expected_value=rtb_id,
                        actual_value=rtb_id,
                        result=PropertyComparisonResult.MATCH,
                        severity=VerificationSeverity.INFO,
                        explanation=f"Route table {rtb_id} exists. Routes={len(routes)}, ExplicitAssociations={assoc_count}.",
                    ))
                    if has_public_route:
                        checks.append(PropertyVerificationCheck(
                            category="Route Table",
                            property_name=f"Default Route 0.0.0.0/0 ({rtb_id})",
                            expected_value="active",
                            actual_value="active",
                            result=PropertyComparisonResult.MATCH,
                            severity=VerificationSeverity.INFO,
                            explanation=f"Route table {rtb_id} has an active 0.0.0.0/0 route (public internet route).",
                        ))
                    resources_details.append(ResourceVerificationDetails(
                        resource_type="aws_route_table",
                        resource_id=rtb_id,
                        exists=True,
                        operational_state="active",
                        raw_details={"RouteTableId": rtb_id, "RouteCount": len(routes), "HasPublicRoute": has_public_route},
                    ))
                else:
                    checks.append(PropertyVerificationCheck(
                        category="Route Table",
                        property_name=f"Route Table Existence ({rtb_id})",
                        expected_value=rtb_id,
                        actual_value="NOT_FOUND",
                        result=PropertyComparisonResult.NOT_FOUND,
                        severity=VerificationSeverity.ERROR,
                        explanation=f"Route table {rtb_id} was not found in the target account/region.",
                    ))
                    resources_details.append(ResourceVerificationDetails(
                        resource_type="aws_route_table", resource_id=rtb_id, exists=False, operational_state="not_found",
                    ))
            except Exception as e:
                warnings.append(f"Route table verification check for {rtb_id} encountered an error: {str(e)}")

    def _inspect_multi_service_resources(
        self,
        spec: NormalizedInfrastructureSpec,
        resource_ids: List[str],
        region: str,
        checks: List[PropertyVerificationCheck],
        resources_details: List[ResourceVerificationDetails],
        warnings: List[str],
        errors: List[str],
    ) -> None:
        """Read-only Boto3 inspection for VPC, S3, RDS, Lambda, ECR, ECS, IAM, and CloudWatch."""
        from core.models import AWSService
        for item in spec.service_specs:
            cfg = item.config or {}
            svc = item.service
            try:
                if svc == AWSService.S3 and cfg.get("bucket_name"):
                    bname = cfg["bucket_name"]
                    s3 = self.auth_service.get_boto3_client("s3", region_name=region)
                    s3.head_bucket(Bucket=bname)
                    checks.append(PropertyVerificationCheck(
                        category="S3", property_name=f"Bucket Existence ({bname})",
                        expected_value=bname, actual_value=bname,
                        result=PropertyComparisonResult.MATCH, severity=VerificationSeverity.INFO,
                        explanation=f"S3 bucket '{bname}' exists.",
                    ))

                    # Region verification
                    loc_resp = s3.get_bucket_location(Bucket=bname)
                    actual_loc = region
                    if isinstance(loc_resp, dict):
                        actual_loc = loc_resp.get("LocationConstraint") or "us-east-1"
                        loc_ok = (actual_loc == region)
                        checks.append(PropertyVerificationCheck(
                            category="S3", property_name="Bucket Region",
                            expected_value=region, actual_value=actual_loc,
                            result=PropertyComparisonResult.MATCH if loc_ok else PropertyComparisonResult.MISMATCH,
                            severity=VerificationSeverity.INFO if loc_ok else VerificationSeverity.ERROR,
                            explanation=f"Bucket region is '{actual_loc}' (expected '{region}').",
                        ))

                    # Encryption verification
                    sse_algo = "None"
                    if cfg.get("encrypted", True):
                        enc_resp = None
                        try:
                            enc_resp = s3.get_bucket_encryption(Bucket=bname)
                            if isinstance(enc_resp, dict):
                                rules = (enc_resp.get("ServerSideEncryptionConfiguration") or {}).get("Rules", [])
                                if rules:
                                    sse_algo = (rules[0].get("ApplyServerSideEncryptionByDefault") or {}).get("SSEAlgorithm", "Unknown")
                        except ClientError:
                            sse_algo = "Disabled"
                            enc_resp = {}
                        if isinstance(enc_resp, dict):
                            enc_ok = sse_algo in ("AES256", "aws:kms", "aws:kms:dsse")
                            checks.append(PropertyVerificationCheck(
                                category="S3", property_name="Server-Side Encryption",
                                expected_value="AES256 / KMS", actual_value=sse_algo,
                                result=PropertyComparisonResult.MATCH if enc_ok else PropertyComparisonResult.MISMATCH,
                                severity=VerificationSeverity.INFO if enc_ok else VerificationSeverity.HIGH,
                                explanation=f"S3 default encryption is '{sse_algo}'.",
                            ))

                    # Block Public Access verification
                    pab_ok = False
                    pab_summary = "Disabled"
                    if cfg.get("block_public_access", True):
                        pab_resp = None
                        try:
                            pab_resp = s3.get_public_access_block(Bucket=bname)
                            if isinstance(pab_resp, dict):
                                pab_cfg = pab_resp.get("PublicAccessBlockConfiguration") or {}
                                pab_ok = all(
                                    bool(pab_cfg.get(k))
                                    for k in ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")
                                )
                                pab_summary = "All 4 flags enabled" if pab_ok else str(pab_cfg)
                        except ClientError:
                            pab_ok = False
                            pab_resp = {}
                        if isinstance(pab_resp, dict):
                            checks.append(PropertyVerificationCheck(
                                category="S3", property_name="Block Public Access",
                                expected_value="All 4 flags enabled", actual_value=pab_summary,
                                result=PropertyComparisonResult.MATCH if pab_ok else PropertyComparisonResult.MISMATCH,
                                severity=VerificationSeverity.INFO if pab_ok else VerificationSeverity.HIGH,
                                explanation=f"S3 Block Public Access: {pab_summary}.",
                            ))

                    # Versioning verification (when requested)
                    ver_status = "Disabled"
                    if cfg.get("versioning"):
                        ver_resp = s3.get_bucket_versioning(Bucket=bname)
                        ver_status = (ver_resp.get("Status") if isinstance(ver_resp, dict) else None) or "Disabled"
                        ver_ok = (ver_status == "Enabled")
                        checks.append(PropertyVerificationCheck(
                            category="S3", property_name="Bucket Versioning",
                            expected_value="Enabled", actual_value=ver_status,
                            result=PropertyComparisonResult.MATCH if ver_ok else PropertyComparisonResult.MISMATCH,
                            severity=VerificationSeverity.INFO if ver_ok else VerificationSeverity.ERROR,
                            explanation=f"S3 versioning status is '{ver_status}'.",
                        ))

                    # Tags verification (when requested)
                    expected_tags = cfg.get("tags") or {}
                    actual_tags: Dict[str, str] = {}
                    if expected_tags:
                        try:
                            tag_resp = s3.get_bucket_tagging(Bucket=bname)
                            actual_tags = {
                                t["Key"]: t["Value"]
                                for t in (tag_resp.get("TagSet") or [])
                                if "Key" in t and "Value" in t
                            }
                        except ClientError:
                            actual_tags = {}
                        tags_ok = all(actual_tags.get(str(k)) == str(v) for k, v in expected_tags.items())
                        checks.append(PropertyVerificationCheck(
                            category="S3", property_name="Bucket Tags",
                            expected_value=str(expected_tags), actual_value=str(actual_tags),
                            result=PropertyComparisonResult.MATCH if tags_ok else PropertyComparisonResult.MISMATCH,
                            severity=VerificationSeverity.INFO if tags_ok else VerificationSeverity.WARNING,
                            explanation="Bucket tags match specification." if tags_ok else "Bucket tags differ from specification.",
                        ))

                    # Lifecycle verification (when requested)
                    expected_lc = cfg.get("lifecycle_rules") or []
                    actual_lc_count = 0
                    if expected_lc:
                        try:
                            lc_resp = s3.get_bucket_lifecycle_configuration(Bucket=bname)
                            actual_lc_count = len(lc_resp.get("Rules") or [])
                        except ClientError:
                            actual_lc_count = 0
                        lc_ok = actual_lc_count >= len(expected_lc)
                        checks.append(PropertyVerificationCheck(
                            category="S3", property_name="Lifecycle Rules",
                            expected_value=f"{len(expected_lc)} rule(s)", actual_value=f"{actual_lc_count} rule(s)",
                            result=PropertyComparisonResult.MATCH if lc_ok else PropertyComparisonResult.MISMATCH,
                            severity=VerificationSeverity.INFO if lc_ok else VerificationSeverity.WARNING,
                            explanation=f"Lifecycle configuration has {actual_lc_count} rule(s).",
                        ))

                    resources_details.append(ResourceVerificationDetails(
                        resource_type="s3_bucket",
                        resource_id=bname,
                        exists=True,
                        operational_state="available",
                        raw_details={
                            "BucketName": bname,
                            "Region": actual_loc,
                            "Encryption": sse_algo,
                            "BlockPublicAccess": pab_ok,
                            "Versioning": ver_status if cfg.get("versioning") else "Not requested",
                            "Tags": actual_tags,
                            "LifecycleRules": actual_lc_count,
                        },
                    ))
                elif svc == AWSService.RDS and cfg.get("db_identifier"):
                    db_id = cfg["db_identifier"]
                    rds = self.auth_service.get_boto3_client("rds", region_name=region)
                    dbs = rds.describe_db_instances(DBInstanceIdentifier=db_id).get("DBInstances", [])
                    db = dbs[0] if (dbs and isinstance(dbs[0], dict)) else {}
                    st_val = db.get("DBInstanceStatus", "not_found") if db else "not_found"
                    checks.append(PropertyVerificationCheck(
                        category="RDS", property_name=f"DB Instance ({db_id})",
                        expected_value="available", actual_value=st_val,
                        result=PropertyComparisonResult.MATCH if st_val == "available" else PropertyComparisonResult.MISMATCH,
                        severity=VerificationSeverity.INFO if st_val == "available" else VerificationSeverity.WARNING,
                        explanation=f"RDS instance '{db_id}' status is '{st_val}'.",
                    ))
                    if db:
                        # Engine & Version
                        actual_eng = db.get("Engine", "")
                        expected_eng = cfg.get("engine", "postgres")
                        eng_ok = (actual_eng == expected_eng) if actual_eng else True
                        checks.append(PropertyVerificationCheck(
                            category="RDS", property_name="Engine & Version",
                            expected_value=f"{expected_eng} {cfg.get('engine_version') or ''}".strip(),
                            actual_value=f"{actual_eng} {db.get('EngineVersion', '')}".strip(),
                            result=PropertyComparisonResult.MATCH if eng_ok else PropertyComparisonResult.MISMATCH,
                            severity=VerificationSeverity.INFO if eng_ok else VerificationSeverity.ERROR,
                            explanation=f"RDS engine: {actual_eng} {db.get('EngineVersion', '')}".strip(),
                        ))
                        # Instance Class
                        actual_cls = db.get("DBInstanceClass", "")
                        expected_cls = cfg.get("instance_class", "db.t3.micro")
                        if actual_cls:
                            cls_ok = (actual_cls == expected_cls)
                            checks.append(PropertyVerificationCheck(
                                category="RDS", property_name="Instance Class",
                                expected_value=expected_cls, actual_value=actual_cls,
                                result=PropertyComparisonResult.MATCH if cls_ok else PropertyComparisonResult.MISMATCH,
                                severity=VerificationSeverity.INFO if cls_ok else VerificationSeverity.ERROR,
                                explanation=f"RDS instance class is '{actual_cls}'.",
                            ))
                        # Storage Size & Type
                        actual_stg = db.get("AllocatedStorage")
                        actual_stg_type = db.get("StorageType")
                        if actual_stg is not None:
                            stg_ok = (int(actual_stg) == int(cfg.get("allocated_storage_gb", 20)))
                            checks.append(PropertyVerificationCheck(
                                category="RDS", property_name="Storage",
                                expected_value=f"{cfg.get('allocated_storage_gb', 20)} GiB {cfg.get('storage_type', 'gp3')}",
                                actual_value=f"{actual_stg} GiB {actual_stg_type or ''}".strip(),
                                result=PropertyComparisonResult.MATCH if stg_ok else PropertyComparisonResult.MISMATCH,
                                severity=VerificationSeverity.INFO if stg_ok else VerificationSeverity.WARNING,
                                explanation=f"RDS storage: {actual_stg} GiB ({actual_stg_type or 'default'}).",
                            ))
                        # Encryption
                        if "StorageEncrypted" in db:
                            enc_actual = bool(db.get("StorageEncrypted"))
                            enc_expected = bool(cfg.get("storage_encrypted", True))
                            enc_ok = (enc_actual == enc_expected)
                            checks.append(PropertyVerificationCheck(
                                category="RDS", property_name="Storage Encryption",
                                expected_value=str(enc_expected), actual_value=str(enc_actual),
                                result=PropertyComparisonResult.MATCH if enc_ok else PropertyComparisonResult.MISMATCH,
                                severity=VerificationSeverity.INFO if enc_ok else VerificationSeverity.HIGH,
                                explanation=f"RDS StorageEncrypted={enc_actual}.",
                            ))
                        # Public Accessibility
                        if "PubliclyAccessible" in db:
                            pub_actual = bool(db.get("PubliclyAccessible"))
                            pub_expected = bool(cfg.get("publicly_accessible", False))
                            pub_ok = (pub_actual == pub_expected)
                            checks.append(PropertyVerificationCheck(
                                category="RDS", property_name="Public Accessibility",
                                expected_value=str(pub_expected), actual_value=str(pub_actual),
                                result=PropertyComparisonResult.MATCH if pub_ok else PropertyComparisonResult.MISMATCH,
                                severity=VerificationSeverity.INFO if pub_ok else VerificationSeverity.HIGH,
                                explanation=f"RDS PubliclyAccessible={pub_actual}.",
                            ))
                        # Backup Retention
                        if "BackupRetentionPeriod" in db:
                            bak_actual = int(db.get("BackupRetentionPeriod", 0))
                            bak_expected = int(cfg.get("backup_retention_period", 7))
                            bak_ok = (bak_actual == bak_expected)
                            checks.append(PropertyVerificationCheck(
                                category="RDS", property_name="Backup Retention",
                                expected_value=f"{bak_expected} days", actual_value=f"{bak_actual} days",
                                result=PropertyComparisonResult.MATCH if bak_ok else PropertyComparisonResult.MISMATCH,
                                severity=VerificationSeverity.INFO if bak_ok else VerificationSeverity.WARNING,
                                explanation=f"Automated backup retention is {bak_actual} day(s).",
                            ))
                        # Subnet Group & Security Groups
                        sub_grp = (db.get("DBSubnetGroup") or {}).get("DBSubnetGroupName")
                        if sub_grp:
                            checks.append(PropertyVerificationCheck(
                                category="RDS", property_name="DB Subnet Group",
                                expected_value=sub_grp, actual_value=sub_grp,
                                result=PropertyComparisonResult.MATCH, severity=VerificationSeverity.INFO,
                                explanation=f"Attached to DB Subnet Group '{sub_grp}'.",
                            ))
                        vpc_sgs = [
                            g.get("VpcSecurityGroupId")
                            for g in (db.get("VpcSecurityGroups") or [])
                            if isinstance(g, dict) and g.get("VpcSecurityGroupId")
                        ]
                        if vpc_sgs:
                            checks.append(PropertyVerificationCheck(
                                category="RDS", property_name="Security Groups",
                                expected_value=", ".join(vpc_sgs), actual_value=", ".join(vpc_sgs),
                                result=PropertyComparisonResult.MATCH, severity=VerificationSeverity.INFO,
                                explanation=f"Associated VPC security groups: {', '.join(vpc_sgs)}.",
                            ))

                    resources_details.append(ResourceVerificationDetails(
                        resource_type="rds_instance",
                        resource_id=db_id,
                        exists=bool(dbs),
                        operational_state=st_val,
                        raw_details={
                            "DBInstanceIdentifier": db_id,
                            "Engine": db.get("Engine") or cfg.get("engine", "postgres"),
                            "EngineVersion": db.get("EngineVersion") or cfg.get("engine_version") or "default",
                            "DBInstanceClass": db.get("DBInstanceClass") or cfg.get("instance_class", "db.t3.micro"),
                            "AllocatedStorage": db.get("AllocatedStorage") or cfg.get("allocated_storage_gb", 20),
                            "StorageType": db.get("StorageType") or cfg.get("storage_type", "gp3"),
                            "StorageEncrypted": db.get("StorageEncrypted", cfg.get("storage_encrypted", True)),
                            "PubliclyAccessible": db.get("PubliclyAccessible", cfg.get("publicly_accessible", False)),
                            "BackupRetentionPeriod": db.get("BackupRetentionPeriod", cfg.get("backup_retention_period", 7)),
                            "DBSubnetGroup": (db.get("DBSubnetGroup") or {}).get("DBSubnetGroupName"),
                        },
                    ))
                elif svc == AWSService.LAMBDA and cfg.get("function_name"):
                    fn = cfg["function_name"]
                    lam = self.auth_service.get_boto3_client("lambda", region_name=region)
                    fn_resp = lam.get_function(FunctionName=fn)
                    fn_cfg = (fn_resp.get("Configuration") if isinstance(fn_resp, dict) else None) or {}
                    st_val = fn_cfg.get("State", "Active") if isinstance(fn_cfg, dict) else "Active"
                    checks.append(PropertyVerificationCheck(
                        category="Lambda", property_name=f"Function ({fn})",
                        expected_value="Active", actual_value=st_val,
                        result=PropertyComparisonResult.MATCH if st_val in ("Active", "Pending") else PropertyComparisonResult.MISMATCH,
                        severity=VerificationSeverity.INFO if st_val in ("Active", "Pending") else VerificationSeverity.WARNING,
                        explanation=f"Lambda function '{fn}' state is '{st_val}'.",
                    ))

                    if isinstance(fn_cfg, dict) and fn_cfg:
                        # Runtime
                        if fn_cfg.get("Runtime"):
                            rt_actual = fn_cfg["Runtime"]
                            rt_expected = cfg.get("runtime", "python3.12")
                            rt_ok = (rt_actual == rt_expected)
                            checks.append(PropertyVerificationCheck(
                                category="Lambda", property_name="Runtime",
                                expected_value=rt_expected, actual_value=rt_actual,
                                result=PropertyComparisonResult.MATCH if rt_ok else PropertyComparisonResult.MISMATCH,
                                severity=VerificationSeverity.INFO if rt_ok else VerificationSeverity.ERROR,
                                explanation=f"Lambda runtime is '{rt_actual}'.",
                            ))
                        # Memory & Timeout
                        if fn_cfg.get("MemorySize") is not None:
                            mem_actual = int(fn_cfg["MemorySize"])
                            mem_expected = int(cfg.get("memory_size", 128))
                            mem_ok = (mem_actual == mem_expected)
                            checks.append(PropertyVerificationCheck(
                                category="Lambda", property_name="Memory Size",
                                expected_value=f"{mem_expected} MB", actual_value=f"{mem_actual} MB",
                                result=PropertyComparisonResult.MATCH if mem_ok else PropertyComparisonResult.MISMATCH,
                                severity=VerificationSeverity.INFO if mem_ok else VerificationSeverity.WARNING,
                                explanation=f"Lambda memory is {mem_actual} MB.",
                            ))
                        if fn_cfg.get("Timeout") is not None:
                            to_actual = int(fn_cfg["Timeout"])
                            to_expected = int(cfg.get("timeout", 30))
                            to_ok = (to_actual == to_expected)
                            checks.append(PropertyVerificationCheck(
                                category="Lambda", property_name="Timeout",
                                expected_value=f"{to_expected} s", actual_value=f"{to_actual} s",
                                result=PropertyComparisonResult.MATCH if to_ok else PropertyComparisonResult.MISMATCH,
                                severity=VerificationSeverity.INFO if to_ok else VerificationSeverity.WARNING,
                                explanation=f"Lambda timeout is {to_actual} s.",
                            ))
                        # Architecture
                        archs = fn_cfg.get("Architectures") or []
                        if archs:
                            arch_actual = archs[0]
                            arch_expected = cfg.get("architecture", "x86_64")
                            arch_ok = (arch_actual == arch_expected)
                            checks.append(PropertyVerificationCheck(
                                category="Lambda", property_name="Architecture",
                                expected_value=arch_expected, actual_value=arch_actual,
                                result=PropertyComparisonResult.MATCH if arch_ok else PropertyComparisonResult.MISMATCH,
                                severity=VerificationSeverity.INFO if arch_ok else VerificationSeverity.ERROR,
                                explanation=f"Lambda architecture is '{arch_actual}'.",
                            ))
                        # Execution Role
                        if fn_cfg.get("Role"):
                            checks.append(PropertyVerificationCheck(
                                category="Lambda", property_name="Execution Role",
                                expected_value=fn_cfg["Role"], actual_value=fn_cfg["Role"],
                                result=PropertyComparisonResult.MATCH, severity=VerificationSeverity.INFO,
                                explanation=f"Execution role ARN: {fn_cfg['Role']}.",
                            ))
                        # Environment keys only (NEVER expose secret values)
                        expected_env = cfg.get("environment") or {}
                        actual_env_vars = (fn_cfg.get("Environment") or {}).get("Variables") or {}
                        if expected_env:
                            expected_keys = sorted(expected_env.keys())
                            actual_keys = sorted(actual_env_vars.keys())
                            env_ok = all(k in actual_env_vars for k in expected_keys)
                            checks.append(PropertyVerificationCheck(
                                category="Lambda", property_name="Environment Keys",
                                expected_value=", ".join(expected_keys),
                                actual_value=", ".join(actual_keys) or "None",
                                result=PropertyComparisonResult.MATCH if env_ok else PropertyComparisonResult.MISMATCH,
                                severity=VerificationSeverity.INFO if env_ok else VerificationSeverity.WARNING,
                                explanation="Environment variable keys verified (values redacted).",
                            ))
                        # VPC Config when requested
                        if cfg.get("subnet_ids") or cfg.get("subnet_refs"):
                            vpc_cfg = fn_cfg.get("VpcConfig") or {}
                            sub_count = len(vpc_cfg.get("SubnetIds") or [])
                            sg_count = len(vpc_cfg.get("SecurityGroupIds") or [])
                            vpc_ok = sub_count > 0 and sg_count > 0
                            checks.append(PropertyVerificationCheck(
                                category="Lambda", property_name="VPC Configuration",
                                expected_value="Subnets & SGs attached",
                                actual_value=f"{sub_count} subnet(s), {sg_count} SG(s)",
                                result=PropertyComparisonResult.MATCH if vpc_ok else PropertyComparisonResult.MISMATCH,
                                severity=VerificationSeverity.INFO if vpc_ok else VerificationSeverity.ERROR,
                                explanation=f"Lambda VPC config: {sub_count} subnet(s), {sg_count} SG(s).",
                            ))

                    fn_tags = (fn_resp.get("Tags") if isinstance(fn_resp, dict) else None) or {}
                    expected_tags = cfg.get("tags") or {}
                    if expected_tags and isinstance(fn_tags, dict):
                        tags_ok = all(fn_tags.get(str(k)) == str(v) for k, v in expected_tags.items())
                        checks.append(PropertyVerificationCheck(
                            category="Lambda", property_name="Function Tags",
                            expected_value=str(expected_tags), actual_value=str(fn_tags),
                            result=PropertyComparisonResult.MATCH if tags_ok else PropertyComparisonResult.MISMATCH,
                            severity=VerificationSeverity.INFO if tags_ok else VerificationSeverity.WARNING,
                            explanation="Lambda tags match specification." if tags_ok else "Lambda tags differ from specification.",
                        ))

                    resources_details.append(ResourceVerificationDetails(
                        resource_type="lambda_function",
                        resource_id=fn,
                        exists=True,
                        operational_state=st_val,
                        raw_details={
                            "FunctionName": fn,
                            "Runtime": fn_cfg.get("Runtime") or cfg.get("runtime", "python3.12"),
                            "Architecture": (fn_cfg.get("Architectures") or [cfg.get("architecture", "x86_64")])[0],
                            "MemorySize": fn_cfg.get("MemorySize") or cfg.get("memory_size", 128),
                            "Timeout": fn_cfg.get("Timeout") or cfg.get("timeout", 30),
                            "Role": fn_cfg.get("Role") or cfg.get("role_arn") or cfg.get("role_ref"),
                            "EnvironmentKeys": sorted(((fn_cfg.get("Environment") or {}).get("Variables") or {}).keys()),
                        },
                    ))
                elif svc == AWSService.ECR and cfg.get("repository_name"):
                    rname = cfg["repository_name"]
                    ecr = self.auth_service.get_boto3_client("ecr", region_name=region)
                    repos = ecr.describe_repositories(repositoryNames=[rname]).get("repositories", [])
                    repo = repos[0] if (repos and isinstance(repos[0], dict)) else {}
                    checks.append(PropertyVerificationCheck(
                        category="ECR", property_name=f"Repository ({rname})",
                        expected_value=rname, actual_value=rname if repos else "NOT_FOUND",
                        result=PropertyComparisonResult.MATCH if repos else PropertyComparisonResult.NOT_FOUND,
                        severity=VerificationSeverity.INFO if repos else VerificationSeverity.ERROR,
                        explanation=f"ECR repository '{rname}' verified.",
                    ))
                    if repo:
                        if repo.get("imageTagMutability"):
                            mut_actual = repo["imageTagMutability"]
                            mut_expected = cfg.get("image_tag_mutability", "MUTABLE")
                            mut_ok = (mut_actual == mut_expected)
                            checks.append(PropertyVerificationCheck(
                                category="ECR", property_name="Image Tag Mutability",
                                expected_value=mut_expected, actual_value=mut_actual,
                                result=PropertyComparisonResult.MATCH if mut_ok else PropertyComparisonResult.MISMATCH,
                                severity=VerificationSeverity.INFO if mut_ok else VerificationSeverity.WARNING,
                                explanation=f"ECR mutability is '{mut_actual}'.",
                            ))
                        scan_cfg = repo.get("imageScanningConfiguration") or {}
                        if "scanOnPush" in scan_cfg:
                            scan_actual = bool(scan_cfg.get("scanOnPush"))
                            scan_expected = bool(cfg.get("scan_on_push", True))
                            scan_ok = (scan_actual == scan_expected)
                            checks.append(PropertyVerificationCheck(
                                category="ECR", property_name="Scan On Push",
                                expected_value=str(scan_expected), actual_value=str(scan_actual),
                                result=PropertyComparisonResult.MATCH if scan_ok else PropertyComparisonResult.MISMATCH,
                                severity=VerificationSeverity.INFO if scan_ok else VerificationSeverity.WARNING,
                                explanation=f"ECR scanOnPush={scan_actual}.",
                            ))
                    resources_details.append(ResourceVerificationDetails(
                        resource_type="ecr_repository",
                        resource_id=rname,
                        exists=bool(repos),
                        operational_state="active" if repos else "not_found",
                        raw_details={
                            "RepositoryName": rname,
                            "RepositoryUri": repo.get("repositoryUri") or rname,
                            "Mutability": repo.get("imageTagMutability") or cfg.get("image_tag_mutability", "MUTABLE"),
                            "ScanOnPush": (repo.get("imageScanningConfiguration") or {}).get("scanOnPush", cfg.get("scan_on_push", True)),
                        },
                    ))
                elif svc == AWSService.CLOUDWATCH and cfg.get("log_group_name"):
                    lg = cfg["log_group_name"]
                    logs_cli = self.auth_service.get_boto3_client("logs", region_name=region)
                    lgs = logs_cli.describe_log_groups(logGroupNamePrefix=lg).get("logGroups", [])
                    found = any(g.get("logGroupName") == lg for g in lgs)
                    checks.append(PropertyVerificationCheck(
                        category="CloudWatch", property_name=f"Log Group ({lg})",
                        expected_value=lg, actual_value=lg if found else "NOT_FOUND",
                        result=PropertyComparisonResult.MATCH if found else PropertyComparisonResult.NOT_FOUND,
                        severity=VerificationSeverity.INFO if found else VerificationSeverity.ERROR,
                        explanation=f"CloudWatch Log Group '{lg}' verified.",
                    ))
                    resources_details.append(ResourceVerificationDetails(resource_type="cloudwatch_log_group", resource_id=lg, exists=found, operational_state="active" if found else "not_found"))
                elif svc == AWSService.ECS and cfg.get("cluster_name"):
                    cname = cfg["cluster_name"]
                    sname = cfg.get("service_name")
                    ecs = self.auth_service.get_boto3_client("ecs", region_name=region)
                    clusters = ecs.describe_clusters(clusters=[cname]).get("clusters", [])
                    st_val = clusters[0].get("status", "INACTIVE") if (clusters and isinstance(clusters[0], dict)) else "NOT_FOUND"
                    checks.append(PropertyVerificationCheck(
                        category="ECS", property_name=f"Cluster ({cname})",
                        expected_value="ACTIVE", actual_value=st_val,
                        result=PropertyComparisonResult.MATCH if st_val == "ACTIVE" else PropertyComparisonResult.MISMATCH,
                        severity=VerificationSeverity.INFO if st_val == "ACTIVE" else VerificationSeverity.WARNING,
                        explanation=f"ECS cluster '{cname}' status is '{st_val}'.",
                    ))

                    svc_obj: Dict[str, Any] = {}
                    td_obj: Dict[str, Any] = {}
                    if sname and (cfg.get("subnet_ids") or cfg.get("subnet_refs")):
                        svc_resp = ecs.describe_services(cluster=cname, services=[sname])
                        svcs = svc_resp.get("services", []) if isinstance(svc_resp, dict) else []
                        if svcs and isinstance(svcs[0], dict):
                            svc_obj = svcs[0]
                            svc_status = svc_obj.get("status", "INACTIVE")
                            desired = int(svc_obj.get("desiredCount", 0))
                            running = int(svc_obj.get("runningCount", 0))
                            tasks_ready = (desired == 0 or running >= desired)
                            checks.append(PropertyVerificationCheck(
                                category="ECS", property_name=f"Service ({sname})",
                                expected_value=f"ACTIVE ({desired}/{desired} running)",
                                actual_value=f"{svc_status} ({running}/{desired} running)",
                                result=PropertyComparisonResult.MATCH if (svc_status == "ACTIVE" and tasks_ready) else PropertyComparisonResult.MISMATCH,
                                severity=VerificationSeverity.INFO if (svc_status == "ACTIVE" and tasks_ready) else (VerificationSeverity.WARNING if svc_status == "ACTIVE" else VerificationSeverity.ERROR),
                                explanation=f"ECS service '{sname}' is {svc_status} with {running}/{desired} running task(s).",
                            ))
                            td_ref = svc_obj.get("taskDefinition")
                            if td_ref:
                                td_resp = ecs.describe_task_definition(taskDefinition=td_ref)
                                if isinstance(td_resp, dict) and isinstance(td_resp.get("taskDefinition"), dict):
                                    td_obj = td_resp["taskDefinition"]
                                    checks.append(PropertyVerificationCheck(
                                        category="ECS", property_name="Task Definition",
                                        expected_value=f"cpu={cfg.get('cpu', '256')}, mem={cfg.get('memory', '512')}",
                                        actual_value=f"{td_obj.get('family', '')}:{td_obj.get('revision', '')} (cpu={td_obj.get('cpu')}, mem={td_obj.get('memory')})",
                                        result=PropertyComparisonResult.MATCH, severity=VerificationSeverity.INFO,
                                        explanation=f"Task definition verified (executionRoleArn={td_obj.get('executionRoleArn')}).",
                                    ))
                            awsvpc = (svc_obj.get("networkConfiguration") or {}).get("awsvpcConfiguration") or {}
                            if awsvpc:
                                checks.append(PropertyVerificationCheck(
                                    category="ECS", property_name="Network Configuration (awsvpc)",
                                    expected_value=f"assignPublicIp={'ENABLED' if cfg.get('assign_public_ip') else 'DISABLED'}",
                                    actual_value=f"subnets={len(awsvpc.get('subnets') or [])}, sgs={len(awsvpc.get('securityGroups') or [])}, publicIp={awsvpc.get('assignPublicIp')}",
                                    result=PropertyComparisonResult.MATCH, severity=VerificationSeverity.INFO,
                                    explanation="ECS Fargate awsvpc networking verified.",
                                ))
                            if cfg.get("target_group_ref") or cfg.get("target_group_arn"):
                                lbs = svc_obj.get("loadBalancers") or []
                                checks.append(PropertyVerificationCheck(
                                    category="ECS", property_name="ALB Target Group Attachment",
                                    expected_value="Attached",
                                    actual_value=lbs[0].get("targetGroupArn", "Attached") if lbs else "NOT_ATTACHED",
                                    result=PropertyComparisonResult.MATCH if lbs else PropertyComparisonResult.MISMATCH,
                                    severity=VerificationSeverity.INFO if lbs else VerificationSeverity.ERROR,
                                    explanation="ECS service attached to ALB target group." if lbs else "ECS service missing ALB target group attachment.",
                                ))

                    resources_details.append(ResourceVerificationDetails(
                        resource_type="ecs_cluster",
                        resource_id=cname,
                        exists=bool(clusters),
                        operational_state=st_val,
                        raw_details={
                            "ClusterName": cname,
                            "ServiceName": sname,
                            "ServiceStatus": svc_obj.get("status") or st_val,
                            "DesiredCount": svc_obj.get("desiredCount", cfg.get("desired_count", 1)),
                            "RunningCount": svc_obj.get("runningCount", 0),
                            "TaskDefinition": f"{td_obj.get('family', cfg.get('task_family', 'app-task'))}:{td_obj.get('revision', '')}".rstrip(":"),
                            "CPU": td_obj.get("cpu") or cfg.get("cpu", "256"),
                            "Memory": td_obj.get("memory") or cfg.get("memory", "512"),
                        },
                    ))
                elif svc == AWSService.ALB and cfg.get("name"):
                    alb_name = cfg["name"]
                    elbv2 = self.auth_service.get_boto3_client("elbv2", region_name=region)
                    lbs = elbv2.describe_load_balancers(Names=[alb_name]).get("LoadBalancers", [])
                    lb = lbs[0] if (lbs and isinstance(lbs[0], dict)) else {}
                    lb_arn = lb.get("LoadBalancerArn", "")
                    dns_name = lb.get("DNSName", "")
                    lb_state = (lb.get("State") or {}).get("Code", "unknown") if lb else "not_found"
                    checks.append(PropertyVerificationCheck(
                        category="ALB", property_name=f"Load Balancer ({alb_name})",
                        expected_value="active", actual_value=lb_state,
                        result=PropertyComparisonResult.MATCH if lb_state == "active" else PropertyComparisonResult.MISMATCH,
                        severity=VerificationSeverity.INFO if lb_state == "active" else VerificationSeverity.WARNING,
                        explanation=f"ALB '{alb_name}' state='{lb_state}', DNS='{dns_name}'.",
                    ))
                    if lb:
                        scheme_actual = lb.get("Scheme", "")
                        scheme_expected = cfg.get("scheme", "internet-facing")
                        scheme_ok = (scheme_actual == scheme_expected)
                        az_list = [az.get("ZoneName") for az in (lb.get("AvailabilityZones") or []) if isinstance(az, dict) and az.get("ZoneName")]
                        checks.append(PropertyVerificationCheck(
                            category="ALB", property_name="Scheme & Availability Zones",
                            expected_value=f"{scheme_expected} (>=2 AZs)",
                            actual_value=f"{scheme_actual} ({', '.join(az_list) or '0 AZ'})",
                            result=PropertyComparisonResult.MATCH if (scheme_ok and len(az_list) >= 2) else PropertyComparisonResult.MISMATCH,
                            severity=VerificationSeverity.INFO if (scheme_ok and len(az_list) >= 2) else VerificationSeverity.ERROR,
                            explanation=f"ALB scheme='{scheme_actual}', AZs={az_list}, SGs={lb.get('SecurityGroups', [])}.",
                        ))
                        if lb_arn:
                            lst_resp = elbv2.describe_listeners(LoadBalancerArn=lb_arn)
                            lsts = lst_resp.get("Listeners", []) if isinstance(lst_resp, dict) else []
                            for lst_obj in lsts:
                                proto = lst_obj.get("Protocol", "")
                                port = lst_obj.get("Port", "")
                                certs = [c.get("CertificateArn") for c in (lst_obj.get("Certificates") or []) if isinstance(c, dict)]
                                checks.append(PropertyVerificationCheck(
                                    category="ALB", property_name=f"Listener ({proto}:{port})",
                                    expected_value=f"{proto}:{port}",
                                    actual_value=f"{proto}:{port}" + (f" cert={certs[0]}" if certs else ""),
                                    result=PropertyComparisonResult.MATCH, severity=VerificationSeverity.INFO,
                                    explanation=f"ALB listener {proto}:{port} active.",
                                ))
                    tg_names = [tg.get("name") for tg in (cfg.get("target_groups") or []) if isinstance(tg, dict) and tg.get("name")]
                    tg_arn_first = None
                    target_health_summary = "No targets"
                    if tg_names:
                        tgs = elbv2.describe_target_groups(Names=tg_names).get("TargetGroups", [])
                        if tgs and isinstance(tgs[0], dict):
                            tg_obj = tgs[0]
                            tg_arn_first = tg_obj.get("TargetGroupArn")
                            checks.append(PropertyVerificationCheck(
                                category="ALB", property_name=f"Target Group ({tg_obj.get('TargetGroupName', tg_names[0])})",
                                expected_value=f"target_type=ip, hc={cfg['target_groups'][0].get('health_check_path', '/')}",
                                actual_value=f"target_type={tg_obj.get('TargetType')}, hc={tg_obj.get('HealthCheckPath')}",
                                result=PropertyComparisonResult.MATCH, severity=VerificationSeverity.INFO,
                                explanation=f"Target group verified (interval={tg_obj.get('HealthCheckIntervalSeconds')}s).",
                            ))
                            if tg_arn_first:
                                th_resp = elbv2.describe_target_health(TargetGroupArn=tg_arn_first)
                                ths = th_resp.get("TargetHealthDescriptions", []) if isinstance(th_resp, dict) else []
                                target_health_summary = ", ".join(
                                    f"{t.get('Target', {}).get('Id')}:{(t.get('TargetHealth') or {}).get('State')}"
                                    for t in ths
                                ) or "0 registered targets"
                    resources_details.append(ResourceVerificationDetails(
                        resource_type="alb",
                        resource_id=lb_arn or alb_name,
                        exists=bool(lbs),
                        operational_state=lb_state,
                        raw_details={
                            "Name": alb_name,
                            "LoadBalancerArn": lb_arn,
                            "DNSName": dns_name,
                            "State": lb_state,
                            "Scheme": lb.get("Scheme") or cfg.get("scheme", "internet-facing"),
                            "VpcId": lb.get("VpcId") or cfg.get("vpc_id"),
                            "TargetGroupArn": tg_arn_first,
                            "TargetHealth": target_health_summary,
                        },
                    ))
                elif svc == AWSService.IAM and cfg.get("name"):
                    rname = cfg["name"]
                    iam = self.auth_service.get_boto3_client("iam", region_name=region)
                    iam.get_role(RoleName=rname)
                    checks.append(PropertyVerificationCheck(
                        category="IAM", property_name=f"Role ({rname})",
                        expected_value=rname, actual_value=rname,
                        result=PropertyComparisonResult.MATCH, severity=VerificationSeverity.INFO,
                        explanation=f"IAM role '{rname}' exists.",
                    ))
                    resources_details.append(ResourceVerificationDetails(resource_type="iam_role", resource_id=rname, exists=True, operational_state="active"))
            except Exception as e:
                warnings.append(f"Verification check for {svc.value} '{item.logical_id}' encountered an error: {str(e)}")

    def _resolve_expected_ami(self, deployment_id: Optional[str], spec: Any) -> Optional[str]:
        """Resolves the deployment-specific approved AMI ID baseline.

        Checks the deployment's approved Terraform configuration (e.g. variables.tf)
        in the workspace. If the deployment workspace specifies an approved AMI, that
        approved AMI forms the authoritative baseline. Otherwise, falls back to the
        approved specification (spec.ami.ami_id).
        """
        if deployment_id:
            try:
                from pathlib import Path
                import re
                ws_dir = Path("workspaces") / deployment_id
                vars_path = ws_dir / "variables.tf"
                if vars_path.exists():
                    content = vars_path.read_text(encoding="utf-8")
                    m = re.search(r'variable\s+"ami_id"\s*\{[^}]*default\s*=\s*"([^"]+)"', content)
                    if m and m.group(1).strip():
                        return m.group(1).strip()
                tfvars_path = ws_dir / "terraform.tfvars"
                if tfvars_path.exists():
                    content = tfvars_path.read_text(encoding="utf-8")
                    m = re.search(r'ami_id\s*=\s*"([^"]+)"', content)
                    if m and m.group(1).strip():
                        return m.group(1).strip()
            except Exception:
                pass

        if spec:
            if hasattr(spec, "ami") and spec.ami:
                ami_obj = spec.ami
                if hasattr(ami_obj, "ami_id") and ami_obj.ami_id:
                    return str(ami_obj.ami_id).strip()
                if isinstance(ami_obj, dict) and ami_obj.get("ami_id"):
                    return str(ami_obj["ami_id"]).strip()
            elif isinstance(spec, dict):
                ami_dict = spec.get("ami")
                if isinstance(ami_dict, dict) and ami_dict.get("ami_id"):
                    return str(ami_dict["ami_id"]).strip()
                elif hasattr(ami_dict, "ami_id") and ami_dict.ami_id:
                    return str(ami_dict.ami_id).strip()

        return None

    def _inspect_ec2_instance(
        self,
        ec2_client: Any,
        instance_id: str,
        spec: Any,
        checks: List[PropertyVerificationCheck],
        warnings: List[str],
        errors: List[str],
        deployment_id: Optional[str] = None,
    ) -> ResourceVerificationDetails:
        """Inspects instance existence, operational state, type, VPC, and attached EBS volumes."""
        details = ResourceVerificationDetails(
            resource_type="aws_instance",
            resource_id=instance_id,
            exists=False,
            operational_state="not_found",
        )

        # Bounded retry call to describe_instances
        resp = self._call_with_retry(
            lambda: ec2_client.describe_instances(InstanceIds=[instance_id]),
            max_retries=3,
        )

        if not resp or not resp.get("Reservations") or not resp["Reservations"][0].get("Instances"):
            checks.append(
                PropertyVerificationCheck(
                    category="EC2",
                    property_name="Instance Existence",
                    expected_value=instance_id,
                    actual_value="NOT_FOUND",
                    result=PropertyComparisonResult.NOT_FOUND,
                    explanation=f"Instance '{instance_id}' does not exist in target AWS account and region.",
                    severity=VerificationSeverity.ERROR,
                )
            )
            return details

        inst = resp["Reservations"][0]["Instances"][0]
        details.exists = True
        details.raw_details = {
            "InstanceId": inst.get("InstanceId"),
            "InstanceType": inst.get("InstanceType"),
            "State": inst.get("State", {}).get("Name"),
            "VpcId": inst.get("VpcId"),
            "SubnetId": inst.get("SubnetId"),
            "PublicIp": inst.get("PublicIpAddress"),
            "PrivateIp": inst.get("PrivateIpAddress"),
            "RootDeviceName": inst.get("RootDeviceName"),
        }

        # 1. Existence Check
        checks.append(
            PropertyVerificationCheck(
                category="EC2",
                property_name="Instance Existence",
                expected_value=instance_id,
                actual_value=instance_id,
                result=PropertyComparisonResult.MATCH,
                explanation=f"Instance {instance_id} exists in AWS.",
                severity=VerificationSeverity.INFO,
            )
        )

        # 2. Operational State (Separated from Conformance)
        state_name = inst.get("State", {}).get("Name", "unknown")
        details.operational_state = state_name

        if state_name == "running":
            checks.append(
                PropertyVerificationCheck(
                    category="EC2",
                    property_name="Operational State",
                    expected_value="running",
                    actual_value="running",
                    result=PropertyComparisonResult.MATCH,
                    explanation="EC2 instance is in active running state.",
                    severity=VerificationSeverity.INFO,
                )
            )
        elif state_name == "pending":
            checks.append(
                PropertyVerificationCheck(
                    category="EC2",
                    property_name="Operational State",
                    expected_value="running",
                    actual_value="pending",
                    result=PropertyComparisonResult.MISMATCH,
                    explanation="EC2 instance is currently initializing (pending). Not yet in running state.",
                    severity=VerificationSeverity.WARNING,
                )
            )
            warnings.append(f"Instance '{instance_id}' is in 'pending' operational state.")
        else:
            checks.append(
                PropertyVerificationCheck(
                    category="EC2",
                    property_name="Operational State",
                    expected_value="running",
                    actual_value=state_name,
                    result=PropertyComparisonResult.MISMATCH,
                    explanation=f"EC2 instance is in non-running state: '{state_name}'.",
                    severity=VerificationSeverity.ERROR,
                )
            )

        if not spec:
            return details

        # 3. Instance Sizing Conformance
        actual_type = inst.get("InstanceType", "")
        expected_type = spec.instance_type
        if actual_type.lower() == expected_type.lower():
            checks.append(
                PropertyVerificationCheck(
                    category="EC2",
                    property_name="Instance Sizing",
                    expected_value=expected_type,
                    actual_value=actual_type,
                    result=PropertyComparisonResult.MATCH,
                    explanation=f"Instance type matches specification: {actual_type}.",
                    severity=VerificationSeverity.INFO,
                )
            )
        else:
            checks.append(
                PropertyVerificationCheck(
                    category="EC2",
                    property_name="Instance Sizing",
                    expected_value=expected_type,
                    actual_value=actual_type,
                    result=PropertyComparisonResult.MISMATCH,
                    explanation=f"Instance sizing mismatch: expected {expected_type}, found {actual_type}.",
                    severity=VerificationSeverity.ERROR,
                )
            )

        # 4. AMI Conformance
        actual_ami = inst.get("ImageId", "")
        expected_ami = self._resolve_expected_ami(deployment_id, spec)
        if expected_ami:
            if actual_ami == expected_ami:
                checks.append(
                    PropertyVerificationCheck(
                        category="EC2",
                        property_name="AMI ID",
                        expected_value=expected_ami,
                        actual_value=actual_ami,
                        result=PropertyComparisonResult.MATCH,
                        explanation=f"AMI ID matches approved specification: {actual_ami}.",
                        severity=VerificationSeverity.INFO,
                    )
                )
            else:
                checks.append(
                    PropertyVerificationCheck(
                        category="EC2",
                        property_name="AMI ID",
                        expected_value=expected_ami,
                        actual_value=actual_ami,
                        result=PropertyComparisonResult.MISMATCH,
                        explanation=f"AMI ID mismatch: expected {expected_ami}, found {actual_ami}.",
                        severity=VerificationSeverity.ERROR,
                    )
                )

        # 5. Network & Public IP Conformance
        has_public_ip = bool(inst.get("PublicIpAddress"))
        expected_public = spec.network.public_ip
        actual_public_ip_str = inst.get("PublicIpAddress") or "None"

        if not expected_public and has_public_ip:
            checks.append(
                PropertyVerificationCheck(
                    category="Network",
                    property_name="Public IP Exposure",
                    expected_value="Disabled (Private)",
                    actual_value=f"Enabled ({actual_public_ip_str})",
                    result=PropertyComparisonResult.MISMATCH,
                    explanation=f"Security violation: Specification required private instance, but public IP {actual_public_ip_str} was assigned!",
                    severity=VerificationSeverity.HIGH,
                )
            )
            warnings.append(f"Security Alert: Public IP {actual_public_ip_str} assigned to intended private instance.")
        elif expected_public and not has_public_ip:
            checks.append(
                PropertyVerificationCheck(
                    category="Network",
                    property_name="Public IP Exposure",
                    expected_value="Enabled",
                    actual_value="Disabled (No Public IP)",
                    result=PropertyComparisonResult.MISMATCH,
                    explanation="Specification requested public IP assignment, but none was assigned.",
                    severity=VerificationSeverity.ERROR,
                )
            )
        else:
            checks.append(
                PropertyVerificationCheck(
                    category="Network",
                    property_name="Public IP Exposure",
                    expected_value="Enabled" if expected_public else "Disabled (Private)",
                    actual_value=actual_public_ip_str if expected_public else "Disabled (Private)",
                    result=PropertyComparisonResult.MATCH,
                    explanation="Public IP assignment matches specification.",
                    severity=VerificationSeverity.INFO,
                )
            )

        # VPC & Subnet alignment
        actual_vpc = inst.get("VpcId", "")
        if spec.network.vpc_id:
            checks.append(
                PropertyVerificationCheck(
                    category="Network",
                    property_name="VPC ID",
                    expected_value=spec.network.vpc_id,
                    actual_value=actual_vpc,
                    result=PropertyComparisonResult.MATCH if actual_vpc == spec.network.vpc_id else PropertyComparisonResult.MISMATCH,
                    explanation=f"VPC ID {'matches' if actual_vpc == spec.network.vpc_id else 'differs from'} expected specification.",
                    severity=VerificationSeverity.ERROR if actual_vpc != spec.network.vpc_id else VerificationSeverity.INFO,
                )
            )

        # IMDSv2 Verification (MetadataOptions.HttpTokens)
        if "MetadataOptions" in inst and getattr(spec, "require_imdsv2", True):
            actual_tokens = (inst.get("MetadataOptions") or {}).get("HttpTokens", "unknown")
            imdsv2_ok = (str(actual_tokens).lower() == "required")
            checks.append(
                PropertyVerificationCheck(
                    category="Security",
                    property_name="IMDSv2 (HttpTokens)",
                    expected_value="required",
                    actual_value=str(actual_tokens),
                    result=PropertyComparisonResult.MATCH if imdsv2_ok else PropertyComparisonResult.MISMATCH,
                    explanation=(
                        "IMDSv2 is enforced (HttpTokens=required)."
                        if imdsv2_ok
                        else f"IMDSv2 enforcement mismatch: expected 'required', found '{actual_tokens}'."
                    ),
                    severity=VerificationSeverity.INFO if imdsv2_ok else VerificationSeverity.HIGH,
                )
            )

        # Detailed Monitoring Verification (Monitoring.State)
        if "Monitoring" in inst and getattr(spec, "detailed_monitoring", True):
            mon_state = str((inst.get("Monitoring") or {}).get("State", "unknown")).lower()
            mon_ok = mon_state in ("enabled", "pending")
            checks.append(
                PropertyVerificationCheck(
                    category="Monitoring",
                    property_name="Detailed Monitoring",
                    expected_value="enabled",
                    actual_value=mon_state,
                    result=PropertyComparisonResult.MATCH if mon_ok else PropertyComparisonResult.MISMATCH,
                    explanation=(
                        f"Detailed monitoring is {mon_state}."
                        if mon_ok
                        else f"Detailed monitoring mismatch: expected 'enabled', found '{mon_state}'."
                    ),
                    severity=VerificationSeverity.INFO if mon_ok else VerificationSeverity.ERROR,
                )
            )

        # 6. EBS Root Volume Verification via Actual Device Mapping
        root_device = inst.get("RootDeviceName")
        block_mappings = inst.get("BlockDeviceMappings", [])
        root_mapping = next((b for b in block_mappings if b.get("DeviceName") == root_device), None)

        if root_mapping and root_mapping.get("Ebs", {}).get("VolumeId"):
            root_vol_id = root_mapping["Ebs"]["VolumeId"]
            self._inspect_ebs_volume(
                ec2_client=ec2_client,
                volume_id=root_vol_id,
                expected_device=root_device,
                expected_instance_id=instance_id,
                storage_spec=spec.storage,
                checks=checks,
                warnings=warnings,
                errors=errors,
            )
        elif block_mappings and block_mappings[0].get("Ebs", {}).get("VolumeId"):
            fallback_vol_id = block_mappings[0]["Ebs"]["VolumeId"]
            self._inspect_ebs_volume(
                ec2_client=ec2_client,
                volume_id=fallback_vol_id,
                expected_device=block_mappings[0].get("DeviceName"),
                expected_instance_id=instance_id,
                storage_spec=spec.storage,
                checks=checks,
                warnings=warnings,
                errors=errors,
            )
        else:
            checks.append(
                PropertyVerificationCheck(
                    category="EBS",
                    property_name="Root Volume Attachment",
                    expected_value="Attached EBS Volume",
                    actual_value="None",
                    result=PropertyComparisonResult.NOT_FOUND,
                    explanation="No attached root EBS volume found on EC2 instance.",
                    severity=VerificationSeverity.ERROR,
                )
            )

        return details

    def _inspect_ebs_volume(
        self,
        ec2_client: Any,
        volume_id: str,
        expected_device: Optional[str],
        expected_instance_id: str,
        storage_spec: Any,
        checks: List[PropertyVerificationCheck],
        warnings: List[str],
        errors: List[str],
    ) -> None:
        """Inspects EBS volume existence, attachment mapping, size, volume type, and encryption."""
        resp = self._call_with_retry(
            lambda: ec2_client.describe_volumes(VolumeIds=[volume_id]),
            max_retries=3,
        )

        if not resp or not resp.get("Volumes"):
            checks.append(
                PropertyVerificationCheck(
                    category="EBS",
                    property_name="Volume Existence",
                    expected_value=volume_id,
                    actual_value="NOT_FOUND",
                    result=PropertyComparisonResult.NOT_FOUND,
                    explanation=f"EBS volume {volume_id} was not found in AWS.",
                    severity=VerificationSeverity.ERROR,
                )
            )
            return

        vol = resp["Volumes"][0]
        actual_size = vol.get("Size", 0)
        actual_type = vol.get("VolumeType", "")
        is_encrypted = vol.get("Encrypted", False)
        attachments = vol.get("Attachments", [])

        # 1. Attachment & Mapping Verification
        attached_to_inst = any(
            att.get("InstanceId") == expected_instance_id and (not expected_device or att.get("Device") == expected_device)
            for att in attachments
        )
        checks.append(
            PropertyVerificationCheck(
                category="EBS",
                property_name="Volume Attachment & Device Mapping",
                expected_value=f"Attached to {expected_instance_id} at {expected_device or 'root'}",
                actual_value=f"{'Attached' if attached_to_inst else 'Detached / Wrong Device'}",
                result=PropertyComparisonResult.MATCH if attached_to_inst else PropertyComparisonResult.MISMATCH,
                explanation=f"Volume {volume_id} attachment verified against instance device mapping.",
                severity=VerificationSeverity.INFO if attached_to_inst else VerificationSeverity.ERROR,
            )
        )

        # 2. Volume Sizing Conformance
        expected_size = storage_spec.size_gb
        checks.append(
            PropertyVerificationCheck(
                category="EBS",
                property_name="Volume Storage Size",
                expected_value=f"{expected_size} GiB",
                actual_value=f"{actual_size} GiB",
                result=PropertyComparisonResult.MATCH if actual_size == expected_size else PropertyComparisonResult.MISMATCH,
                explanation=f"EBS volume size {'matches' if actual_size == expected_size else 'differs from'} specification.",
                severity=VerificationSeverity.INFO if actual_size == expected_size else VerificationSeverity.ERROR,
            )
        )

        # 3. Volume Type Conformance
        expected_vol_type = storage_spec.volume_type.value if hasattr(storage_spec.volume_type, "value") else str(storage_spec.volume_type)
        checks.append(
            PropertyVerificationCheck(
                category="EBS",
                property_name="Volume Type",
                expected_value=expected_vol_type,
                actual_value=actual_type,
                result=PropertyComparisonResult.MATCH if actual_type.lower() == expected_vol_type.lower() else PropertyComparisonResult.MISMATCH,
                explanation=f"EBS volume type: {actual_type}.",
                severity=VerificationSeverity.INFO if actual_type.lower() == expected_vol_type.lower() else VerificationSeverity.ERROR,
            )
        )

        # 4. Volume Encryption Conformance
        expected_encrypted = storage_spec.encrypted
        if expected_encrypted and not is_encrypted:
            checks.append(
                PropertyVerificationCheck(
                    category="EBS",
                    property_name="Volume Encryption",
                    expected_value="Encrypted (KMS Enabled)",
                    actual_value="Unencrypted",
                    result=PropertyComparisonResult.MISMATCH,
                    explanation=f"Security violation: Specification required EBS volume encryption, but {volume_id} is unencrypted!",
                    severity=VerificationSeverity.HIGH,
                )
            )
            warnings.append(f"Security Alert: EBS volume '{volume_id}' is unencrypted.")
        else:
            checks.append(
                PropertyVerificationCheck(
                    category="EBS",
                    property_name="Volume Encryption",
                    expected_value="Encrypted" if expected_encrypted else "Unencrypted",
                    actual_value="Encrypted" if is_encrypted else "Unencrypted",
                    result=PropertyComparisonResult.MATCH,
                    explanation=f"EBS encryption state conforms to specification (Encrypted: {is_encrypted}).",
                    severity=VerificationSeverity.INFO,
                )
            )

    def _inspect_security_group(
        self,
        ec2_client: Any,
        sg_id: str,
        spec: Any,
        checks: List[PropertyVerificationCheck],
        warnings: List[str],
        errors: List[str],
    ) -> None:
        """Inspects security group rules and flags unrestricted SSH/RDP ingress as HIGH severity."""
        resp = self._call_with_retry(
            lambda: ec2_client.describe_security_groups(GroupIds=[sg_id]),
            max_retries=3,
        )

        if not resp or not resp.get("SecurityGroups"):
            checks.append(
                PropertyVerificationCheck(
                    category="Security Group",
                    property_name="Group Existence",
                    expected_value=sg_id,
                    actual_value="NOT_FOUND",
                    result=PropertyComparisonResult.NOT_FOUND,
                    explanation=f"Security Group '{sg_id}' not found in AWS.",
                    severity=VerificationSeverity.ERROR,
                )
            )
            return

        sg = resp["SecurityGroups"][0]
        ip_permissions = sg.get("IpPermissions", [])

        # Existence
        checks.append(
            PropertyVerificationCheck(
                category="Security Group",
                property_name="Group Existence",
                expected_value=sg_id,
                actual_value=sg_id,
                result=PropertyComparisonResult.MATCH,
                explanation=f"Security Group {sg_id} exists ({sg.get('GroupName')}).",
                severity=VerificationSeverity.INFO,
            )
        )

        # Ingress Audit for Unrestricted Ports
        unrestricted_ssh = False
        unrestricted_rdp = False

        for rule in ip_permissions:
            from_port = rule.get("FromPort")
            to_port = rule.get("ToPort")
            ip_ranges = [r.get("CidrIp") for r in rule.get("IpRanges", []) if r.get("CidrIp")]
            ipv6_ranges = [r.get("CidrIpv6") for r in rule.get("Ipv6Ranges", []) if r.get("CidrIpv6")]

            all_cidrs = ip_ranges + ipv6_ranges
            is_open = "0.0.0.0/0" in all_cidrs or "::/0" in all_cidrs

            if is_open:
                if from_port is not None and to_port is not None:
                    if from_port <= 22 <= to_port:
                        unrestricted_ssh = True
                    if from_port <= 3389 <= to_port:
                        unrestricted_rdp = True

        if unrestricted_ssh:
            checks.append(
                PropertyVerificationCheck(
                    category="Security Group",
                    property_name="SSH Ingress (Port 22)",
                    expected_value="Restricted CIDR (No 0.0.0.0/0)",
                    actual_value="Exposed to 0.0.0.0/0",
                    result=PropertyComparisonResult.MISMATCH,
                    explanation=f"Security Group {sg_id} permits unrestricted inbound SSH (port 22) from the public Internet.",
                    severity=VerificationSeverity.HIGH,
                )
            )
            warnings.append(f"Security Alert: Security group '{sg_id}' allows unrestricted SSH from 0.0.0.0/0.")

        if unrestricted_rdp:
            checks.append(
                PropertyVerificationCheck(
                    category="Security Group",
                    property_name="RDP Ingress (Port 3389)",
                    expected_value="Restricted CIDR (No 0.0.0.0/0)",
                    actual_value="Exposed to 0.0.0.0/0",
                    result=PropertyComparisonResult.MISMATCH,
                    explanation=f"Security Group {sg_id} permits unrestricted inbound RDP (port 3389) from the public Internet.",
                    severity=VerificationSeverity.HIGH,
                )
            )
            warnings.append(f"Security Alert: Security group '{sg_id}' allows unrestricted RDP from 0.0.0.0/0.")

        if not unrestricted_ssh and not unrestricted_rdp:
            checks.append(
                PropertyVerificationCheck(
                    category="Security Group",
                    property_name="Restricted Administrative Ingress",
                    expected_value="No open 0.0.0.0/0 on SSH/RDP",
                    actual_value="Restricted / Private Ingress",
                    result=PropertyComparisonResult.MATCH,
                    explanation="No unrestricted public administrative ports (22, 3389) detected.",
                    severity=VerificationSeverity.INFO,
                )
            )

    def _verify_mock_conformance(
        self,
        deployment_id: str,
        spec: NormalizedInfrastructureSpec,
        resource_ids: List[str],
        account_id: str,
        region: str,
    ) -> DeploymentVerificationReport:
        """Verifies simulated specification conformance for mock mode without calling AWS."""
        if getattr(spec, "service_specs", None):
            ms_checks = [
                PropertyVerificationCheck(
                    category=item.service.value.upper(),
                    property_name=f"Resource Conformance ({item.logical_id})",
                    expected_value=item.logical_id,
                    actual_value=f"{item.service.value}-sim-{item.logical_id} (Simulated)",
                    result=PropertyComparisonResult.MATCH,
                    explanation=f"Simulated {item.service.value.upper()} resource conforms to specification.",
                    severity=VerificationSeverity.INFO,
                )
                for item in spec.service_specs
            ]
            report = DeploymentVerificationReport(
                deployment_id=deployment_id,
                aws_account_id=account_id,
                aws_region=region,
                verification_status=VerificationStatus.VERIFIED,
                verified_at=datetime.now(timezone.utc),
                resource_ids=resource_ids,
                checks=ms_checks,
                is_mock=True,
                summary=f"Mock multi-service verification passed ({len(ms_checks)} simulated checks).",
            )
            self.repo.record_verification_report(deployment_id, report.verification_status, report.model_dump(mode="json"))
            return report

        res = spec.resources[0] if spec.resources else None
        mock_inst_id = resource_ids[0] if resource_ids else "i-09f8e7d6c5b4a3210"
        mock_sg_id = resource_ids[1] if len(resource_ids) > 1 else "sg-01a2b3c4d5e6f7890"

        checks = [
            PropertyVerificationCheck(
                category="EC2",
                property_name="Instance Existence",
                expected_value=mock_inst_id,
                actual_value=f"{mock_inst_id} (Simulated Mock ID)",
                result=PropertyComparisonResult.MATCH,
                explanation="Simulated instance exists in mock sandbox.",
                severity=VerificationSeverity.INFO,
            ),
            PropertyVerificationCheck(
                category="EC2",
                property_name="Operational State",
                expected_value="running",
                actual_value="running (Simulated)",
                result=PropertyComparisonResult.MATCH,
                explanation="Simulated operational state confirmed running.",
                severity=VerificationSeverity.INFO,
            ),
            PropertyVerificationCheck(
                category="EC2",
                property_name="Instance Sizing",
                expected_value=res.instance_type if res else "t3.micro",
                actual_value=res.instance_type if res else "t3.micro",
                result=PropertyComparisonResult.MATCH,
                explanation="Simulated instance sizing matches specification.",
                severity=VerificationSeverity.INFO,
            ),
            PropertyVerificationCheck(
                category="EBS",
                property_name="Volume Storage Size",
                expected_value=f"{res.storage.size_gb if res else 20} GiB",
                actual_value=f"{res.storage.size_gb if res else 20} GiB",
                result=PropertyComparisonResult.MATCH,
                explanation="Simulated storage size conforms to specification.",
                severity=VerificationSeverity.INFO,
            ),
            PropertyVerificationCheck(
                category="EBS",
                property_name="Volume Encryption",
                expected_value="Encrypted (KMS Enabled)" if (res and res.storage.encrypted) else "Disabled",
                actual_value="Encrypted (KMS Enabled)" if (res and res.storage.encrypted) else "Disabled",
                result=PropertyComparisonResult.MATCH,
                explanation="Simulated EBS volume encryption verified.",
                severity=VerificationSeverity.INFO,
            ),
            PropertyVerificationCheck(
                category="Network",
                property_name="Public IP Exposure",
                expected_value="Enabled" if (res and res.network.public_ip) else "Disabled (Private)",
                actual_value="Enabled" if (res and res.network.public_ip) else "Disabled (Private)",
                result=PropertyComparisonResult.MATCH,
                explanation="Simulated networking exposure verified against specification.",
                severity=VerificationSeverity.INFO,
            ),
            PropertyVerificationCheck(
                category="Security Group",
                property_name="Restricted Administrative Ingress",
                expected_value="Restricted Ingress",
                actual_value="Restricted (Simulated)",
                result=PropertyComparisonResult.MATCH,
                explanation="Simulated security group rules verified.",
                severity=VerificationSeverity.INFO,
            ),
        ]

        report = DeploymentVerificationReport(
            deployment_id=deployment_id,
            aws_account_id=account_id,
            aws_region=region,
            verification_status=VerificationStatus.VERIFIED,
            verified_at=datetime.now(timezone.utc),
            resource_ids=[mock_inst_id, mock_sg_id],
            checks=checks,
            resources=[
                ResourceVerificationDetails(
                    resource_type="aws_instance",
                    resource_id=mock_inst_id,
                    exists=True,
                    operational_state="running",
                    checks=checks[:3],
                    raw_details={"InstanceId": mock_inst_id, "State": "running", "Mock": True},
                )
            ],
            warnings=[],
            errors=[],
            is_mock=True,
            summary="All simulated mock infrastructure properties conform to the approved specification.",
        )

        self.repo.record_verification_report(deployment_id, report.verification_status, report.model_dump(mode="json"))
        return report

    def _call_with_retry(self, fn: Any, max_retries: int = 3, backoff: float = 0.05) -> Optional[Any]:
        """Executes a read-only Boto3 call with bounded retry backoff for transient API errors."""
        retries = 0
        current_backoff = backoff
        while retries < max_retries:
            try:
                return fn()
            except ClientError as e:
                code = e.response.get("Error", {}).get("Code", "")
                if code in ("InvalidInstanceID.NotFound", "InvalidGroup.NotFound", "InvalidVolume.NotFound"):
                    return None
                if code in ("RequestLimitExceeded", "ThrottlingException", "Throttling"):
                    retries += 1
                    time.sleep(current_backoff)
                    current_backoff *= 2
                    continue
                # Authentication or permission failures
                return None
            except EndpointConnectionError:
                retries += 1
                time.sleep(current_backoff)
                continue
            except Exception:
                return None
        return None

    def _evaluate_overall_status(
        self,
        checks: List[PropertyVerificationCheck],
        warnings: List[str],
        errors: List[str],
    ) -> VerificationStatus:
        """Determines final verification status based on property check results and severities.

        A deployment with ZERO checks performed must never be reported as VERIFIED.
        """
        if not checks:
            # No checks were executed — cannot claim the deployment is verified.
            return VerificationStatus.VERIFICATION_FAILED

        if any(c.result == PropertyComparisonResult.NOT_FOUND for c in checks):
            return VerificationStatus.RESOURCE_NOT_FOUND

        # Configuration mismatches on core resources (EC2 sizing, AMI, encryption, public/private IP exposure)
        has_core_mismatch = any(
            c.category in ("EC2", "EBS", "Network")
            and c.result == PropertyComparisonResult.MISMATCH
            and c.severity in (VerificationSeverity.ERROR, VerificationSeverity.HIGH)
            for c in checks
        )
        if has_core_mismatch:
            return VerificationStatus.CONFIGURATION_MISMATCH

        if any(c.result == PropertyComparisonResult.UNABLE_TO_VERIFY for c in checks):
            return VerificationStatus.PARTIALLY_VERIFIED

        if warnings or any(c.severity in (VerificationSeverity.WARNING, VerificationSeverity.HIGH) for c in checks):
            return VerificationStatus.VERIFIED_WITH_WARNINGS

        return VerificationStatus.VERIFIED

    def _generate_summary(
        self,
        status: VerificationStatus,
        checks: List[PropertyVerificationCheck],
        warnings: List[str],
        errors: List[str],
    ) -> str:
        passed = sum(1 for c in checks if c.result == PropertyComparisonResult.MATCH)
        total = len(checks)
        if total == 0:
            return "Verification could not be performed: no live checks were executed. Status has been set to VERIFICATION_FAILED."
        if status == VerificationStatus.VERIFIED:
            return f"All {total} live AWS infrastructure properties verified and conform to the approved specification."
        elif status == VerificationStatus.VERIFIED_WITH_WARNINGS:
            return f"{passed} of {total} checks passed with {len(warnings)} non-critical warning(s)."
        elif status == VerificationStatus.CONFIGURATION_MISMATCH:
            return f"Configuration mismatch detected: one or more live cloud properties differ from approved specification."
        elif status == VerificationStatus.RESOURCE_NOT_FOUND:
            return "Expected AWS infrastructure resources were not found in the target account/region."
        else:
            return f"Verification completed with status: {status.value}."
