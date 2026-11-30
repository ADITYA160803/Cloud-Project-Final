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
    ECRRepositorySpec,
    ECSSpec,
    InterpretedInfrastructure,
    NormalizedInfrastructureSpec,
    PlannerReadinessStatus,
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
from services.boto3_service_handlers import (
    cleanup_resources,
    deploy_ecr_item,
    deploy_ecs_item,
)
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
# 1. AI Parsing & Model Validation
# ---------------------------------------------------------------------------

def test_ecr_ecs_ai_parser_clarifies_missing_inputs():
    parser = AIInfrastructureParser()
    model = InterpretedInfrastructure(
        service=AWSService.MULTI_SERVICE,
        region="ap-south-1",
        user_request="Create an ECR repository and deploy my Docker image using ECS Fargate in my existing VPC.",
        service_specs=[
            ServiceResourceItem(logical_id="ecr1", service=AWSService.ECR, config={"repository_name": ""}),
            ServiceResourceItem(logical_id="ecs1", service=AWSService.ECS, config={"cluster_name": "c1"}),
        ],
    )
    parser._enforce_multi_service_rules(model, model.user_request)
    assert model.requires_clarification is True
    assert "ECR repository name required" in model.missing_information
    assert "Container image URI or ECR reference required for ECS" in model.missing_information
    assert "Existing VPC/Subnet selection required for ECS" in model.missing_information


def test_ecr_and_ecs_fargate_cpu_memory_validation():
    with pytest.raises(ValueError, match="Invalid ECR repository_name"):
        ECRRepositorySpec(repository_name="Invalid_Repo!")
    with pytest.raises(ValueError, match="Invalid image_tag_mutability"):
        ECRRepositorySpec(repository_name="valid-repo", image_tag_mutability="FIXED")

    with pytest.raises(ValueError, match="Incompatible Fargate memory"):
        ECSSpec(cpu="256", memory="4096")
    with pytest.raises(ValueError, match="Unsupported Fargate CPU"):
        ECSSpec(cpu="999", memory="512")

    valid_ecs = ECSSpec(
        cluster_name="prod-cluster",
        service_name="api-svc",
        task_family="api-task",
        container_name="api",
        image="082229155432.dkr.ecr.ap-south-1.amazonaws.com/api:1.0",
        container_port=8080,
        cpu="1024",
        memory="2048",
        desired_count=2,
    )
    assert valid_ecs.cpu == "1024"
    assert valid_ecs.memory == "2048"


# ---------------------------------------------------------------------------
# 2. Planner Networking & Plan Actions
# ---------------------------------------------------------------------------

def test_ecs_planner_blocks_isolated_private_subnet_without_nat_or_endpoints():
    dep_resolver = MagicMock()
    dep_resolver.discover_subnets.return_value = [
        {"subnet_id": "subnet-iso-a", "availability_zone": "ap-south-1a", "classification": SubnetClassification.ISOLATED},
        {"subnet_id": "subnet-pub-b", "availability_zone": "ap-south-1b", "classification": SubnetClassification.PUBLIC},
    ]
    planner = InfrastructurePlanner(dependency_resolver=dep_resolver)

    iso_interp = InterpretedInfrastructure(
        service=AWSService.ECS,
        region="ap-south-1",
        user_request="Deploy Fargate in private subnet",
        service_specs=[
            ServiceResourceItem(
                logical_id="ecs1",
                service=AWSService.ECS,
                config={
                    "service_name": "api",
                    "image": "082229155432.dkr.ecr.ap-south-1.amazonaws.com/api:latest",
                    "execution_role_arn": "arn:aws:iam::082229155432:role/ecsExec",
                    "subnet_ids": ["subnet-iso-a"],
                    "security_group_ids": ["sg-1"],
                    "assign_public_ip": False,
                },
            )
        ],
    )
    res_iso = planner.plan(iso_interp)
    assert res_iso.readiness == PlannerReadinessStatus.VALIDATION_FAILED
    assert any("ISOLATED" in e for e in res_iso.validation_errors)

    # Public subnet with assign_public_ip=True succeeds and records public IP implication
    pub_interp = InterpretedInfrastructure(
        service=AWSService.ECS,
        region="ap-south-1",
        user_request="Deploy Fargate in public subnet",
        service_specs=[
            ServiceResourceItem(
                logical_id="ecs1",
                service=AWSService.ECS,
                config={
                    "service_name": "api",
                    "image": "082229155432.dkr.ecr.ap-south-1.amazonaws.com/api:latest",
                    "execution_role_arn": "arn:aws:iam::082229155432:role/ecsExec",
                    "subnet_ids": ["subnet-pub-b"],
                    "security_group_ids": ["sg-1"],
                    "assign_public_ip": True,
                },
            )
        ],
    )
    res_pub = planner.plan(pub_interp)
    assert res_pub.readiness == PlannerReadinessStatus.READY
    assert any("assign_public_ip=ENABLED" in a for a in res_pub.assumptions)

    tf_plan = Boto3Deployer(auth_service=_make_auth()).build_plan("dep-ecs-1", res_pub.normalized_spec)
    types = [a["type"] for a in tf_plan.actions]
    assert "aws_ecs_cluster" in types
    assert "aws_ecs_task_definition" in types
    assert "aws_ecs_service" in types


