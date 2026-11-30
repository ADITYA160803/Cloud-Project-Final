from dataclasses import replace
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
    RDSSpec,
    ServiceResourceItem,
    SubnetClassification,
    VerificationStatus,
)
from database.db import init_db
from database.repository import DeploymentRepository
from services.ai_parser import AIInfrastructureParser
from services.aws_auth_service import AWSAuthService, AWSCredentialsContainer
from services.aws_verification_service import AWSVerificationService
from services.boto3_deployer import Boto3Deployer
from services.boto3_service_handlers import deploy_rds_item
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

def test_rds_ai_parser_enforces_private_encryption_backups_and_strips_passwords():
    parser = AIInfrastructureParser()
    model = InterpretedInfrastructure(
        service=AWSService.RDS,
        region="ap-south-1",
        user_request="Create a PostgreSQL RDS database in my existing VPC.",
        service_specs=[
            ServiceResourceItem(
                logical_id="rds-main",
                service=AWSService.RDS,
                config={
                    "db_identifier": "app-postgres-db",
                    "engine": "postgresql",
                    "password": "should-be-stripped",
                    "master_user_password": "also-stripped",
                },
            )
        ],
    )
    parser._enforce_multi_service_rules(model, model.user_request)
    cfg = model.service_specs[0].config
    assert cfg["engine"] == "postgres"
    assert cfg["publicly_accessible"] is False
    assert cfg["storage_encrypted"] is True
    assert cfg["storage_type"] == "gp3"
    assert cfg["backup_retention_period"] == 7
    assert cfg["deletion_protection"] is True
    assert "password" not in cfg
    assert "master_user_password" not in cfg
    assert model.requires_clarification is True
    assert "Existing VPC ID required for RDS" in model.missing_information


def test_rds_spec_validation_rejects_unsupported_engine_and_invalid_identifier():
    with pytest.raises(ValueError, match="Unsupported RDS engine"):
        RDSSpec(db_identifier="valid-db", engine="oracle")
    with pytest.raises(ValueError, match="Invalid RDS db_identifier"):
        RDSSpec(db_identifier="1bad_db", engine="mysql")

    valid = RDSSpec(
        db_identifier="orders-mysql-db",
        engine="mysql",
        engine_version="8.0",
        instance_class="db.t3.micro",
        allocated_storage_gb=20,
        storage_type="gp3",
        db_name="orders",
        backup_retention_period=7,
        storage_encrypted=True,
        publicly_accessible=False,
    )
    assert valid.engine == "mysql"
    assert valid.storage_type == "gp3"


# ---------------------------------------------------------------------------
# 2. DB Subnet Group 2-AZ & Private Subnet Validation
# ---------------------------------------------------------------------------

def test_rds_planner_validates_2_az_and_rejects_public_subnet_substitution():
    dep_resolver = MagicMock()
    dep_resolver.discover_subnets.return_value = [
        {"subnet_id": "subnet-priv-a", "availability_zone": "ap-south-1a", "classification": SubnetClassification.PRIVATE_WITH_NAT},
        {"subnet_id": "subnet-pub-b", "availability_zone": "ap-south-1b", "classification": SubnetClassification.PUBLIC},
        {"subnet_id": "subnet-priv-b", "availability_zone": "ap-south-1b", "classification": SubnetClassification.PRIVATE_WITH_NAT},
    ]
    planner = InfrastructurePlanner(dependency_resolver=dep_resolver)

    # 1. Single subnet fails 2-AZ requirement
    single_sub = InterpretedInfrastructure(
        service=AWSService.RDS,
        region="ap-south-1",
        user_request="Deploy private postgres",
        service_specs=[
            ServiceResourceItem(
                logical_id="rds1",
                service=AWSService.RDS,
                config={"db_identifier": "db-1sub", "vpc_id": "vpc-1", "subnet_ids": ["subnet-priv-a"]},
            )
        ],
    )
    res1 = planner.plan(single_sub)
    assert res1.readiness == PlannerReadinessStatus.VALIDATION_FAILED
    assert any("2 subnets" in e for e in res1.validation_errors)

    # 2. 1 private + 1 public subnet for private RDS fails (never treats public as private)
    mixed_sub = InterpretedInfrastructure(
        service=AWSService.RDS,
        region="ap-south-1",
        user_request="Deploy private postgres",
        service_specs=[
            ServiceResourceItem(
                logical_id="rds1",
                service=AWSService.RDS,
                config={"db_identifier": "db-mixed", "vpc_id": "vpc-1", "subnet_ids": ["subnet-priv-a", "subnet-pub-b"], "publicly_accessible": False},
            )
        ],
    )
    res2 = planner.plan(mixed_sub)
    assert res2.readiness == PlannerReadinessStatus.VALIDATION_FAILED
    assert any("PUBLIC" in e for e in res2.validation_errors)

    # 3. 2 private subnets across 2 distinct AZs succeeds
    good_sub = InterpretedInfrastructure(
        service=AWSService.RDS,
        region="ap-south-1",
        user_request="Deploy private postgres",
        service_specs=[
            ServiceResourceItem(
                logical_id="rds1",
                service=AWSService.RDS,
                config={"db_identifier": "db-good", "vpc_id": "vpc-1", "subnet_ids": ["subnet-priv-a", "subnet-priv-b"], "publicly_accessible": False},
            )
        ],
    )
    res3 = planner.plan(good_sub)
    assert res3.readiness == PlannerReadinessStatus.READY


