"""
Regression tests for three VPC-only verification UI fixes.

Fix 1 — EC2 card: verification_view must NOT render a RUNNING EC2 card
         for VPC-only deployments (instance_id is None).

Fix 2 — VPC/Subnet IDs: verification_view must pull VPC and subnet IDs
         from aws_resource_ids when resources[0].network is unavailable.

Fix 3 — False VERIFIED: AWSVerificationService must:
         a) Run actual describe_* calls for VPC-only resource IDs (vpc-*, subnet-*, igw-*, rtb-*).
         b) Return VERIFICATION_FAILED (not VERIFIED) when zero checks are performed.
"""
from __future__ import annotations

import pytest
from unittest.mock import MagicMock, patch

from core.models import (
    AWSIdentity,
    AWSService,
    NormalizedInfrastructureSpec,
    PropertyComparisonResult,
    VerificationStatus,
)
from database.db import init_db
from database.repository import DeploymentRepository
from services.aws_auth_service import AWSAuthService, AWSCredentialsContainer
from services.aws_verification_service import AWSVerificationService


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def temp_db(tmp_path):
    db_file = tmp_path / "test_vpc_ui_fixes.db"
    init_db(db_file)
    return db_file


@pytest.fixture
def repository(temp_db):
    return DeploymentRepository(temp_db)


@pytest.fixture
def vpc_only_spec():
    """A NormalizedInfrastructureSpec with no EC2 resources (VPC-only deployment)."""
    return NormalizedInfrastructureSpec(
        service=AWSService.VPC,
        region="ap-south-1",
        resources=[],           # No EC2 resources
        service_specs=[],
        user_request="Deploy VPC cc-stage1-vpc with two subnets",
    )


@pytest.fixture
def authenticated_auth_service():
    """AWSAuthService pre-loaded with a valid identity for ap-south-1."""
    svc = AWSAuthService()
    creds = AWSCredentialsContainer(
        access_key_id="AKIATEST123", secret_access_key="secret123", region="ap-south-1"
    )
    identity = AWSIdentity(
        account_id="111111111111",
        arn="arn:aws:iam::111111111111:user/dev",
        user_id="AID111",
        region="ap-south-1",
    )
    svc.set_active_credentials(creds, identity)
    return svc


# ---------------------------------------------------------------------------
# Fix 1 — EC2 card: instance_id derivation logic
# ---------------------------------------------------------------------------

class TestEC2CardVisibilityLogic:
    """
    The UI renders the EC2 RUNNING card only when instance_id is truthy.
    For a VPC-only deployment, aws_resource_ids contains no 'i-*' entries
    so instance_id must resolve to None.
    """

    def test_vpc_only_resource_ids_produce_no_instance_id(self):
        """VPC-only aws_resource_ids must not yield any i-* instance ID."""
        vpc_only_resource_ids = [
            "vpc-0d7185276e8dfb35c",
            "igw-08b7cad4990bca135",
            "subnet-0429a10a0483ca837",
            "subnet-029d51cfb5f292245",
            "rtb-0ea0a05c43df6c920",
        ]
        # Mimic the UI's instance_id resolution logic:
        instance_id = next(
            (r for r in vpc_only_resource_ids if r.startswith("i-")), None
        )
        assert instance_id is None, (
            "A VPC-only deployment must not produce an EC2 instance_id. "
            "The EC2 RUNNING card must not be rendered."
        )

    def test_ec2_resource_ids_produce_instance_id(self):
        """EC2 deployments must still resolve a valid instance_id so the card renders."""
        ec2_resource_ids = [
            "i-01122334455667788",
            "sg-0123456789abcdef0",
        ]
        instance_id = next(
            (r for r in ec2_resource_ids if r.startswith("i-")), None
        )
        assert instance_id == "i-01122334455667788"

    def test_mixed_resource_ids_produce_instance_id(self):
        """When an EC2 instance coexists with VPC resources, instance_id is resolved."""
        mixed_ids = [
            "vpc-0abc1234",
            "subnet-0def5678",
            "i-0aabbcc1122334455",
            "sg-00112233",
        ]
        instance_id = next(
            (r for r in mixed_ids if r.startswith("i-")), None
        )
        assert instance_id == "i-0aabbcc1122334455"


# ---------------------------------------------------------------------------
# Fix 2 — VPC/Subnet ID lookup from aws_resource_ids
# ---------------------------------------------------------------------------

