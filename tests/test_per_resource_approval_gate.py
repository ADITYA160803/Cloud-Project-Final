from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from config import AppConfig
from core.models import (
    AMIResolutionResult,
    ApprovalStatus,
    AWSIdentity,
    AWSService,
    DeploymentRecord,
    DeploymentStatus,
    NormalizedEC2Spec,
    NormalizedInfrastructureSpec,
    ServiceResourceItem,
)
from database.db import init_db
from database.repository import DeploymentRepository
from services.aws_auth_service import AWSAuthService, AWSCredentialsContainer
from services.aws_permission_service import AWSPermissionService
from services.boto3_deployer import Boto3Deployer, spec_hash
from services.deployment_service import DeploymentService


def _make_auth(account_id: str = "082229155432", region: str = "ap-south-1") -> AWSAuthService:
    auth = AWSAuthService()
    creds = AWSCredentialsContainer(profile_name="cloud-chat-deploy", region=region)
    ident = AWSIdentity(
        account_id=account_id,
        arn=f"arn:aws:sts::{account_id}:assumed-role/CloudChatTerraformDeployRole/sess",
        user_id="AROAXYZ",
        region=region,
        is_valid=True,
    )
    auth.set_active_credentials(creds, ident)
    return auth


def _make_vpc_spec() -> NormalizedInfrastructureSpec:
    return NormalizedInfrastructureSpec(
        service=AWSService.VPC,
        region="ap-south-1",
        service_specs=[
            ServiceResourceItem(
                logical_id="stage1_vpc",
                service=AWSService.VPC,
                config={
                    "name": "cc-stage1-vpc",
                    "cidr_block": "10.90.0.0/16",
                    "enable_dns_support": True,
                    "enable_dns_hostnames": True,
                    "create_igw": True,
                    "subnets": [
                        {
                            "name": "cc-stage1-private-a",
                            "cidr_block": "10.90.1.0/24",
                            "availability_zone": "ap-south-1a",
                            "is_public": False,
                        },
                        {
                            "name": "cc-stage1-public-b",
                            "cidr_block": "10.90.2.0/24",
                            "availability_zone": "ap-south-1b",
                            "is_public": True,
                        },
                    ],
                },
            )
        ],
        user_request="Deploy Stage 1 VPC",
    )


def _make_ec2_spec() -> NormalizedInfrastructureSpec:
    return NormalizedInfrastructureSpec(
        region="ap-south-1",
        resources=[
            NormalizedEC2Spec(
                name="cc-stage1-app",
                instance_type="t3.micro",
                region="ap-south-1",
                ami=AMIResolutionResult(ami_id="ami-05521b1f668b4bfd5", status="resolved"),
            )
        ],
        user_request="Deploy Stage 1 EC2",
    )


def _init_service(tmp_path, spec: NormalizedInfrastructureSpec, dep_id: str):
    db_file = tmp_path / f"{dep_id}.db"
    init_db(db_file)
    repo = DeploymentRepository(db_path=db_file)
    h = spec_hash(spec)
    repo.create(
        DeploymentRecord(
            deployment_id=dep_id,
            user_request=spec.user_request,
            approval_status=ApprovalStatus.APPROVED,
            plan_hash=h,
            normalized_spec=spec.model_dump(mode="json"),
            aws_account_id="082229155432",
            aws_region="ap-south-1",
        )
    )
    auth = _make_auth()
    perm_ok = MagicMock(spec=AWSPermissionService)
    perm_ok.auth_service = auth
    perm_ok.check_stage1_readiness.return_value = MagicMock(ready=True)
    deployer = Boto3Deployer(auth_service=auth, instance_wait_delay_seconds=0, instance_wait_max_attempts=1, iam_retry_attempts=1, iam_retry_delay_seconds=0)
    svc = DeploymentService(
        repository=repo,
        auth_service=auth,
        boto3_deployer=deployer,
        permission_service=perm_ok,
    )
    return svc, repo, auth, deployer, h


