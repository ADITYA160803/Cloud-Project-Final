from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest
from botocore.exceptions import ClientError

import config as app_config
from core.exceptions import ApprovalError
from core.models import (
    ApprovalStatus,
    AWSAuthMethod,
    AWSIdentity,
    AWSService,
    DeploymentRecord,
    DeploymentStatus,
    InterpretedInfrastructure,
    NormalizedInfrastructureSpec,
    PlannerReadinessStatus,
    S3BucketSpec,
    S3LifecycleRuleSpec,
    ServiceResourceItem,
    VerificationStatus,
)
from database.db import init_db
from database.repository import DeploymentRepository
from services.ai_parser import AIInfrastructureParser
from services.aws_auth_service import AWSAuthService, AWSCredentialsContainer
from services.aws_verification_service import AWSVerificationService
from services.boto3_deployer import Boto3Deployer
from services.boto3_service_handlers import deploy_s3_item
from services.deployment_service import DeploymentService
from services.infrastructure_planner import InfrastructurePlanner


def _make_auth() -> AWSAuthService:
    auth = AWSAuthService()
    creds = AWSCredentialsContainer(
        access_key_id="AKIAIOSFODNN7EXAMPLE",
        secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="ap-south-1",
    )
    identity = AWSIdentity(
        account_id="082229155432",
        arn="arn:aws:iam::082229155432:user/cloud-chat-deploy",
        user_id="AIDAEXAMPLE",
        region="ap-south-1",
        auth_method=AWSAuthMethod.ACCESS_KEY,
        is_valid=True,
    )
    auth.set_active_credentials(creds, identity)
    return auth


# ---------------------------------------------------------------------------
# 1. AI Parsing & Validation
# ---------------------------------------------------------------------------

def test_s3_ai_parser_enforces_defaults_versioning_and_missing_name():
    parser = AIInfrastructureParser()
    model = InterpretedInfrastructure(
        service=AWSService.S3,
        region="ap-south-1",
        user_request="Create a private S3 bucket with versioning enabled for application backups.",
        service_specs=[
            ServiceResourceItem(
                logical_id="s3-backups",
                service=AWSService.S3,
                config={"bucket_name": ""},
            )
        ],
    )
    parser._enforce_multi_service_rules(model, model.user_request)
    cfg = model.service_specs[0].config
    assert cfg["encrypted"] is True
    assert cfg["block_public_access"] is True
    assert cfg["versioning"] is True
    assert model.requires_clarification is True
    assert "S3 bucket name required" in model.missing_information


def test_s3_bucket_spec_validation_rejects_invalid_names():
    with pytest.raises(ValueError):
        S3BucketSpec(bucket_name="Invalid_Uppercase_Bucket")
    with pytest.raises(ValueError):
        S3BucketSpec(bucket_name="192.168.1.1")
    with pytest.raises(ValueError):
        S3BucketSpec(bucket_name="bad..dots")

    valid = S3BucketSpec(
        bucket_name="cc-app-backups-ap-south-1",
        versioning=True,
        encrypted=True,
        block_public_access=True,
        tags={"Environment": "Testing"},
        lifecycle_rules=[S3LifecycleRuleSpec(id="expire-logs", prefix="logs/", expiration_days=90)],
    )
    assert valid.bucket_name == "cc-app-backups-ap-south-1"
    assert valid.lifecycle_rules[0].expiration_days == 90


# ---------------------------------------------------------------------------
# 2. Infrastructure Planning & Plan Actions
# ---------------------------------------------------------------------------

def test_s3_planner_and_boto3_plan_actions():
    planner = InfrastructurePlanner()
    interpreted = InterpretedInfrastructure(
        service=AWSService.S3,
        region="ap-south-1",
        user_request="Create encrypted S3 bucket cc-app-logs-2026 with versioning and tag Env=Prod",
        service_specs=[
            ServiceResourceItem(
                logical_id="s3-logs",
                service=AWSService.S3,
                config={
                    "bucket_name": "cc-app-logs-2026",
                    "versioning": True,
                    "encrypted": True,
                    "block_public_access": True,
                    "tags": {"Env": "Prod"},
                    "lifecycle_rules": [{"id": "rule-1", "prefix": "logs/", "expiration_days": 30}],
                },
            )
        ],
    )
    plan_res = planner.plan(interpreted)
    assert plan_res.readiness == PlannerReadinessStatus.READY
    assert any("cc-app-logs-2026" in a for a in plan_res.assumptions)

    deployer = Boto3Deployer(auth_service=_make_auth())
    tf_plan = deployer.build_plan("dep-s3-plan", plan_res.normalized_spec)
    assert tf_plan.plan_passed is True
    action_types = [a["type"] for a in tf_plan.actions]
    assert "aws_s3_bucket" in action_types
    assert "aws_s3_bucket_public_access_block" in action_types
    assert "aws_s3_bucket_server_side_encryption_configuration" in action_types
    assert "aws_s3_bucket_versioning" in action_types
    assert "aws_s3_bucket_tagging" in action_types
    assert "aws_s3_bucket_lifecycle_configuration" in action_types


