from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from config import AppConfig, config
from core.exceptions import ApprovalError
from core.models import (
    ApprovalStatus,
    AWSIdentity,
    AWSService,
    DeploymentRecord,
    DeploymentStatus,
    InterpretedInfrastructure,
    PlannerReadinessStatus,
    ServiceResourceItem,
    VerificationStatus,
)
from database.db import init_db
from database.repository import DeploymentRepository
from services.ai_parser import AIInfrastructureParser
from services.aws_auth_service import AWSAuthService, AWSCredentialsContainer
from services.aws_verification_service import AWSVerificationService
from services.boto3_deployer import Boto3Deployer, spec_hash
from services.boto3_service_handlers import CLEANUP_ORDER, cleanup_resources
from services.deployment_service import DeploymentService
from services.infrastructure_planner import InfrastructurePlanner


@pytest.fixture
def temp_repo(tmp_path):
    db_file = tmp_path / "test_multi_svc.db"
    init_db(db_file)
    return DeploymentRepository(db_path=db_file)


def test_ai_parser_multi_service_and_clarification_rules(monkeypatch):
    parser = AIInfrastructureParser(provider="groq")
    raw_json = """{
      "service": "multi_service",
      "region": "mumbai",
      "resources": [],
      "service_specs": [
        {"logical_id": "bucket1", "service": "s3", "depends_on": [], "config": {"bucket_name": ""}},
        {"logical_id": "fn1", "service": "lambda", "depends_on": [], "config": {"function_name": "api-fn"}}
      ],
      "assumptions": [],
      "missing_information": [],
      "requires_clarification": false,
      "clarification_question": null
    }"""
    monkeypatch.setattr(parser, "_call_groq", lambda prompt: raw_json)
    res = parser.parse("Create an S3 bucket and Lambda function in Mumbai")

    assert res.region == "ap-south-1"
    assert res.requires_clarification is True
    assert "S3 bucket name required" in res.missing_information
    assert "Lambda deployment code or container image required" in res.missing_information


def test_planner_dependency_ordering_and_cycle_detection():
    planner = InfrastructurePlanner()
    # Intentionally provide items out of dependency order
    items = [
        ServiceResourceItem(
            logical_id="ecs_app",
            service=AWSService.ECS,
            config={
                "cluster_name": "app-cluster",
                "service_name": "app-svc",
                "ecr_ref": "repo1",
                "execution_role_ref": "role1",
                "log_group_ref": "logs1",
                "subnet_refs": ["vpc1:pub_a"],
                "security_group_refs": ["sg1"],
            },
        ),
        ServiceResourceItem(
            logical_id="repo1",
            service=AWSService.ECR,
            config={"repository_name": "app-repo"},
        ),
        ServiceResourceItem(
            logical_id="logs1",
            service=AWSService.CLOUDWATCH,
            config={"log_group_name": "/ecs/app"},
        ),
        ServiceResourceItem(
            logical_id="role1",
            service=AWSService.IAM,
            config={"name": "ecs-exec-role", "assume_role_service": "ecs-tasks.amazonaws.com"},
        ),
        ServiceResourceItem(
            logical_id="sg1",
            service=AWSService.SECURITY_GROUP,
            config={"name": "app-sg", "vpc_ref": "vpc1"},
        ),
        ServiceResourceItem(
            logical_id="vpc1",
            service=AWSService.VPC,
            config={
                "name": "main-vpc",
                "cidr_block": "10.0.0.0/16",
                "create_igw": True,
                "subnets": [{"name": "pub_a", "cidr_block": "10.0.1.0/24", "is_public": True}],
            },
        ),
    ]
    interp = InterpretedInfrastructure(
        service=AWSService.MULTI_SERVICE,
        region="ap-south-1",
        service_specs=items,
        user_request="Deploy VPC, SG, IAM, CloudWatch, ECR, and ECS",
    )
    plan = planner.plan(interp)
    assert plan.readiness == PlannerReadinessStatus.READY
    order = plan.normalized_spec.dependency_order
    assert order.index("vpc1") < order.index("sg1")
    assert order.index("sg1") < order.index("ecs_app")
    assert order.index("role1") < order.index("ecs_app")
    assert order.index("repo1") < order.index("ecs_app")
    assert order.index("logs1") < order.index("ecs_app")

    # Circular dependency detection
    cyc_items = [
        ServiceResourceItem(logical_id="a", service=AWSService.S3, depends_on=["b"], config={"bucket_name": "b1"}),
        ServiceResourceItem(logical_id="b", service=AWSService.S3, depends_on=["a"], config={"bucket_name": "b2"}),
    ]
    cyc_plan = planner.plan(InterpretedInfrastructure(service=AWSService.S3, region="ap-south-1", service_specs=cyc_items, user_request="cycle"))
    assert cyc_plan.readiness == PlannerReadinessStatus.VALIDATION_FAILED
    assert any("Circular dependency" in e for e in cyc_plan.validation_errors)