def _mock_ec2_vpc_client():
    ec2 = MagicMock()
    ec2.create_vpc.return_value = {"Vpc": {"VpcId": "vpc-stage1-1"}}
    ec2.create_internet_gateway.return_value = {"InternetGateway": {"InternetGatewayId": "igw-stage1-1"}}
    ec2.create_subnet.side_effect = [
        {"Subnet": {"SubnetId": "subnet-priv-1"}},
        {"Subnet": {"SubnetId": "subnet-pub-2"}},
    ]
    ec2.create_route_table.return_value = {"RouteTable": {"RouteTableId": "rtb-stage1-1"}}
    ec2.associate_route_table.return_value = {"AssociationId": "rtbassoc-stage1-1"}
    return ec2


def _mock_stage2_clients():
    iam = MagicMock()
    ec2 = MagicMock()
    ec2.create_security_group.return_value = {"GroupId": "sg-stage1-1"}
    ec2.describe_images.return_value = {"Images": [{"RootDeviceName": "/dev/xvda"}]}
    ec2.run_instances.return_value = {
        "Instances": [{"InstanceId": "i-stage1-1", "State": {"Name": "pending"}, "PrivateIpAddress": "10.90.2.10"}]
    }
    waiter = MagicMock()
    ec2.get_waiter.return_value = waiter
    ec2.describe_instances.return_value = {
        "Reservations": [
            {
                "Instances": [
                    {
                        "InstanceId": "i-stage1-1",
                        "State": {"Name": "running"},
                        "PrivateIpAddress": "10.90.2.10",
                        "PublicIpAddress": "3.109.1.2",
                        "BlockDeviceMappings": [{"Ebs": {"VolumeId": "vol-stage1-1"}}],
                    }
                ]
            }
        ]
    }
    return iam, ec2


def test_stage1_vpc_requires_individual_approval_for_all_7_steps_and_never_auto_approves(tmp_path, monkeypatch):
    spec = _make_vpc_spec()
    svc, repo, auth, deployer, h = _init_service(tmp_path, spec, "dep-vpc-gate-1")
    ec2 = _mock_ec2_vpc_client()
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    expected_steps = [
        ("stage1:create_vpc", "CreateVpc"),
        ("stage1:create_internet_gateway" if False else "stage1:create_igw", "CreateInternetGateway"),
        ("stage1:create_subnet:cc-stage1-private-a", "CreateSubnet"),
        ("stage1:create_subnet:cc-stage1-public-b", "CreateSubnet"),
        ("stage1:create_route_table", "CreateRouteTable"),
        ("stage1:create_route", "CreateRoute"),
        ("stage1:associate_route_table:cc-stage1-public-b", "AssociateRouteTable"),
    ]

    with patch.object(auth, "get_boto3_client", return_value=ec2), patch.object(
        svc, "verify_deployment", return_value={"overall_status": "VERIFIED"}
    ):
        for idx, (step_key, op) in enumerate(expected_steps):
            res = svc.execute_deployment("dep-vpc-gate-1", spec, h, require_per_resource_approval=True)
            assert res["status"] == "AWAITING_RESOURCE_APPROVAL"
            cp = res["pending_checkpoint"]
            assert cp["step_key"] == step_key
            assert cp["operation"] == op
            assert cp["region"] == "ap-south-1"
            assert cp["deployment_id"] == "dep-vpc-gate-1"
            if idx == 0:
                ec2.create_vpc.assert_not_called()
            assert svc.approve_resource_step("dep-vpc-gate-1", step_key) is True

        final = svc.execute_deployment("dep-vpc-gate-1", spec, h, require_per_resource_approval=True)

    assert final["status"] == "SUCCEEDED"
    assert final["ref_map"]["stage1_vpc"] == "vpc-stage1-1"
    assert final["ref_map"]["stage1_vpc:cc-stage1-private-a"] == "subnet-priv-1"
    assert final["ref_map"]["stage1_vpc:cc-stage1-public-b"] == "subnet-pub-2"
    # Each creation API called exactly once (no duplicate creations across 7 resumes)
    assert ec2.create_vpc.call_count == 1
    assert ec2.create_internet_gateway.call_count == 1
    assert ec2.create_subnet.call_count == 2
    assert ec2.create_route_table.call_count == 1
    assert ec2.create_route.call_count == 1
    assert ec2.associate_route_table.call_count == 1