# ---------------------------------------------------------------------------
# 3. Boto3 Bucket Creation, Region Handling, Config & Collisions
# ---------------------------------------------------------------------------

def test_deploy_s3_item_region_config_encryption_pab_versioning_tags_lifecycle():
    s3_mock = MagicMock()
    ref_map = {}
    recorded = []
    item = ServiceResourceItem(
        logical_id="s3-main",
        service=AWSService.S3,
        config={
            "bucket_name": "cc-stage1-backups-0822",
            "versioning": True,
            "encrypted": True,
            "block_public_access": True,
            "tags": {"Environment": "Testing", "Owner": "Platform"},
            "lifecycle_rules": [
                {
                    "id": "archive-30",
                    "prefix": "backups/",
                    "status": "Enabled",
                    "transition_days": 30,
                    "transition_storage_class": "STANDARD_IA",
                    "expiration_days": 365,
                }
            ],
        },
    )
    deploy_s3_item(
        s3_mock,
        "ap-south-1",
        item,
        ref_map,
        lambda t, rid, addr: recorded.append((t, rid, addr)),
        lambda *a: None,
    )
    s3_mock.create_bucket.assert_called_once_with(
        Bucket="cc-stage1-backups-0822",
        CreateBucketConfiguration={"LocationConstraint": "ap-south-1"},
    )
    s3_mock.put_public_access_block.assert_called_once()
    s3_mock.put_bucket_encryption.assert_called_once()
    s3_mock.put_bucket_versioning.assert_called_once_with(
        Bucket="cc-stage1-backups-0822",
        VersioningConfiguration={"Status": "Enabled"},
    )
    s3_mock.put_bucket_tagging.assert_called_once()
    s3_mock.put_bucket_lifecycle_configuration.assert_called_once()
    assert ref_map["s3-main"] == "cc-stage1-backups-0822"
    assert recorded == [("s3_bucket", "cc-stage1-backups-0822", "aws_s3_bucket.s3-main")]

    # us-east-1 omits CreateBucketConfiguration
    s3_us = MagicMock()
    deploy_s3_item(s3_us, "us-east-1", item, {}, lambda *a: None, lambda *a: None)
    s3_us.create_bucket.assert_called_once_with(Bucket="cc-stage1-backups-0822")


def test_deploy_s3_item_handles_duplicate_and_global_collision():
    # Same-deployment reuse avoids duplicate create_bucket call
    s3_mock = MagicMock()
    item = ServiceResourceItem(
        logical_id="s3-1",
        service=AWSService.S3,
        config={"bucket_name": "cc-reuse-bkt"},
    )
    deploy_s3_item(s3_mock, "ap-south-1", item, {"s3-1": "cc-reuse-bkt"}, lambda *a: None, lambda *a: None)
    s3_mock.create_bucket.assert_not_called()

    # Global collision (BucketAlreadyExists) raises actionable ValueError
    s3_taken = MagicMock()
    s3_taken.create_bucket.side_effect = ClientError(
        {"Error": {"Code": "BucketAlreadyExists", "Message": "Already exists"}},
        "CreateBucket",
    )
    with pytest.raises(ValueError, match="globally"):
        deploy_s3_item(s3_taken, "ap-south-1", item, {}, lambda *a: None, lambda *a: None)


# ---------------------------------------------------------------------------
# 4. S3 Verification
# ---------------------------------------------------------------------------