def test_build_plan_and_security_flags_for_multi_service():
    planner = InfrastructurePlanner()
    interp = InterpretedInfrastructure(
        service=AWSService.MULTI_SERVICE,
        region="ap-south-1",
        service_specs=[
            ServiceResourceItem(
                logical_id="pub_s3",
                service=AWSService.S3,
                config={"bucket_name": "my-test-bucket-123", "block_public_access": False, "encrypted": False},
            ),
            ServiceResourceItem(
                logical_id="pub_rds",
                service=AWSService.RDS,
                config={"db_identifier": "test-db", "publicly_accessible": True, "storage_encrypted": False},
            ),
        ],
        user_request="Deploy S3 and RDS",
    )
    plan_res = planner.plan(interp)
    b_plan = Boto3Deployer().build_plan("dep-ms-1", plan_res.normalized_spec)

    assert b_plan.plan_passed is True
    assert b_plan.to_add == 2
    assert b_plan.plan_hash == spec_hash(plan_res.normalized_spec)
    assert len(b_plan.security_scan.unresolved_findings) == 4


def test_deploy_stack_all_services_and_cross_references():
    ec2_mock = MagicMock()
    ec2_mock.create_vpc.return_value = {"Vpc": {"VpcId": "vpc-new1"}}
    ec2_mock.create_internet_gateway.return_value = {"InternetGateway": {"InternetGatewayId": "igw-new1"}}
    ec2_mock.create_subnet.return_value = {"Subnet": {"SubnetId": "subnet-new1"}}
    ec2_mock.create_route_table.return_value = {"RouteTable": {"RouteTableId": "rtb-new1"}}
    ec2_mock.create_security_group.return_value = {"GroupId": "sg-new1"}

    iam_mock = MagicMock()
    iam_mock.create_role.return_value = {"Role": {"Arn": "arn:aws:iam::082229155432:role/fn-role"}}

    s3_mock = MagicMock()
    logs_mock = MagicMock()
    logs_mock.create_log_group.side_effect = ClientError(
        {"Error": {"Code": "ResourceAlreadyExistsException", "Message": "Already exists"}},
        "CreateLogGroup",
    )
    cw_mock = MagicMock()
    ecr_mock = MagicMock()
    ecr_mock.create_repository.return_value = {"repository": {"repositoryUri": "082229155432.dkr.ecr.ap-south-1.amazonaws.com/app"}}

    rds_mock = MagicMock()
    lam_mock = MagicMock()
    lam_mock.create_function.side_effect = [
        ClientError({"Error": {"Code": "InvalidParameterValueException", "Message": "The role defined for the function cannot be assumed by Lambda."}}, "CreateFunction"),
        {"FunctionArn": "arn:aws:lambda:ap-south-1:082229155432:function:my-fn"},
    ]
    ecs_mock = MagicMock()
    ecs_mock.register_task_definition.return_value = {"taskDefinition": {"taskDefinitionArn": "arn:aws:ecs:ap-south-1:082229155432:task-definition/app:1"}}

    items = [
        ServiceResourceItem(logical_id="vpc1", service=AWSService.VPC, config={"name": "v1", "cidr_block": "10.0.0.0/16", "create_igw": True, "subnets": [{"name": "pub1", "cidr_block": "10.0.1.0/24", "is_public": True}]}),
        ServiceResourceItem(logical_id="sg1", service=AWSService.SECURITY_GROUP, config={"name": "sg1", "vpc_ref": "vpc1", "egress_rules": [{"protocol": "tcp", "from_port": 443, "to_port": 443, "cidr_blocks": ["0.0.0.0/0"]}]}),
        ServiceResourceItem(logical_id="role1", service=AWSService.IAM, config={"name": "fn-role", "assume_role_service": "lambda.amazonaws.com", "managed_policy_arns": ["arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"]}),
        ServiceResourceItem(logical_id="cw1", service=AWSService.CLOUDWATCH, config={"log_group_name": "/app/logs", "retention_in_days": 7, "alarm_name": "err-alarm", "alarm_metric_name": "Errors", "alarm_namespace": "AWS/Lambda"}),
        ServiceResourceItem(logical_id="ecr1", service=AWSService.ECR, config={"repository_name": "app"}),
        ServiceResourceItem(logical_id="s3_1", service=AWSService.S3, config={"bucket_name": "cc-test-bkt", "versioning": True}),
        ServiceResourceItem(logical_id="rds1", service=AWSService.RDS, config={"db_identifier": "cc-db", "subnet_refs": ["vpc1:pub1"], "security_group_refs": ["sg1"]}),
        ServiceResourceItem(logical_id="lam1", service=AWSService.LAMBDA, config={"function_name": "my-fn", "role_ref": "role1", "inline_code": "def handler(e, c): return 'ok'", "subnet_refs": ["vpc1:pub1"], "security_group_refs": ["sg1"]}),
        ServiceResourceItem(logical_id="ecs1", service=AWSService.ECS, config={"cluster_name": "c1", "service_name": "s1", "ecr_ref": "ecr1", "execution_role_ref": "role1", "log_group_ref": "cw1", "subnet_refs": ["vpc1:pub1"], "security_group_refs": ["sg1"]}),
    ]
    norm = InfrastructurePlanner().plan(InterpretedInfrastructure(service=AWSService.MULTI_SERVICE, region="ap-south-1", service_specs=items, user_request="full stack")).normalized_spec

    recorded_snapshots = []
    deployer = Boto3Deployer(auth_service=AWSAuthService(), iam_retry_attempts=2, iam_retry_delay_seconds=0.0, instance_wait_delay_seconds=0, instance_wait_max_attempts=1)
    res = deployer.deploy_stack(
        spec=norm,
        deployment_id="dep-stack-1",
        on_resource_created=lambda ids: recorded_snapshots.append(list(ids)),
        clients={"ec2": ec2_mock, "iam": iam_mock, "s3": s3_mock, "logs": logs_mock, "cloudwatch": cw_mock, "ecr": ecr_mock, "rds": rds_mock, "lambda": lam_mock, "ecs": ecs_mock},
    )

    assert res["status"] == "SUCCEEDED"
    assert "vpc-new1" in res["resource_ids"]
    assert "subnet-new1" in res["resource_ids"]
    assert "sg-new1" in res["resource_ids"]
    assert "cc-test-bkt" in res["resource_ids"]
    assert "cc-db" in res["resource_ids"]
    assert "my-fn" in res["resource_ids"]
    assert "c1/s1" in res["resource_ids"]
    assert len(recorded_snapshots) >= 10
    s3_mock.create_bucket.assert_called_once_with(Bucket="cc-test-bkt", CreateBucketConfiguration={"LocationConstraint": "ap-south-1"})
    assert lam_mock.create_function.call_count == 2  # IAM propagation retry worked
    assert ecs_mock.register_task_definition.call_args.kwargs["containerDefinitions"][0]["image"] == "082229155432.dkr.ecr.ap-south-1.amazonaws.com/app"