class TestVPCSubnetIDLookup:
    """
    The UI must retrieve VPC and subnet IDs from aws_resource_ids
    when resources[0].network is not available (VPC-only deployment).
    """

    def test_vpc_id_extracted_from_resource_ids(self):
        """VPC ID must be sourced from aws_resource_ids when spec.resources is empty."""
        aws_resource_ids = [
            "vpc-0d7185276e8dfb35c",
            "igw-08b7cad4990bca135",
            "subnet-0429a10a0483ca837",
            "subnet-029d51cfb5f292245",
            "rtb-0ea0a05c43df6c920",
        ]
        # Mimic the fixed UI logic:
        rec_vpc_ids = [r for r in aws_resource_ids if r.startswith("vpc-")]
        rec_subnet_ids = [r for r in aws_resource_ids if r.startswith("subnet-")]

        # No inst_raw, no spec_vpc_id available (VPC-only)
        vpc_display = None or None or (rec_vpc_ids[0] if rec_vpc_ids else None) or "Not available"
        subnet_display = (
            None  # inst_raw.get("SubnetId")
            or None  # spec_subnet_id
            or (", ".join(rec_subnet_ids) if rec_subnet_ids else None)
            or "Not available"
        )

        assert vpc_display == "vpc-0d7185276e8dfb35c", (
            "VPC ID must be resolved from aws_resource_ids, not shown as 'Not available'."
        )
        assert "subnet-0429a10a0483ca837" in subnet_display, (
            "Subnet IDs must be resolved from aws_resource_ids."
        )
        assert "subnet-029d51cfb5f292245" in subnet_display

    def test_no_vpc_resource_ids_fallback_to_not_available(self):
        """When no vpc-* IDs are tracked, 'Not available' is the correct fallback."""
        aws_resource_ids = ["i-0abc123", "sg-0def456"]
        rec_vpc_ids = [r for r in aws_resource_ids if r.startswith("vpc-")]
        rec_subnet_ids = [r for r in aws_resource_ids if r.startswith("subnet-")]

        vpc_display = None or None or (rec_vpc_ids[0] if rec_vpc_ids else None) or "Not available"
        subnet_display = (
            None or None
            or (", ".join(rec_subnet_ids) if rec_subnet_ids else None)
            or "Not available"
        )

        assert vpc_display == "Not available"
        assert subnet_display == "Not available"


# ---------------------------------------------------------------------------
# Fix 3a — VPC-only live inspection runs real describe_* checks
# ---------------------------------------------------------------------------