# ---------------------------------------------------------------------------
# 3. Boto3 Deployment & Credential Redaction
# ---------------------------------------------------------------------------

def test_deploy_rds_item_creates_subnet_group_param_group_and_db_without_logging_password():
    rds_mock = MagicMock()
    ref_map = {}
    recorded = []
    logs = []
    item = ServiceResourceItem(
        logical_id="rds-pg",
        service=AWSService.RDS,
        config={
            "db_identifier": "cc-pg-prod",
            "engine": "postgres",
            "engine_version": "15.4",
            "instance_class": "db.t3.micro",
            "allocated_storage_gb": 20,
            "storage_type": "gp3",
            "db_name": "appdb",
            "master_username": "dbadmin",
            "subnet_ids": ["subnet-a", "subnet-b"],
            "security_group_ids": ["sg-db"],
            "publicly_accessible": False,
            "storage_encrypted": True,
            "backup_retention_period": 7,
            "deletion_protection": True,
            "parameters": {"max_connections": "100"},
            "tags": {"Environment": "Testing"},
        },
    )
    deploy_rds_item(
        rds_mock,
        item,
        ref_map,
        lambda t, rid, addr: recorded.append((t, rid, addr)),
        lambda s, m: logs.append(f"[{s}] {m}"),
        wait_delay=0,
        wait_attempts=1,
    )

    rds_mock.create_db_subnet_group.assert_called_once()
    rds_mock.create_db_parameter_group.assert_called_once()
    rds_mock.modify_db_parameter_group.assert_called_once()
    rds_mock.create_db_instance.assert_called_once()

    kw = rds_mock.create_db_instance.call_args.kwargs
    assert kw["Engine"] == "postgres"
    assert kw["StorageType"] == "gp3"
    assert kw["StorageEncrypted"] is True
    assert kw["PubliclyAccessible"] is False
    assert kw["BackupRetentionPeriod"] == 7
    assert kw["DeletionProtection"] is True
    assert kw["DBName"] == "appdb"
    assert kw["DBParameterGroupName"] == "cc-pg-prod-params"
    assert len(kw["MasterUserPassword"]) >= 16
    # Password must never appear in logs or recorded resources
    joined_logs = "\n".join(logs)
    assert kw["MasterUserPassword"] not in joined_logs
    assert ref_map["rds-pg"] == "cc-pg-prod"


# ---------------------------------------------------------------------------
# 4. Verification
# ---------------------------------------------------------------------------

def test_rds_verification_checks_all_properties_without_exposing_credentials():
    auth = _make_auth()
    rds_mock = MagicMock()
    rds_mock.describe_db_instances.return_value = {
        "DBInstances": [
            {
                "DBInstanceIdentifier": "cc-pg-prod",
                "DBInstanceStatus": "available",
                "Engine": "postgres",
                "EngineVersion": "15.4",
                "DBInstanceClass": "db.t3.micro",
                "AllocatedStorage": 20,
                "StorageType": "gp3",
                "StorageEncrypted": True,
                "PubliclyAccessible": False,
                "BackupRetentionPeriod": 7,
                "DBSubnetGroup": {"DBSubnetGroupName": "cc-pg-prod-subnets"},
                "VpcSecurityGroups": [{"VpcSecurityGroupId": "sg-db", "Status": "active"}],
            }
        ]
    }
    spec = NormalizedInfrastructureSpec(
        service=AWSService.RDS,
        region="ap-south-1",
        user_request="Create postgres RDS",
        service_specs=[
            ServiceResourceItem(
                logical_id="rds1",
                service=AWSService.RDS,
                config={
                    "db_identifier": "cc-pg-prod",
                    "engine": "postgres",
                    "engine_version": "15.4",
                    "instance_class": "db.t3.micro",
                    "allocated_storage_gb": 20,
                    "storage_type": "gp3",
                    "storage_encrypted": True,
                    "publicly_accessible": False,
                    "backup_retention_period": 7,
                },
            )
        ],
    )
    with patch.object(auth, "get_boto3_client", return_value=rds_mock):
        verifier = AWSVerificationService(auth_service=auth)
        report = verifier.verify_deployment(
            deployment_id="dep-rds-verif",
            spec=spec,
            resource_ids=["cc-pg-prod"],
            expected_account_id="082229155432",
            expected_region="ap-south-1",
        )

    assert report.verification_status == VerificationStatus.VERIFIED
    prop_names = {c.property_name for c in report.checks}
    assert "Engine & Version" in prop_names
    assert "Instance Class" in prop_names
    assert "Storage" in prop_names
    assert "Storage Encryption" in prop_names
    assert "Public Accessibility" in prop_names
    assert "Backup Retention" in prop_names
    assert "DB Subnet Group" in prop_names
    assert "Security Groups" in prop_names
    assert "MasterUserPassword" not in str(report.model_dump())