def test_partial_failure_and_reverse_cleanup_order(temp_repo, monkeypatch):
    items = [
        ServiceResourceItem(logical_id="s3_1", service=AWSService.S3, config={"bucket_name": "partial-bkt"}),
        ServiceResourceItem(logical_id="ecr1", service=AWSService.ECR, depends_on=["s3_1"], config={"repository_name": "partial-ecr"}),
    ]
    norm = InfrastructurePlanner().plan(InterpretedInfrastructure(service=AWSService.MULTI_SERVICE, region="ap-south-1", service_specs=items, user_request="s3 and ecr")).normalized_spec
    h = spec_hash(norm)

    dep_id = "dep-ms-partial"
    temp_repo.create(DeploymentRecord(
        deployment_id=dep_id,
        user_request="s3 and ecr",
        service="multi_service",
        approval_status=ApprovalStatus.APPROVED,
        plan_hash=h,
        normalized_spec=norm.model_dump(mode="json"),
        aws_account_id="082229155432",
        aws_region="ap-south-1",
    ))

    auth = AWSAuthService()
    auth.set_active_credentials(
        AWSCredentialsContainer(profile_name="cloud-chat-deploy", region="ap-south-1"),
        AWSIdentity(account_id="082229155432", arn="arn:aws:iam::082229155432:role/R", user_id="U1", region="ap-south-1", is_valid=True),
    )

    s3_mock = MagicMock()
    ecr_mock = MagicMock()
    ecr_mock.create_repository.side_effect = ClientError({"Error": {"Code": "AccessDeniedException", "Message": "Denied"}}, "CreateRepository")
    deployer = Boto3Deployer(auth_service=auth)
    orig_deploy_stack = deployer.deploy_stack
    deployer.deploy_stack = lambda spec, deployment_id, **kw: orig_deploy_stack(spec, deployment_id, clients={"s3": s3_mock, "ecr": ecr_mock}, **kw)

    perm_ok = MagicMock()
    perm_ok.check_stage1_readiness.return_value = MagicMock(ready=True)
    svc = DeploymentService(repository=temp_repo, auth_service=auth, boto3_deployer=deployer, permission_service=perm_ok)
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    out = svc.execute_deployment(dep_id, norm, h)
    assert out["status"] == "PARTIALLY_DEPLOYED"
    assert out["partial_resource_ids"] == ["partial-bkt"]
    s3_mock.delete_bucket.assert_not_called()
    assert temp_repo.get(dep_id).aws_resource_ids == ["partial-bkt"]

    # Cleanup requires explicit approval
    with pytest.raises(ApprovalError, match="explicit operator approval"):
        svc.cleanup_deployment(dep_id, approved=False)


