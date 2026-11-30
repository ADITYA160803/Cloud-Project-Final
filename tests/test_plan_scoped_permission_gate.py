from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import config as app_config
from core.exceptions import ApprovalError
from core.models import (
    AWSAuthMethod,
    AWSIdentity,
    AWSService,
    ApprovalStatus,
    DeploymentRecord,
    DeploymentStatus,
    NetworkSpec,
    NormalizedEC2Spec,
    NormalizedInfrastructureSpec,
    ServiceResourceItem,
    StorageSpec,
)
from database.db import init_db
from database.repository import DeploymentRepository
from services.aws_auth_service import AWSAuthService, AWSCredentialsContainer
from services.aws_permission_service import AWSPermissionService, PermissionStatus
from services.boto3_deployer import Boto3Deployer, spec_hash
from services.deployment_service import DeploymentService


def _make_auth() -> AWSAuthService:
    auth = AWSAuthService()
    creds = AWSCredentialsContainer(
        access_key_id="AKIAIOSFODNN7EXAMPLE",
        secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="ap-south-1",
    )
    identity = AWSIdentity(
        account_id="082229155432",
        arn="arn:aws:sts::082229155432:assumed-role/CloudChatTerraformDeployRole/session",
        user_id="AROAEXAMPLE:session",
        auth_method=AWSAuthMethod.PROFILE,
        region="ap-south-1",
        is_valid=True,
    )
    auth.set_active_credentials(creds, identity)
    return auth


def _make_iam_simulator(allowed_actions: set[str], denied_actions: set[str] | None = None):
    denied = denied_actions or set()

    def _simulate(**kwargs):
        actions = kwargs.get("ActionNames", [])
        res_arns = kwargs.get("ResourceArns", ["*"])
        evals = []
        for act in actions:
            if act in denied:
                dec = "explicitDeny"
            elif act in allowed_actions:
                dec = "allowed"
            else:
                dec = "implicitDeny"
            for arn in res_arns:
                evals.append(
                    {
                        "EvalActionName": act,
                        "EvalResourceName": arn,
                        "EvalDecision": dec,
                    }
                )
        return {"EvaluationResults": evals, "IsTruncated": False}

    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.side_effect = _simulate
    return iam_mock


def _s3_only_spec(bucket_name: str = "cc-phase711-bucket", versioning: bool = False) -> NormalizedInfrastructureSpec:
    return NormalizedInfrastructureSpec(
        service=AWSService.S3,
        region="ap-south-1",
        service_specs=[
            ServiceResourceItem(
                logical_id="s3-1",
                service=AWSService.S3,
                config={
                    "bucket_name": bucket_name,
                    "region": "ap-south-1",
                    "encrypted": True,
                    "block_public_access": True,
                    "versioning": versioning,
                },
            )
        ],
    )


def _ec2_only_spec() -> NormalizedInfrastructureSpec:
    return NormalizedInfrastructureSpec(
        service=AWSService.EC2,
        region="ap-south-1",
        resources=[
            NormalizedEC2Spec(
                name="cc-app-ec2",
                region="ap-south-1",
                instance_type="t3.micro",
                storage=StorageSpec(size_gb=20, encrypted=True),
                network=NetworkSpec(public_ip=False),
            )
        ],
    )


# ---------------------------------------------------------------------------
# 1. S3-only plan with S3 permissions (no EC2/VPC/IAM/Cleanup required)
# ---------------------------------------------------------------------------