def test_stage2_ec2_step_by_step_approval_resume_and_no_duplicates(tmp_path, monkeypatch):
    spec = _make_ec2_spec()
    svc, repo, auth, deployer, h = _init_service(tmp_path, spec, "dep-ec2-gate-1")
    iam, ec2 = _mock_stage2_clients()
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    with patch.object(auth, "get_boto3_client", side_effect=lambda s, **kw: iam if s == "iam" else ec2), patch.object(
        svc, "verify_deployment", return_value={"overall_status": "VERIFIED"}
    ):
        # 1. Pause at CreateRole
        r1 = svc.execute_stage1_deployment("dep-ec2-gate-1", spec, h, require_per_resource_approval=True)
        assert r1["status"] == "AWAITING_RESOURCE_APPROVAL"
        assert r1["pending_checkpoint"]["operation"] == "CreateRole"
        iam.create_role.assert_not_called()

        # Approve CreateRole -> runs CreateRole + AttachRolePolicy, then pauses at CreateInstanceProfile
        svc.approve_resource_step("dep-ec2-gate-1", "stage2:create_role")
        r2 = svc.execute_stage1_deployment("dep-ec2-gate-1", spec, h, require_per_resource_approval=True)
        assert r2["status"] == "AWAITING_RESOURCE_APPROVAL"
        assert r2["pending_checkpoint"]["operation"] == "CreateInstanceProfile"
        assert iam.create_role.call_count == 1
        assert iam.attach_role_policy.call_count == 1
        iam.create_instance_profile.assert_not_called()

        # Simulate interrupted session / rerun without approving CreateInstanceProfile -> still paused, no duplicate CreateRole
        r2_rerun = svc.execute_stage1_deployment("dep-ec2-gate-1", spec, h, require_per_resource_approval=True)
        assert r2_rerun["status"] == "AWAITING_RESOURCE_APPROVAL"
        assert r2_rerun["pending_checkpoint"]["operation"] == "CreateInstanceProfile"
        assert iam.create_role.call_count == 1

        # Approve remaining 3 Stage 2 steps one by one
        for step_key, expected_op in [
            ("stage2:create_instance_profile", "CreateSecurityGroup"),
            ("stage2:create_security_group", "RunInstances"),
        ]:
            svc.approve_resource_step("dep-ec2-gate-1", step_key)
            rn = svc.execute_stage1_deployment("dep-ec2-gate-1", spec, h, require_per_resource_approval=True)
            assert rn["status"] == "AWAITING_RESOURCE_APPROVAL"
            assert rn["pending_checkpoint"]["operation"] == expected_op

        svc.approve_resource_step("dep-ec2-gate-1", "stage2:run_instances")
        final = svc.execute_stage1_deployment("dep-ec2-gate-1", spec, h, require_per_resource_approval=True)

    assert final["status"] == "SUCCEEDED"
    assert final["instance_id"] == "i-stage1-1"
    assert iam.create_role.call_count == 1
    assert iam.create_instance_profile.call_count == 1
    assert iam.add_role_to_instance_profile.call_count == 1
    assert ec2.create_security_group.call_count == 1
    assert ec2.run_instances.call_count == 1