# ---------------------------------------------------------------------------
# 3. Boto3 ECR & ECS Deployment
# ---------------------------------------------------------------------------

def test_deploy_ecr_and_ecs_fargate_and_reuse_behavior():
    ecr_mock = MagicMock()
    ecr_mock.create_repository.return_value = {
        "repository": {"repositoryUri": "082229155432.dkr.ecr.ap-south-1.amazonaws.com/my-api"}
    }
    ref_map = {"exec1": "arn:aws:iam::082229155432:role/ecsExec"}
    recorded = []
    ecr_item = ServiceResourceItem(
        logical_id="ecr1",
        service=AWSService.ECR,
        config={"repository_name": "my-api", "image_tag_mutability": "IMMUTABLE", "tags": {"Env": "Test"}},
    )
    deploy_ecr_item(ecr_mock, ecr_item, ref_map, lambda t, r, a: recorded.append((t, r)), lambda *a: None)
    assert ref_map["ecr1"] == "082229155432.dkr.ecr.ap-south-1.amazonaws.com/my-api"
    assert ("ecr_repository", "my-api") in recorded

    # Existing repo with reuse_existing=False must fail cleanly
    ecr_dup = MagicMock()
    ecr_dup.create_repository.side_effect = ClientError(
        {"Error": {"Code": "RepositoryAlreadyExistsException", "Message": "Exists"}},
        "CreateRepository",
    )
    with pytest.raises(ValueError, match="reuse_existing=True"):
        deploy_ecr_item(ecr_dup, ecr_item, {}, lambda *a: None, lambda *a: None)

    # ECS Fargate deployment
    ecs_mock = MagicMock()
    ecs_mock.register_task_definition.return_value = {
        "taskDefinition": {"taskDefinitionArn": "arn:aws:ecs:ap-south-1:082229155432:task-definition/api-task:1"}
    }
    ecs_mock.describe_services.return_value = {"services": [{"status": "ACTIVE"}]}
    ecs_item = ServiceResourceItem(
        logical_id="ecs1",
        service=AWSService.ECS,
        config={
            "cluster_name": "my-cluster",
            "service_name": "my-svc",
            "task_family": "api-task",
            "container_name": "api",
            "ecr_ref": "ecr1",
            "container_port": 8080,
            "cpu": "1024",
            "memory": "2048",
            "desired_count": 2,
            "execution_role_ref": "exec1",
            "environment": {"DB_PASS": "secret-val"},
            "health_check": {"command": ["CMD-SHELL", "curl -f http://localhost:8080/health || exit 1"]},
            "subnet_ids": ["subnet-pub-b"],
            "security_group_ids": ["sg-1"],
            "assign_public_ip": True,
        },
    )
    logs = []
    deploy_ecs_item(
        ecs_mock,
        "ap-south-1",
        ecs_item,
        ref_map,
        lambda t, r, a: recorded.append((t, r)),
        lambda s, m: logs.append(f"[{s}] {m}"),
    )
    td_kw = ecs_mock.register_task_definition.call_args.kwargs
    assert td_kw["requiresCompatibilities"] == ["FARGATE"]
    assert td_kw["cpu"] == "1024"
    assert td_kw["memory"] == "2048"
    assert td_kw["containerDefinitions"][0]["healthCheck"]["command"][0] == "CMD-SHELL"
    assert "secret-val" not in "\n".join(logs)
    ecs_mock.create_service.assert_called_once()
    ecs_mock.describe_services.assert_called_once()


# ---------------------------------------------------------------------------
# 4. Verification
# ---------------------------------------------------------------------------