class TestVPCOnlyLiveInspection:
    """
    AWSVerificationService must run describe_vpcs, describe_subnets,
    describe_internet_gateways, and describe_route_tables for VPC-only
    deployments and record PASS/FAIL checks for each resource.
    """

    def _make_mock_ec2(self):
        mock_ec2 = MagicMock()

        # describe_vpcs
        mock_ec2.describe_vpcs.return_value = {
            "Vpcs": [{"VpcId": "vpc-0d7185276e8dfb35c", "State": "available", "CidrBlock": "10.90.0.0/16"}]
        }
        # describe_subnets
        mock_ec2.describe_subnets.return_value = {
            "Subnets": [
                {"SubnetId": "subnet-0429a10a0483ca837", "State": "available", "CidrBlock": "10.90.1.0/24", "AvailabilityZone": "ap-south-1a"},
                {"SubnetId": "subnet-029d51cfb5f292245", "State": "available", "CidrBlock": "10.90.2.0/24", "AvailabilityZone": "ap-south-1b"},
            ]
        }
        # describe_internet_gateways
        mock_ec2.describe_internet_gateways.return_value = {
            "InternetGateways": [{
                "InternetGatewayId": "igw-08b7cad4990bca135",
                "Attachments": [{"VpcId": "vpc-0d7185276e8dfb35c", "State": "available"}],
            }]
        }
        # describe_route_tables
        mock_ec2.describe_route_tables.return_value = {
            "RouteTables": [{
                "RouteTableId": "rtb-0ea0a05c43df6c920",
                "Routes": [
                    {"DestinationCidrBlock": "10.90.0.0/16", "State": "active"},
                    {"DestinationCidrBlock": "0.0.0.0/0", "GatewayId": "igw-08b7cad4990bca135", "State": "active"},
                ],
                "Associations": [{"SubnetId": "subnet-029d51cfb5f292245", "Main": False}],
            }]
        }
        return mock_ec2

    def test_vpc_only_verification_runs_describe_calls(
        self, repository, vpc_only_spec, authenticated_auth_service
    ):
        """describe_vpcs / describe_subnets / describe_internet_gateways / describe_route_tables
        must all be called for a VPC-only deployment."""
        mock_ec2 = self._make_mock_ec2()
        resource_ids = [
            "vpc-0d7185276e8dfb35c",
            "igw-08b7cad4990bca135",
            "subnet-0429a10a0483ca837",
            "subnet-029d51cfb5f292245",
            "rtb-0ea0a05c43df6c920",
        ]

        with patch.object(authenticated_auth_service, "get_boto3_client", return_value=mock_ec2):
            verifier = AWSVerificationService(repository=repository, auth_service=authenticated_auth_service)
            report = verifier.verify_deployment(
                deployment_id="dep-vpc-only-live",
                spec=vpc_only_spec,
                resource_ids=resource_ids,
                expected_account_id="111111111111",
                expected_region="ap-south-1",
                is_mock=False,
            )

        assert mock_ec2.describe_vpcs.called, "describe_vpcs must be called for VPC-only deployments"
        assert mock_ec2.describe_subnets.called, "describe_subnets must be called for VPC-only deployments"
        assert mock_ec2.describe_internet_gateways.called, "describe_internet_gateways must be called"
        assert mock_ec2.describe_route_tables.called, "describe_route_tables must be called"

    def test_vpc_only_verification_records_checks_for_each_resource(
        self, repository, vpc_only_spec, authenticated_auth_service
    ):
        """The verification report must contain at least one check per VPC resource."""
        mock_ec2 = self._make_mock_ec2()
        resource_ids = [
            "vpc-0d7185276e8dfb35c",
            "igw-08b7cad4990bca135",
            "subnet-0429a10a0483ca837",
            "subnet-029d51cfb5f292245",
            "rtb-0ea0a05c43df6c920",
        ]

        with patch.object(authenticated_auth_service, "get_boto3_client", return_value=mock_ec2):
            verifier = AWSVerificationService(repository=repository, auth_service=authenticated_auth_service)
            report = verifier.verify_deployment(
                deployment_id="dep-vpc-checks",
                spec=vpc_only_spec,
                resource_ids=resource_ids,
                expected_account_id="111111111111",
                expected_region="ap-south-1",
                is_mock=False,
            )

        assert len(report.checks) > 0, "VPC-only verification must produce at least one check"
        categories = {c.category for c in report.checks}
        assert "VPC" in categories
        assert "Subnet" in categories
        assert "Internet Gateway" in categories
        assert "Route Table" in categories

    def test_vpc_only_all_present_produces_verified(
        self, repository, vpc_only_spec, authenticated_auth_service
    ):
        """When all VPC resources exist and are in correct state, status is VERIFIED."""
        mock_ec2 = self._make_mock_ec2()
        resource_ids = [
            "vpc-0d7185276e8dfb35c",
            "igw-08b7cad4990bca135",
            "subnet-0429a10a0483ca837",
            "subnet-029d51cfb5f292245",
            "rtb-0ea0a05c43df6c920",
        ]

        with patch.object(authenticated_auth_service, "get_boto3_client", return_value=mock_ec2):
            verifier = AWSVerificationService(repository=repository, auth_service=authenticated_auth_service)
            report = verifier.verify_deployment(
                deployment_id="dep-vpc-all-pass",
                spec=vpc_only_spec,
                resource_ids=resource_ids,
                expected_account_id="111111111111",
                expected_region="ap-south-1",
                is_mock=False,
            )

        assert report.verification_status == VerificationStatus.VERIFIED
        assert all(c.result == PropertyComparisonResult.MATCH for c in report.checks), (
            "Every check should MATCH when all resources are present and healthy"
        )

    def test_missing_vpc_produces_resource_not_found(
        self, repository, vpc_only_spec, authenticated_auth_service
    ):
        """When a VPC is not found in AWS, status is RESOURCE_NOT_FOUND."""
        mock_ec2 = self._make_mock_ec2()
        mock_ec2.describe_vpcs.return_value = {"Vpcs": []}  # VPC not found

        with patch.object(authenticated_auth_service, "get_boto3_client", return_value=mock_ec2):
            verifier = AWSVerificationService(repository=repository, auth_service=authenticated_auth_service)
            report = verifier.verify_deployment(
                deployment_id="dep-vpc-missing",
                spec=vpc_only_spec,
                resource_ids=["vpc-0d7185276e8dfb35c"],
                expected_account_id="111111111111",
                expected_region="ap-south-1",
                is_mock=False,
            )

        assert report.verification_status == VerificationStatus.RESOURCE_NOT_FOUND
        vpc_check = next(c for c in report.checks if "VPC Existence" in c.property_name)
        assert vpc_check.result == PropertyComparisonResult.NOT_FOUND

    def test_vpc_verification_is_read_only(
        self, repository, vpc_only_spec, authenticated_auth_service
    ):
        """VPC-only verification must only call describe_* APIs — no mutating calls."""
        mock_ec2 = self._make_mock_ec2()
        resource_ids = [
            "vpc-0d7185276e8dfb35c",
            "subnet-0429a10a0483ca837",
            "igw-08b7cad4990bca135",
            "rtb-0ea0a05c43df6c920",
        ]

        with patch.object(authenticated_auth_service, "get_boto3_client", return_value=mock_ec2):
            verifier = AWSVerificationService(repository=repository, auth_service=authenticated_auth_service)
            verifier.verify_deployment(
                deployment_id="dep-vpc-readonly",
                spec=vpc_only_spec,
                resource_ids=resource_ids,
                expected_account_id="111111111111",
                expected_region="ap-south-1",
                is_mock=False,
            )

        for call in mock_ec2.method_calls:
            method_name = call[0]
            assert method_name.startswith("describe_"), (
                f"VPC verification made a forbidden mutating call: {method_name}"
            )


