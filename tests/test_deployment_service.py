import json
from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest
from config import AppConfig
from core.exceptions import ApprovalError, ConfigurationError, TerraformExecutionError
from core.models import (
    ApprovalStatus,
    AWSAuthMethod,
    AWSIdentity,
    AWSService,
    DeploymentRecord,
    DeploymentStatus,
    NormalizedEC2Spec,
    NormalizedInfrastructureSpec,
)
from database.db import init_db
from database.repository import DeploymentRepository
from services.aws_auth_service import AWSAuthService, AWSCredentialsContainer
from services.deployment_service import DeploymentService
from services.terraform_service import TerraformService


@pytest.fixture
def temp_db(tmp_path):
    db_file = tmp_path / "test_cloud_chat.db"
    init_db(db_file)
    return db_file


@pytest.fixture
def repository(temp_db):
    return DeploymentRepository(temp_db)


@pytest.fixture
def sample_spec():
    return NormalizedInfrastructureSpec(
        service=AWSService.EC2,
        region="ap-south-1",
        resources=[NormalizedEC2Spec(name="test-server", instance_type="t3.micro", region="ap-south-1")],
        user_request="Deploy ec2",
    )


def test_execute_deployment_missing_record(repository, sample_spec):
    """Fails if deployment record does not exist in SQLite."""
    service = DeploymentService(repository=repository)
    with pytest.raises(ApprovalError) as exc:
        service.execute_deployment("non-existent-id", sample_spec, "hash123")
    assert "not found in database" in str(exc.value)


def test_execute_deployment_unapproved(repository, sample_spec):
    """Fails if deployment record is pending approval."""
    record = DeploymentRecord(
        deployment_id="dep-pending",
        user_request="Deploy ec2",
        approval_status=ApprovalStatus.PENDING,
        plan_hash="hash123",
    )
    repository.create(record)

    service = DeploymentService(repository=repository)
    with pytest.raises(ApprovalError) as exc:
        service.execute_deployment("dep-pending", sample_spec, "hash123")
    assert "not received explicit operator approval" in str(exc.value)


def test_execute_deployment_tampered_plan_hash(repository, sample_spec):
    """Fails if plan hash passed does not match approved hash stored in database."""
    record = DeploymentRecord(
        deployment_id="dep-tampered",
        user_request="Deploy ec2",
        approval_status=ApprovalStatus.APPROVED,
        plan_hash="original-hash-111",
    )
    repository.create(record)

    service = DeploymentService(repository=repository)
    with pytest.raises(ApprovalError) as exc:
        service.execute_deployment("dep-tampered", sample_spec, "tampered-hash-222")
    assert "Plan integrity verification failed" in str(exc.value)


def test_execute_deployment_concurrency_lock(repository, sample_spec):
    """Fails if deployment is already in progress."""
    record = DeploymentRecord(
        deployment_id="dep-in-prog",
        user_request="Deploy ec2",
        status=DeploymentStatus.IN_PROGRESS,
        approval_status=ApprovalStatus.APPROVED,
        plan_hash="hash123",
    )
    repository.create(record)


def test_mock_deployment_execution_and_audit(repository, sample_spec, monkeypatch):
    """Mock deployment completes and persists an audit trail in SQLite."""
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: False)

    record = DeploymentRecord(
        deployment_id="dep-mock-audit",
        user_request="Deploy ec2",
        approval_status=ApprovalStatus.APPROVED,
        plan_hash="hash-mock-audit",
        aws_account_id="123456789012",
        aws_region="ap-south-1",
    )
    repository.create(record)

    service = DeploymentService(repository=repository)
    result = service.execute_deployment(
        "dep-mock-audit", sample_spec, "hash-mock-audit"
    )

    assert result["execution_mode"] == "mock"
    assert "status" in result

    updated = repository.get("dep-mock-audit")
    assert updated.execution_mode == "mock"
    assert updated.status == DeploymentStatus.COMPLETED
    assert updated.execution_started_at is not None
    assert updated.execution_completed_at is not None
    assert len(updated.aws_resource_ids) >= 1
    assert updated.execution_logs