def test_s3_verification_checks_all_properties():
    auth = _make_auth()
    s3_mock = MagicMock()
    s3_mock.head_bucket.return_value = {}
    s3_mock.get_bucket_location.return_value = {"LocationConstraint": "ap-south-1"}
    s3_mock.get_bucket_encryption.return_value = {
        "ServerSideEncryptionConfiguration": {
            "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
        }
    }
    s3_mock.get_public_access_block.return_value = {
        "PublicAccessBlockConfiguration": {
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": True,
        }
    }
    s3_mock.get_bucket_versioning.return_value = {"Status": "Enabled"}
    s3_mock.get_bucket_tagging.return_value = {"TagSet": [{"Key": "Environment", "Value": "Testing"}]}
    s3_mock.get_bucket_lifecycle_configuration.return_value = {"Rules": [{"ID": "r1"}]}

    spec = NormalizedInfrastructureSpec(
        service=AWSService.S3,
        region="ap-south-1",
        user_request="Create S3 bucket",
        service_specs=[
            ServiceResourceItem(
                logical_id="s3-1",
                service=AWSService.S3,
                config={
                    "bucket_name": "cc-verified-bkt",
                    "versioning": True,
                    "encrypted": True,
                    "block_public_access": True,
                    "tags": {"Environment": "Testing"},
                    "lifecycle_rules": [{"id": "r1", "expiration_days": 30}],
                },
            )
        ],
    )

    with patch.object(auth, "get_boto3_client", return_value=s3_mock):
        verifier = AWSVerificationService(auth_service=auth)
        report = verifier.verify_deployment(
            deployment_id="dep-s3-verif",
            spec=spec,
            resource_ids=["cc-verified-bkt"],
            expected_account_id="082229155432",
            expected_region="ap-south-1",
        )

    assert report.verification_status == VerificationStatus.VERIFIED
    prop_names = {c.property_name for c in report.checks}
    assert "Bucket Region" in prop_names
    assert "Server-Side Encryption" in prop_names
    assert "Block Public Access" in prop_names
    assert "Bucket Versioning" in prop_names
    assert "Bucket Tags" in prop_names
    assert "Lifecycle Rules" in prop_names
    assert report.resources[0].raw_details["BucketName"] == "cc-verified-bkt"
    assert report.resources[0].raw_details["Encryption"] == "AES256"


# ---------------------------------------------------------------------------
# 5. Safe Deployment-Scoped Cleanup & History Preservation
# ---------------------------------------------------------------------------

def test_s3_cleanup_requires_approval_and_blocks_non_empty_bucket(tmp_path: Path, monkeypatch):
    from dataclasses import replace
    import services.deployment_service as dep_svc_mod
    monkeypatch.setattr(
        dep_svc_mod,
        "config",
        replace(app_config.config, enable_mock_mode=False, enable_real_boto3_deploy=True),
    )

    db_path = tmp_path / "test_s3.db"
    init_db(db_path)
    repo = DeploymentRepository(db_path=db_path)
    auth = _make_auth()

    rec = DeploymentRecord(
        deployment_id="dep-s3-clean",
        user_request="Create S3 bucket cc-protected-data",
        service="s3",
        status=DeploymentStatus.COMPLETED,
        approval_status=ApprovalStatus.APPROVED,
        execution_mode="real",
        aws_account_id="082229155432",
        aws_region="ap-south-1",
        aws_resource_ids=["cc-protected-data"],
        normalized_spec={
            "service": "s3",
            "region": "ap-south-1",
            "service_specs": [
                {"logical_id": "s3-1", "service": "s3", "config": {"bucket_name": "cc-protected-data"}}
            ],
        },
    )
    repo.create(rec)

    perm_ok = MagicMock()
    perm_ok.check_cleanup_readiness.return_value = MagicMock(ready=True)
    svc = DeploymentService(repository=repo, auth_service=auth, permission_service=perm_ok)

    # 1. Requires explicit cleanup approval
    with pytest.raises(ApprovalError):
        svc.cleanup_deployment("dep-s3-clean", approved=False)

    # 2. Non-empty bucket must NOT be force-deleted
    s3_non_empty = MagicMock()
    s3_non_empty.list_object_versions.return_value = {"Versions": [{"Key": "important.db", "VersionId": "v1"}]}
    s3_non_empty.list_objects_v2.return_value = {"Contents": [{"Key": "important.db"}]}

    with patch.object(auth, "get_boto3_client", return_value=s3_non_empty):
        blocked_res = svc.cleanup_deployment("dep-s3-clean", approved=True)

    assert blocked_res["overall_status"] == "CLEANUP_BLOCKED"
    assert blocked_res["blocked_count"] == 1
    s3_non_empty.delete_objects.assert_not_called()
    s3_non_empty.delete_bucket.assert_not_called()

    # 3. Empty bucket is deleted cleanly and deployment history is preserved
    s3_empty = MagicMock()
    s3_empty.list_object_versions.return_value = {"Versions": [], "DeleteMarkers": []}
    s3_empty.list_objects_v2.return_value = {"Contents": []}

    with patch.object(auth, "get_boto3_client", return_value=s3_empty):
        ok_res = svc.cleanup_deployment("dep-s3-clean", approved=True)

    assert ok_res["overall_status"] == "CLEANED_UP"
    assert ok_res["deleted_count"] == 1
    s3_empty.delete_bucket.assert_called_once_with(Bucket="cc-protected-data")
    assert repo.get("dep-s3-clean") is not None