def test_cleanup_reverse_dependency_order_and_dependency_error_handling():
    deleted_seq = []
    ec2_mock = MagicMock()
    ec2_mock.delete_security_group.side_effect = lambda GroupId: deleted_seq.append(("sg", GroupId))
    ec2_mock.delete_subnet.side_effect = lambda SubnetId: deleted_seq.append(("subnet", SubnetId))
    ec2_mock.delete_vpc.side_effect = lambda VpcId: deleted_seq.append(("vpc", VpcId))
    ec2_mock.describe_internet_gateways.return_value = {"InternetGateways": [{"Attachments": [{"VpcId": "vpc-1"}]}]}
    ec2_mock.detach_internet_gateway.side_effect = lambda **kw: deleted_seq.append(("detach_igw", kw["InternetGatewayId"]))
    ec2_mock.delete_internet_gateway.side_effect = lambda InternetGatewayId: deleted_seq.append(("igw", InternetGatewayId))

    s3_mock = MagicMock()
    s3_mock.list_objects_v2.return_value = {"Contents": [{"Key": "a.txt"}]}
    s3_mock.delete_bucket.side_effect = lambda Bucket: deleted_seq.append(("s3", Bucket))

    lam_mock = MagicMock()
    lam_mock.delete_function.side_effect = ClientError({"Error": {"Code": "ResourceConflictException", "Message": "In use"}}, "DeleteFunction")

    clients = {"ec2": ec2_mock, "s3": s3_mock, "lambda": lam_mock}
    resources = [
        {"type": "vpc", "id": "vpc-1"},
        {"type": "subnet", "id": "subnet-1"},
        {"type": "internet_gateway", "id": "igw-1"},
        {"type": "security_group", "id": "sg-1"},
        {"type": "s3_bucket", "id": "bkt-1"},
        {"type": "lambda_function", "id": "fn-1"},
    ]
    res = cleanup_resources(resources, lambda s: clients[s])
    statuses = {r["id"]: r["status"] for r in res}
    assert statuses["fn-1"] == "FAILED"
    assert statuses["bkt-1"] == "DELETED"
    assert statuses["vpc-1"] == "DELETED"

    order_keys = [k for k, _ in deleted_seq]
    assert order_keys.index("s3") < order_keys.index("sg")
    assert order_keys.index("sg") < order_keys.index("igw")
    assert order_keys.index("igw") < order_keys.index("subnet")
    assert order_keys.index("subnet") < order_keys.index("vpc")


def test_multi_service_verification_mock_and_real(temp_repo):
    items = [
        ServiceResourceItem(logical_id="b1", service=AWSService.S3, config={"bucket_name": "v-bkt"}),
        ServiceResourceItem(logical_id="cw1", service=AWSService.CLOUDWATCH, config={"log_group_name": "/app/v"}),
    ]
    norm = InfrastructurePlanner().plan(InterpretedInfrastructure(service=AWSService.MULTI_SERVICE, region="ap-south-1", service_specs=items, user_request="s3 cw")).normalized_spec

    auth = AWSAuthService()
    auth.set_active_credentials(
        AWSCredentialsContainer(profile_name="cloud-chat-deploy", region="ap-south-1"),
        AWSIdentity(account_id="082229155432", arn="arn:aws:iam::082229155432:role/R", user_id="U1", region="ap-south-1", is_valid=True),
    )
    temp_repo.create(DeploymentRecord(deployment_id="dep-v-1", user_request="s3 cw"))

    verifier = AWSVerificationService(repository=temp_repo, auth_service=auth)
    mock_rep = verifier.verify_deployment("dep-v-1", norm, ["s3-sim-b1", "cw-sim-cw1"], is_mock=True)
    assert mock_rep.is_mock is True
    assert mock_rep.verification_status == VerificationStatus.VERIFIED

    s3_mock = MagicMock()
    logs_mock = MagicMock()
    logs_mock.describe_log_groups.return_value = {"logGroups": [{"logGroupName": "/app/v"}]}
    with patch.object(auth, "get_boto3_client", side_effect=lambda svc, **kw: s3_mock if svc == "s3" else (logs_mock if svc == "logs" else MagicMock())):
        live_rep = verifier.verify_deployment("dep-v-1", norm, ["v-bkt", "/app/v"], expected_account_id="082229155432", expected_region="ap-south-1", is_mock=False)
    assert live_rep.is_mock is False
    assert live_rep.verification_status == VerificationStatus.VERIFIED
    assert any(c.category == "S3" for c in live_rep.checks)
    assert any(c.category == "CloudWatch" for c in live_rep.checks)