def test_s3_only_plan_succeeds_with_only_s3_permissions(tmp_path: Path, monkeypatch):
    import services.deployment_service as dep_svc_mod
    monkeypatch.setattr(
        dep_svc_mod,
        "config",
        replace(app_config.config, enable_mock_mode=False, enable_real_boto3_deploy=True),
    )

    s3_allowed = {
        "s3:CreateBucket",
        "s3:PutBucketPublicAccessBlock",
        "s3:PutEncryptionConfiguration",
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "s3:GetBucketPublicAccessBlock",
        "s3:GetEncryptionConfiguration",
    }
    iam_mock = _make_iam_simulator(s3_allowed)
    s3_mock = MagicMock()
    s3_mock.get_bucket_location.return_value = {"LocationConstraint": "ap-south-1"}
    s3_mock.get_bucket_encryption.return_value = {
        "ServerSideEncryptionConfiguration": {"Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]}
    }
    s3_mock.get_public_access_block.return_value = {
        "PublicAccessBlockConfiguration": {
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": True,
        }
    }

    auth = _make_auth()
    perm_svc = AWSPermissionService(auth_service=auth)
    spec = _s3_only_spec()

    with patch.object(auth, "get_boto3_client", side_effect=lambda svc, **kw: iam_mock if svc == "iam" else s3_mock):
        report = perm_svc.check_plan_readiness(spec, expected_account_id="082229155432", expected_region="ap-south-1")

    assert report.ready is True
    assert report.denied_actions == []
    assert report.unverified_actions == []
    checked_actions = {c.action for c in report.checks}
    assert checked_actions == s3_allowed
    # Regression: unrelated EC2/VPC/IAM/Cleanup/ListAllMyBuckets must NOT be checked
    assert "ec2:CreateVpc" not in checked_actions
    assert "ec2:RunInstances" not in checked_actions
    assert "iam:PassRole" not in checked_actions
    assert "s3:DeleteBucket" not in checked_actions
    assert "s3:ListAllMyBuckets" not in checked_actions
    assert any("does not guarantee deployment success" in lim for lim in report.limitations)

    # Full DeploymentService.execute_deployment with real AWSPermissionService
    db_path = tmp_path / "s3_gate.db"
    init_db(db_path)
    repo = DeploymentRepository(db_path=db_path)
    h = spec_hash(spec)
    repo.create(
        DeploymentRecord(
            deployment_id="dep-s3-gate-ok",
            user_request="Create encrypted private S3 bucket",
            service="s3",
            status=DeploymentStatus.APPROVED,
            approval_status=ApprovalStatus.APPROVED,
            plan_hash=h,
            normalized_spec=spec.model_dump(mode="json"),
            aws_account_id="082229155432",
            aws_region="ap-south-1",
        )
    )
    deployer = Boto3Deployer(auth_service=auth)
    svc = DeploymentService(repository=repo, auth_service=auth, boto3_deployer=deployer, permission_service=perm_svc)

    with patch.object(auth, "get_boto3_client", side_effect=lambda svc_name, **kw: iam_mock if svc_name == "iam" else s3_mock):
        out = svc.execute_deployment("dep-s3-gate-ok", spec, h)

    assert out["status"] == "SUCCEEDED"
    s3_mock.create_bucket.assert_called_once()


# ---------------------------------------------------------------------------
# 2. S3-only plan missing an S3 permission
# ---------------------------------------------------------------------------

def test_s3_only_plan_missing_s3_permission_blocks_with_clear_error(tmp_path: Path, monkeypatch):
    import services.deployment_service as dep_svc_mod
    monkeypatch.setattr(
        dep_svc_mod,
        "config",
        replace(app_config.config, enable_mock_mode=False, enable_real_boto3_deploy=True),
    )

    # Missing s3:PutEncryptionConfiguration
    s3_partial = {
        "s3:CreateBucket",
        "s3:PutBucketPublicAccessBlock",
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "s3:GetBucketPublicAccessBlock",
        "s3:GetEncryptionConfiguration",
    }
    iam_mock = _make_iam_simulator(s3_partial)
    s3_mock = MagicMock()
    auth = _make_auth()
    perm_svc = AWSPermissionService(auth_service=auth)
    spec = _s3_only_spec()

    with patch.object(auth, "get_boto3_client", side_effect=lambda svc_name, **kw: iam_mock if svc_name == "iam" else s3_mock):
        report = perm_svc.check_plan_readiness(spec, expected_account_id="082229155432", expected_region="ap-south-1")

    assert report.ready is False
    assert report.denied_actions == ["s3:PutEncryptionConfiguration"]
    assert any("Denied S3 permissions" in r and "s3:PutEncryptionConfiguration" in r for r in report.blocking_reasons)

    db_path = tmp_path / "s3_gate_deny.db"
    init_db(db_path)
    repo = DeploymentRepository(db_path=db_path)
    h = spec_hash(spec)
    repo.create(
        DeploymentRecord(
            deployment_id="dep-s3-gate-deny",
            user_request="Create encrypted S3 bucket",
            service="s3",
            status=DeploymentStatus.APPROVED,
            approval_status=ApprovalStatus.APPROVED,
            plan_hash=h,
            normalized_spec=spec.model_dump(mode="json"),
            aws_account_id="082229155432",
            aws_region="ap-south-1",
        )
    )
    deployer = Boto3Deployer(auth_service=auth)
    svc = DeploymentService(repository=repo, auth_service=auth, boto3_deployer=deployer, permission_service=perm_svc)

    with patch.object(auth, "get_boto3_client", side_effect=lambda svc_name, **kw: iam_mock if svc_name == "iam" else s3_mock):
        with pytest.raises(ApprovalError) as exc:
            svc.execute_deployment("dep-s3-gate-deny", spec, h)

    assert "s3:PutEncryptionConfiguration" in str(exc.value)
    assert "Denied S3 permissions" in str(exc.value)
    s3_mock.create_bucket.assert_not_called()


# ---------------------------------------------------------------------------
# 3. EC2-only plan checks EC2 + networking + IAM (no S3/RDS/Cleanup)
# ---------------------------------------------------------------------------

def test_ec2_only_plan_checks_ec2_networking_and_iam_only():
    from services.aws_permission_service import STAGE1_REQUIRED_ACTIONS

    ec2_deploy_actions = {act for act, cat in STAGE1_REQUIRED_ACTIONS if cat != "Cleanup"}
    iam_mock = _make_iam_simulator(ec2_deploy_actions)
    auth = _make_auth()
    perm_svc = AWSPermissionService(auth_service=auth)
    spec = _ec2_only_spec()

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = perm_svc.check_plan_readiness(spec, expected_account_id="082229155432", expected_region="ap-south-1")

    assert report.ready is True
    assert report.pass_role_status == PermissionStatus.VERIFIED_ALLOWED
    checked = {c.action for c in report.checks}
    assert "ec2:RunInstances" in checked
    assert "ec2:CreateVpc" in checked
    assert "iam:PassRole" in checked
    assert "ec2:TerminateInstances" not in checked
    assert "s3:CreateBucket" not in checked


# ---------------------------------------------------------------------------
# 4. Multi-service plan checks combined permissions of its services only
# ---------------------------------------------------------------------------

def test_multi_service_plan_checks_combined_services_and_reports_specific_missing_action():
    spec = NormalizedInfrastructureSpec(
        service=AWSService.MULTI_SERVICE,
        region="ap-south-1",
        service_specs=[
            ServiceResourceItem(
                logical_id="s3-1",
                service=AWSService.S3,
                config={"bucket_name": "cc-multi-bucket", "encrypted": True, "block_public_access": True},
            ),
            ServiceResourceItem(
                logical_id="rds-1",
                service=AWSService.RDS,
                config={"db_identifier": "cc-multi-db", "engine": "mysql"},
            ),
        ],
    )
    # Allow S3 + most RDS, omit rds:CreateDBInstance
    allowed = {
        "s3:CreateBucket",
        "s3:PutBucketPublicAccessBlock",
        "s3:PutEncryptionConfiguration",
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "s3:GetBucketPublicAccessBlock",
        "s3:GetEncryptionConfiguration",
        "rds:CreateDBSubnetGroup",
        "rds:DescribeDBInstances",
        "rds:DescribeDBSubnetGroups",
        "rds:ListTagsForResource",
        "rds:AddTagsToResource",
        "ec2:DescribeVpcs",
        "ec2:DescribeSubnets",
    }
    iam_mock = _make_iam_simulator(allowed)
    auth = _make_auth()
    perm_svc = AWSPermissionService(auth_service=auth)

    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        report = perm_svc.check_plan_readiness(spec, expected_account_id="082229155432", expected_region="ap-south-1")

    assert report.ready is False
    assert report.denied_actions == ["rds:CreateDBInstance"]
    assert any("Denied RDS permissions" in r and "rds:CreateDBInstance" in r for r in report.blocking_reasons)
    checked = {c.action for c in report.checks}
    assert "s3:CreateBucket" in checked
    assert "rds:CreateDBInstance" in checked
    assert "lambda:CreateFunction" not in checked
    assert "ecs:CreateService" not in checked


# ---------------------------------------------------------------------------
# 5. Cleanup permission checks run separately when cleanup is requested
# ---------------------------------------------------------------------------

def test_cleanup_permission_gate_blocks_missing_delete_bucket_and_allows_when_granted(tmp_path: Path, monkeypatch):
    import services.deployment_service as dep_svc_mod
    monkeypatch.setattr(
        dep_svc_mod,
        "config",
        replace(app_config.config, enable_mock_mode=False, enable_real_boto3_deploy=True),
    )

    db_path = tmp_path / "cleanup_gate.db"
    init_db(db_path)
    repo = DeploymentRepository(db_path=db_path)
    repo.create(
        DeploymentRecord(
            deployment_id="dep-s3-clean-gate",
            user_request="Create S3 bucket",
            service="s3",
            status=DeploymentStatus.COMPLETED,
            approval_status=ApprovalStatus.APPROVED,
            execution_mode="real",
            aws_account_id="082229155432",
            aws_region="ap-south-1",
            aws_resource_ids=["cc-clean-gate-bucket"],
            normalized_spec={
                "service": "s3",
                "region": "ap-south-1",
                "service_specs": [
                    {"logical_id": "s3-1", "service": "s3", "config": {"bucket_name": "cc-clean-gate-bucket"}}
                ],
            },
        )
    )

    auth = _make_auth()
    perm_svc = AWSPermissionService(auth_service=auth)
    svc = DeploymentService(repository=repo, auth_service=auth, permission_service=perm_svc)

    # Approval still enforced first
    with pytest.raises(ApprovalError):
        svc.cleanup_deployment("dep-s3-clean-gate", approved=False)

    # Missing s3:DeleteBucket blocks cleanup before any S3 delete call
    iam_missing_delete = _make_iam_simulator({"s3:ListBucketVersions", "s3:ListBucket"})
    s3_mock = MagicMock()
    s3_mock.list_object_versions.return_value = {"Versions": [], "DeleteMarkers": []}
    s3_mock.list_objects_v2.return_value = {"Contents": []}

    with patch.object(auth, "get_boto3_client", side_effect=lambda s, **kw: iam_missing_delete if s == "iam" else s3_mock):
        with pytest.raises(ApprovalError) as exc:
            svc.cleanup_deployment("dep-s3-clean-gate", approved=True)

    assert "s3:DeleteBucket" in str(exc.value)
    assert "S3 Cleanup" in str(exc.value)
    s3_mock.delete_bucket.assert_not_called()

    # Granted S3 cleanup permissions allow cleanup without requiring EC2/IAM cleanup permissions
    iam_cleanup_ok = _make_iam_simulator({"s3:ListBucketVersions", "s3:ListBucket", "s3:DeleteBucket"})
    with patch.object(auth, "get_boto3_client", side_effect=lambda s, **kw: iam_cleanup_ok if s == "iam" else s3_mock):
        res = svc.cleanup_deployment("dep-s3-clean-gate", approved=True)

    assert res["overall_status"] == "CLEANED_UP"
    s3_mock.delete_bucket.assert_called_once_with(Bucket="cc-clean-gate-bucket")