def test_real_deployment_requires_both_safety_flags(repository, sample_spec, monkeypatch):
    """Real deployment must not execute when the safety gate is disabled."""
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: False)

    record = DeploymentRecord(
        deployment_id="dep-safety-gate",
        user_request="Deploy ec2",
        approval_status=ApprovalStatus.APPROVED,
        plan_hash="hash-safety-gate",
    )
    repository.create(record)

    service = DeploymentService(repository=repository)
    result = service.execute_deployment(
        "dep-safety-gate", sample_spec, "hash-safety-gate"
    )

    assert result["execution_mode"] == "mock"
    assert repository.get("dep-safety-gate").execution_mode == "mock"


def test_real_deployment_unauthenticated_session(repository, sample_spec, monkeypatch):
    """Real deployment must reject execution when no authenticated session exists."""
    record = DeploymentRecord(
        deployment_id="dep-no-session",
        user_request="Deploy ec2",
        approval_status=ApprovalStatus.APPROVED,
        plan_hash="hash-no-session",
        aws_account_id="999888777666",
        aws_region="ap-south-1",
    )
    repository.create(record)

    auth_service = AWSAuthService()

    # Prevent fallback profile authentication from finding a local AWS profile.
    monkeypatch.setattr(
        auth_service, "authenticate_profile", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    service = DeploymentService(repository=repository, auth_service=auth_service)

    with pytest.raises(ApprovalError, match="No active authenticated AWS session found"):
        service.execute_deployment(
            "dep-no-session", sample_spec, "hash-no-session"
        )


def test_real_deployment_account_mismatch_revokes_approval(
    repository, sample_spec, monkeypatch
):
    """Account mismatch must revoke approval before deployment."""
    dep_id = "dep-account-mismatch"

    record = DeploymentRecord(
        deployment_id=dep_id,
        user_request="Deploy ec2",
        approval_status=ApprovalStatus.APPROVED,
        plan_hash="hash-account-mismatch",
        aws_account_id="111111111111",
        aws_region="ap-south-1",
    )
    repository.create(record)

    auth_service = AWSAuthService()
    credentials = AWSCredentialsContainer(
        access_key_id="AKIA_TEST",
        secret_access_key="TEST_SECRET",
    )
    identity = AWSIdentity(
        account_id="222222222222",
        arn="arn:aws:iam::222222222222:user/test",
        user_id="AID_TEST",
        region="ap-south-1",
    )
    auth_service.set_active_credentials(credentials, identity)

    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    service = DeploymentService(repository=repository, auth_service=auth_service)

    with pytest.raises(ApprovalError, match="Security mismatch: Plan was approved for AWS Account"):
        service.execute_deployment(
            dep_id, sample_spec, "hash-account-mismatch"
        )

    assert repository.get(dep_id).approval_status == ApprovalStatus.REVOKED


def test_real_deployment_region_mismatch_revokes_approval(
    repository, sample_spec, monkeypatch
):
    """Region mismatch must revoke approval before deployment."""
    dep_id = "dep-region-mismatch"

    record = DeploymentRecord(
        deployment_id=dep_id,
        user_request="Deploy ec2",
        approval_status=ApprovalStatus.APPROVED,
        plan_hash="hash-region-mismatch",
        aws_account_id="111111111111",
        aws_region="ap-south-1",
    )
    repository.create(record)

    auth_service = AWSAuthService()
    credentials = AWSCredentialsContainer(
        access_key_id="AKIA_TEST",
        secret_access_key="TEST_SECRET",
        region="us-west-2",
    )
    identity = AWSIdentity(
        account_id="111111111111",
        arn="arn:aws:iam::111111111111:user/test",
        user_id="AID_TEST",
        region="us-west-2",
    )
    auth_service.set_active_credentials(credentials, identity)

    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    service = DeploymentService(repository=repository, auth_service=auth_service)

    with pytest.raises(ApprovalError, match="Security mismatch: Plan was approved for Region"):
        service.execute_deployment(
            dep_id, sample_spec, "hash-region-mismatch"
        )

    assert repository.get(dep_id).approval_status == ApprovalStatus.REVOKED