def test_rejection_stops_deployment_safely_and_preserves_created_resources(tmp_path, monkeypatch):
    spec = _make_ec2_spec()
    svc, repo, auth, deployer, h = _init_service(tmp_path, spec, "dep-ec2-reject-1")
    iam, ec2 = _mock_stage2_clients()
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    with patch.object(auth, "get_boto3_client", side_effect=lambda s, **kw: iam if s == "iam" else ec2):
        r1 = svc.execute_stage1_deployment("dep-ec2-reject-1", spec, h, require_per_resource_approval=True)
        assert r1["pending_checkpoint"]["step_key"] == "stage2:create_role"

        svc.approve_resource_step("dep-ec2-reject-1", "stage2:create_role")
        r2 = svc.execute_stage1_deployment("dep-ec2-reject-1", spec, h, require_per_resource_approval=True)
        assert r2["pending_checkpoint"]["step_key"] == "stage2:create_instance_profile"

        # Reject CreateInstanceProfile
        svc.reject_resource_step("dep-ec2-reject-1", "stage2:create_instance_profile")
        r_rej = svc.execute_stage1_deployment("dep-ec2-reject-1", spec, h, require_per_resource_approval=True)

    assert r_rej["status"] == "PARTIALLY_DEPLOYED"
    assert len(r_rej["partial_resource_ids"]) == 1
    iam.create_instance_profile.assert_not_called()
    assert repo.get("dep-ec2-reject-1").status == DeploymentStatus.PARTIALLY_DEPLOYED


def test_partial_failure_after_approval_preserves_tracked_resources(tmp_path, monkeypatch):
    spec = _make_ec2_spec()
    svc, repo, auth, deployer, h = _init_service(tmp_path, spec, "dep-ec2-fail-1")
    iam, ec2 = _mock_stage2_clients()
    ec2.run_instances.side_effect = ClientError(
        {"Error": {"Code": "InsufficientInstanceCapacity", "Message": "No capacity"}},
        "RunInstances",
    )
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    with patch.object(auth, "get_boto3_client", side_effect=lambda s, **kw: iam if s == "iam" else ec2):
        for step_key in [
            "stage2:create_role",
            "stage2:create_instance_profile",
            "stage2:create_security_group",
            "stage2:run_instances",
        ]:
            res = svc.execute_stage1_deployment("dep-ec2-fail-1", spec, h, require_per_resource_approval=True)
            if res["status"] == "AWAITING_RESOURCE_APPROVAL":
                svc.approve_resource_step("dep-ec2-fail-1", step_key)

        final = svc.execute_stage1_deployment("dep-ec2-fail-1", spec, h, require_per_resource_approval=True)

    assert final["status"] == "PARTIALLY_DEPLOYED"
    assert len(final["partial_resource_ids"]) == 3
    assert repo.get("dep-ec2-fail-1").status == DeploymentStatus.PARTIALLY_DEPLOYED


def test_default_one_approval_per_deployment_vpc_completes_without_pauses(tmp_path, monkeypatch):
    spec = _make_vpc_spec()
    svc, repo, auth, deployer, h = _init_service(tmp_path, spec, "dep-vpc-one-appr")
    ec2 = _mock_ec2_vpc_client()
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    with patch.object(auth, "get_boto3_client", return_value=ec2), patch.object(
        svc, "verify_deployment", return_value={"overall_status": "VERIFIED"}
    ):
        res = svc.execute_deployment("dep-vpc-one-appr", spec, h)

    assert res["status"] == "SUCCEEDED"
    assert res["ref_map"]["stage1_vpc"] == "vpc-stage1-1"
    assert ec2.create_vpc.call_count == 1
    assert ec2.create_subnet.call_count == 2


def test_default_one_approval_per_deployment_stage1_ec2_completes_without_pauses(tmp_path, monkeypatch):
    spec = _make_ec2_spec()
    svc, repo, auth, deployer, h = _init_service(tmp_path, spec, "dep-ec2-one-appr")
    iam, ec2 = _mock_stage2_clients()
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    with patch.object(auth, "get_boto3_client", side_effect=lambda s, **kw: iam if s == "iam" else ec2), patch.object(
        svc, "verify_deployment", return_value={"overall_status": "VERIFIED"}
    ):
        res = svc.execute_stage1_deployment("dep-ec2-one-appr", spec, h)

    assert res["status"] == "SUCCEEDED"
    assert res["instance_id"] == "i-stage1-1"
    assert iam.create_role.call_count == 1
    assert ec2.run_instances.call_count == 1