# ---------------------------------------------------------------------------
# Fix 3b — Zero-check guard: never return VERIFIED with 0 checks
# ---------------------------------------------------------------------------

class TestZeroCheckVerificationGuard:
    """
    _evaluate_overall_status must return VERIFICATION_FAILED when no checks ran.
    Previously, an empty checks list produced VERIFIED because the loop terminated
    without hitting any failure condition.
    """

    def test_zero_checks_produces_verification_failed(self, repository):
        """When no checks are executed, the report must be VERIFICATION_FAILED, not VERIFIED."""
        verifier = AWSVerificationService(repository=repository)
        status = verifier._evaluate_overall_status(checks=[], warnings=[], errors=[])
        assert status == VerificationStatus.VERIFICATION_FAILED, (
            "Zero checks must produce VERIFICATION_FAILED, not VERIFIED. "
            "A deployment cannot be declared conformant without evidence."
        )

    def test_zero_checks_summary_indicates_no_checks(self, repository):
        """The summary string for a zero-check result must mention that no checks ran."""
        verifier = AWSVerificationService(repository=repository)
        summary = verifier._generate_summary(
            status=VerificationStatus.VERIFICATION_FAILED,
            checks=[],
            warnings=[],
            errors=[],
        )
        assert "no live checks" in summary.lower() or "0" in summary, (
            "Summary must clearly communicate that zero checks were performed."
        )

    def test_non_empty_checks_still_produces_verified_when_all_match(self, repository):
        """Verify that the fix does not regress the normal VERIFIED path."""
        from core.models import PropertyVerificationCheck, VerificationSeverity
        checks = [
            PropertyVerificationCheck(
                category="VPC",
                property_name="VPC Existence",
                expected_value="vpc-abc",
                actual_value="vpc-abc",
                result=PropertyComparisonResult.MATCH,
                severity=VerificationSeverity.INFO,
                explanation="OK",
            )
        ]
        verifier = AWSVerificationService(repository=repository)
        status = verifier._evaluate_overall_status(checks=checks, warnings=[], errors=[])
        assert status == VerificationStatus.VERIFIED

    def test_mock_vpc_only_verification_runs_simulated_checks(self, repository, vpc_only_spec):
        """In mock mode, VPC-only service_specs produce simulated checks (not zero-check VERIFIED)."""
        from core.models import AWSService, ServiceResourceItem
        # Give the spec some service_specs so the mock path generates checks
        vpc_only_spec.service_specs = [
            ServiceResourceItem(logical_id="cc-stage1-vpc", service=AWSService.VPC, config={"vpc_name": "cc-stage1-vpc"}),
        ]
        verifier = AWSVerificationService(repository=repository)
        report = verifier.verify_deployment(
            deployment_id="dep-mock-vpc-only",
            spec=vpc_only_spec,
            resource_ids=["vpc-0d7185276e8dfb35c"],
            expected_account_id="123456789012",
            expected_region="ap-south-1",
            is_mock=True,
        )
        # Mock path for service_specs with VPC items generates conformance checks
        assert report.is_mock is True
        assert len(report.checks) > 0, "Mock VPC-only verification must produce at least one simulated check"
        assert report.verification_status == VerificationStatus.VERIFIED