def test_default_safety_flags_remain_safe(monkeypatch):
    from config import AppConfig

    monkeypatch.delenv("ENABLE_MOCK_MODE", raising=False)
    monkeypatch.delenv("ENABLE_REAL_BOTO3_DEPLOY", raising=False)
    isolated_cfg = AppConfig()
    assert isolated_cfg.enable_mock_mode is True
    assert isolated_cfg.enable_real_boto3_deploy is False
    assert isolated_cfg.is_real_deployment_allowed() is False


def test_ecr_unencrypted_and_cloudwatch_empty_tags_and_ecs_td_cleanup():
    from services.boto3_service_handlers import deploy_cloudwatch_item, deploy_ecr_item

    ecr_mock = MagicMock()
    ecr_mock.create_repository.return_value = {"repository": {"repositoryUri": "uri/repo"}}
    rec_list = []
    deploy_ecr_item(
        ecr_mock,
        ServiceResourceItem(logical_id="ecr_noenc", service=AWSService.ECR, config={"repository_name": "noenc", "encrypted": False}),
        {},
        lambda t, i, a: rec_list.append((t, i)),
        lambda s, m: None,
    )
    assert "encryptionConfiguration" not in ecr_mock.create_repository.call_args.kwargs

    logs_mock = MagicMock()
    cw_mock = MagicMock()
    deploy_cloudwatch_item(
        logs_mock,
        cw_mock,
        ServiceResourceItem(logical_id="cw_notags", service=AWSService.CLOUDWATCH, config={"log_group_name": "/app/notags", "tags": {}}),
        {},
        lambda t, i, a: rec_list.append((t, i)),
        lambda s, m: None,
    )
    assert "tags" not in logs_mock.create_log_group.call_args.kwargs

    ecs_mock = MagicMock()
    seq = []
    ecs_mock.delete_service.side_effect = lambda **kw: seq.append("ecs_service")
    ecs_mock.deregister_task_definition.side_effect = lambda **kw: seq.append("ecs_task_definition")
    ecs_mock.delete_cluster.side_effect = lambda **kw: seq.append("ecs_cluster")

    res = cleanup_resources(
        [
            {"type": "ecs_cluster", "id": "c1"},
            {"type": "ecs_task_definition", "id": "arn:aws:ecs:ap-south-1:123:task-definition/t:1"},
            {"type": "ecs_service", "id": "c1/s1"},
        ],
        lambda s: ecs_mock,
    )
    assert all(r["status"] == "DELETED" for r in res)
    assert seq == ["ecs_service", "ecs_task_definition", "ecs_cluster"]


def test_s3_paginated_versioned_cleanup():
    s3_mock = MagicMock()
    s3_mock.list_object_versions.side_effect = [
        {
            "IsTruncated": True,
            "NextKeyMarker": "k2",
            "NextVersionIdMarker": "v2",
            "Versions": [{"Key": "k1", "VersionId": "v1"}],
            "DeleteMarkers": [{"Key": "k_del", "VersionId": "vd1"}],
        },
        {
            "IsTruncated": False,
            "Versions": [{"Key": "k2", "VersionId": "v2"}],
            "DeleteMarkers": [],
        },
    ]
    s3_mock.list_objects_v2.side_effect = [
        {"IsTruncated": True, "NextContinuationToken": "tok1", "Contents": [{"Key": "u1"}]},
        {"IsTruncated": False, "Contents": [{"Key": "u2"}]},
    ]
    res = cleanup_resources([{"type": "s3_bucket", "id": "ver-bkt"}], lambda s: s3_mock)
    assert res == [{"type": "s3_bucket", "id": "ver-bkt", "status": "DELETED", "error": None}]
    assert s3_mock.delete_objects.call_count == 4
    s3_mock.delete_bucket.assert_called_once_with(Bucket="ver-bkt")