# ---------------------------------------------------------------------------
# 5. Cleanup Approval, Deletion Protection & Snapshot Confirmation
# ---------------------------------------------------------------------------

def test_rds_cleanup_respects_approval_deletion_protection_and_snapshot_confirmation(tmp_path: Path, monkeypatch):
    import services.deployment_service as dep_svc_mod
    monkeypatch.setattr(
        dep_svc_mod,
        "config",
        replace(app_config.config, enable_mock_mode=False, enable_real_boto3_deploy=True),
    )

    db_path = tmp_path / "test_rds.db"
    init_db(db_path)
    repo = DeploymentRepository(db_path=db_path)
    auth = _make_auth()

    rec = DeploymentRecord(
        deployment_id="dep-rds-clean",
        user_request="Create postgres RDS cc-pg-prod",
        service="rds",
        status=DeploymentStatus.COMPLETED,
        approval_status=ApprovalStatus.APPROVED,
        execution_mode="real",
        aws_account_id="082229155432",
        aws_region="ap-south-1",
        aws_resource_ids=["cc-pg-prod-subnets", "cc-pg-prod"],
        normalized_spec={
            "service": "rds",
            "region": "ap-south-1",
            "service_specs": [
                {"logical_id": "rds1", "service": "rds", "config": {"db_identifier": "cc-pg-prod"}}
            ],
        },
    )
    repo.create(rec)
    perm_ok = MagicMock()
    perm_ok.check_cleanup_readiness.return_value = MagicMock(ready=True)
    svc = DeploymentService(repository=repo, auth_service=auth, permission_service=perm_ok)

    # 1. Requires explicit cleanup approval
    with pytest.raises(ApprovalError):
        svc.cleanup_deployment("dep-rds-clean", approved=False)

    # 2. Blocks when DeletionProtection=True
    rds_protected = MagicMock()
    rds_protected.describe_db_instances.return_value = {
        "DBInstances": [{"DBInstanceIdentifier": "cc-pg-prod", "DeletionProtection": True}]
    }
    with patch.object(auth, "get_boto3_client", return_value=rds_protected):
        res_prot = svc.cleanup_deployment("dep-rds-clean", approved=True, rds_skip_final_snapshot=True)
    assert res_prot["results"][0]["status"] == "BLOCKED"
    rds_protected.delete_db_instance.assert_not_called()

    # 3. Blocks when final-snapshot / skip-final-snapshot not explicitly confirmed
    rds_unconfirmed = MagicMock()
    rds_unconfirmed.describe_db_instances.return_value = {
        "DBInstances": [{"DBInstanceIdentifier": "cc-pg-prod", "DeletionProtection": False}]
    }
    with patch.object(auth, "get_boto3_client", return_value=rds_unconfirmed):
        res_unconf = svc.cleanup_deployment("dep-rds-clean", approved=True)
    assert res_unconf["results"][0]["status"] == "BLOCKED"
    rds_unconfirmed.delete_db_instance.assert_not_called()

    # 4. Succeeds with explicit confirmation and preserves deployment history
    rds_unconfirmed.reset_mock()
    with patch.object(auth, "get_boto3_client", return_value=rds_unconfirmed):
        res_ok = svc.cleanup_deployment("dep-rds-clean", approved=True, rds_skip_final_snapshot=True)
    assert res_ok["overall_status"] == "CLEANED_UP"
    rds_unconfirmed.delete_db_instance.assert_called_once_with(
        DBInstanceIdentifier="cc-pg-prod",
        SkipFinalSnapshot=True,
    )
    rds_unconfirmed.delete_db_subnet_group.assert_called_once_with(DBSubnetGroupName="cc-pg-prod-subnets")
    assert repo.get("dep-rds-clean") is not None