def test_ecr_and_ecs_verification_checks_live_properties():
    auth = _make_auth()
    ecr_mock = MagicMock()
    ecr_mock.describe_repositories.return_value = {
        "repositories": [
            {
                "repositoryName": "my-api",
                "repositoryUri": "082229155432.dkr.ecr.ap-south-1.amazonaws.com/my-api",
                "imageTagMutability": "IMMUTABLE",
                "imageScanningConfiguration": {"scanOnPush": True},
            }
        ]
    }
    ecs_mock = MagicMock()
    ecs_mock.describe_clusters.return_value = {"clusters": [{"clusterName": "my-cluster", "status": "ACTIVE"}]}
    ecs_mock.describe_services.return_value = {
        "services": [
            {
                "serviceName": "my-svc",
                "status": "ACTIVE",
                "desiredCount": 2,
                "runningCount": 2,
                "taskDefinition": "arn:aws:ecs:ap-south-1:082229155432:task-definition/api-task:1",
                "networkConfiguration": {
                    "awsvpcConfiguration": {
                        "subnets": ["subnet-pub-b"],
                        "securityGroups": ["sg-1"],
                        "assignPublicIp": "ENABLED",
                    }
                },
            }
        ]
    }
    ecs_mock.describe_task_definition.return_value = {
        "taskDefinition": {
            "family": "api-task",
            "revision": 1,
            "cpu": "1024",
            "memory": "2048",
            "executionRoleArn": "arn:aws:iam::082229155432:role/ecsExec",
        }
    }

    spec = NormalizedInfrastructureSpec(
        service=AWSService.MULTI_SERVICE,
        region="ap-south-1",
        user_request="Deploy ECR + ECS",
        service_specs=[
            ServiceResourceItem(
                logical_id="ecr1",
                service=AWSService.ECR,
                config={"repository_name": "my-api", "image_tag_mutability": "IMMUTABLE", "scan_on_push": True},
            ),
            ServiceResourceItem(
                logical_id="ecs1",
                service=AWSService.ECS,
                config={
                    "cluster_name": "my-cluster",
                    "service_name": "my-svc",
                    "cpu": "1024",
                    "memory": "2048",
                    "desired_count": 2,
                    "subnet_ids": ["subnet-pub-b"],
                    "security_group_ids": ["sg-1"],
                    "assign_public_ip": True,
                },
            ),
        ],
    )
    with patch.object(auth, "get_boto3_client", side_effect=lambda s, **kw: ecr_mock if s == "ecr" else ecs_mock):
        verifier = AWSVerificationService(auth_service=auth)
        report = verifier.verify_deployment(
            deployment_id="dep-ecs-verif",
            spec=spec,
            resource_ids=["my-api", "my-cluster"],
            expected_account_id="082229155432",
            expected_region="ap-south-1",
        )

    assert report.verification_status == VerificationStatus.VERIFIED
    names = {c.property_name for c in report.checks}
    assert "Image Tag Mutability" in names
    assert "Scan On Push" in names
    assert "Service (my-svc)" in names
    assert "Task Definition" in names
    assert "Network Configuration (awsvpc)" in names


# ---------------------------------------------------------------------------
# 5. Cleanup Ordering, Non-Empty ECR Block & Partial Failure
# ---------------------------------------------------------------------------

def test_ecr_ecs_cleanup_order_and_blocks_non_empty_ecr(tmp_path: Path, monkeypatch):
    import services.deployment_service as dep_svc_mod
    monkeypatch.setattr(
        dep_svc_mod,
        "config",
        replace(app_config.config, enable_mock_mode=False, enable_real_boto3_deploy=True),
    )

    db_path = tmp_path / "test_ecr_ecs.db"
    init_db(db_path)
    repo = DeploymentRepository(db_path=db_path)
    auth = _make_auth()

    rec = DeploymentRecord(
        deployment_id="dep-ecs-clean",
        user_request="Deploy ECR + ECS",
        service="multi_service",
        status=DeploymentStatus.COMPLETED,
        approval_status=ApprovalStatus.APPROVED,
        execution_mode="real",
        aws_account_id="082229155432",
        aws_region="ap-south-1",
        aws_resource_ids=[
            "my-api",
            "my-cluster",
            "arn:aws:ecs:ap-south-1:082229155432:task-definition/api-task:1",
            "my-cluster/my-svc",
        ],
        normalized_spec={
            "service": "multi_service",
            "region": "ap-south-1",
            "service_specs": [
                {"logical_id": "ecr1", "service": "ecr", "config": {"repository_name": "my-api"}},
                {"logical_id": "ecs1", "service": "ecs", "config": {"cluster_name": "my-cluster", "service_name": "my-svc"}},
            ],
        },
    )
    repo.create(rec)
    perm_ok = MagicMock()
    perm_ok.check_cleanup_readiness.return_value = MagicMock(ready=True)
    svc = DeploymentService(repository=repo, auth_service=auth, permission_service=perm_ok)

    with pytest.raises(ApprovalError):
        svc.cleanup_deployment("dep-ecs-clean", approved=False)

    order = []
    ecs_mock = MagicMock()
    ecs_mock.update_service.side_effect = lambda **kw: order.append("ecs_service_scale0")
    ecs_mock.delete_service.side_effect = lambda **kw: order.append("ecs_service_delete")
    ecs_mock.deregister_task_definition.side_effect = lambda **kw: order.append("ecs_task_def")
    ecs_mock.list_services.return_value = {"serviceArns": []}
    ecs_mock.list_tasks.return_value = {"taskArns": []}
    ecs_mock.delete_cluster.side_effect = lambda **kw: order.append("ecs_cluster")

    ecr_non_empty = MagicMock()
    ecr_non_empty.list_images.return_value = {"imageIds": [{"imageTag": "1.0"}]}

    with patch.object(auth, "get_boto3_client", side_effect=lambda s, **kw: ecr_non_empty if s == "ecr" else ecs_mock):
        res = svc.cleanup_deployment("dep-ecs-clean", approved=True)

    assert order == ["ecs_service_scale0", "ecs_service_delete", "ecs_task_def", "ecs_cluster"]
    by_id = {r["id"]: r["status"] for r in res["results"]}
    assert by_id["my-cluster/my-svc"] == "DELETED"
    assert by_id["my-cluster"] == "DELETED"
    assert by_id["my-api"] == "BLOCKED"
    ecr_non_empty.delete_repository.assert_not_called()
    assert repo.get("dep-ecs-clean") is not None
