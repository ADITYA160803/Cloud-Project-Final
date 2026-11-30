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
    DeploymentMode,
    DeploymentRecord,
    DeploymentStatus,
    EC2ResourceSpec,
    InterpretedInfrastructure,
    NetworkSpec,
    NormalizedInfrastructureSpec,
    PlannerReadinessStatus,
    ServiceResourceItem,
    StorageSpec,
    SubnetClassification,
    VerificationStatus,
)
from database.db import init_db
from database.repository import DeploymentRepository
from services.ai_parser import AIInfrastructureParser
from services.ami_resolver import AMIResolver
from services.aws_auth_service import AWSAuthService, AWSCredentialsContainer
from services.aws_verification_service import AWSVerificationService
from services.boto3_deployer import Boto3Deployer, spec_hash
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


def _enable_real_mode(monkeypatch) -> None:
    import services.deployment_service as dep_svc_mod
    monkeypatch.setattr(
        dep_svc_mod,
        "config",
        replace(app_config.config, enable_mock_mode=False, enable_real_boto3_deploy=True),
    )


def _make_perm_svc() -> MagicMock:
    ps = MagicMock()
    report = MagicMock()
    report.is_authorized = True
    report.can_deploy = True
    report.missing_permissions = []
    report.unverified_permissions = []
    ps.verify_permissions.return_value = report
    return ps


def _setup_repo(tmp_path: Path, name: str = "e2e.db") -> DeploymentRepository:
    db_path = tmp_path / name
    init_db(db_path)
    return DeploymentRepository(db_path=db_path)


# ---------------------------------------------------------------------------
# 1. EC2 + Security Group + IAM (Full E2E Pipeline, Single Approval)
# ---------------------------------------------------------------------------

def test_e2e_ec2_sg_iam_single_approval_and_scoped_cleanup(tmp_path: Path, monkeypatch):
    _enable_real_mode(monkeypatch)
    repo = _setup_repo(tmp_path, "ec2_sg_iam.db")
    auth = _make_auth()
    AMIResolver.clear_cache()

    ami_cli = MagicMock()
    ami_cli.describe_images.return_value = {
        "Images": [
            {
                "ImageId": "ami-0ubuntu22e2e",
                "Name": "ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-20261128",
                "Architecture": "x86_64",
                "OwnerId": "099720109477",
                "CreationDate": "2026-11-28T00:00:00.000Z",
            }
        ]
    }
    dep_resolver = MagicMock()
    dep_resolver.resolve_dependencies.return_value = []

    interpreted = InterpretedInfrastructure(
        service=AWSService.EC2,
        region="ap-south-1",
        user_request="Deploy Ubuntu Linux EC2 in existing VPC with dedicated SG, IMDSv2, detailed monitoring, no public IP.",
        resources=[
            EC2ResourceSpec(
                name="app-server",
                instance_type="t3.micro",
                os_preference="Ubuntu 22.04",
                require_imdsv2=True,
                detailed_monitoring=True,
                storage=StorageSpec(size_gb=8, encrypted=True),
                network=NetworkSpec(
                    deployment_mode=DeploymentMode.PUBLIC,
                    public_ip=False,
                    vpc_id="vpc-0d7185276e8dfb35c",
                    subnet_id="subnet-029d51cfb5f292245",
                    use_existing_vpc=True,
                    use_existing_subnet=True,
                ),
                tags={"Environment": "Testing"},
            )
        ],
        service_specs=[
            ServiceResourceItem(
                logical_id="sg1",
                service=AWSService.SECURITY_GROUP,
                config={"name": "ubuntu-sg", "vpc_id": "vpc-0d7185276e8dfb35c"},
            ),
            ServiceResourceItem(
                logical_id="iam1",
                service=AWSService.IAM,
                config={
                    "name": "ubuntu-ssm-role",
                    "managed_policy_arns": ["arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"],
                    "create_instance_profile": True,
                },
            ),
        ],
    )
    plan_res = InfrastructurePlanner(
        ami_resolver=AMIResolver(ec2_client=ami_cli),
        dependency_resolver=dep_resolver,
    ).plan(interpreted)
    assert plan_res.readiness == PlannerReadinessStatus.READY

    ec2_mock = MagicMock()
    ec2_mock.create_security_group.return_value = {"GroupId": "sg-e2e001"}
    ec2_mock.describe_images.return_value = {"Images": [{"RootDeviceName": "/dev/sda1"}]}
    ec2_mock.run_instances.return_value = {"Instances": [{"InstanceId": "i-e2e001", "State": {"Name": "running"}}]}
    ec2_mock.describe_instances.return_value = {
        "Reservations": [
            {
                "Instances": [
                    {
                        "InstanceId": "i-e2e001",
                        "InstanceType": "t3.micro",
                        "ImageId": "ami-0ubuntu22e2e",
                        "State": {"Name": "running"},
                        "VpcId": "vpc-0d7185276e8dfb35c",
                        "SubnetId": "subnet-029d51cfb5f292245",
                        "PrivateIpAddress": "10.90.2.99",
                        "PublicIpAddress": None,
                        "MetadataOptions": {"HttpTokens": "required"},
                        "Monitoring": {"State": "enabled"},
                        "RootDeviceName": "/dev/sda1",
                        "BlockDeviceMappings": [{"DeviceName": "/dev/sda1", "Ebs": {"VolumeId": "vol-e2e1"}}],
                    }
                ]
            }
        ]
    }
    ec2_mock.describe_volumes.return_value = {
        "Volumes": [{"VolumeId": "vol-e2e1", "Size": 8, "VolumeType": "gp3", "Encrypted": True, "Attachments": [{"InstanceId": "i-e2e001", "Device": "/dev/sda1"}]}]
    }
    ec2_mock.describe_security_groups.return_value = {
        "SecurityGroups": [{"GroupId": "sg-e2e001", "GroupName": "ubuntu-sg", "IpPermissions": []}]
    }
    iam_mock = MagicMock()
    iam_mock.create_role.return_value = {"Role": {"Arn": "arn:aws:iam::082229155432:role/ubuntu-ssm-role"}}
    iam_mock.get_instance_profile.return_value = {"InstanceProfile": {"Roles": [{"RoleName": "ubuntu-ssm-role"}]}}
    iam_mock.list_attached_role_policies.return_value = {"AttachedPolicies": [{"PolicyArn": "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"}]}
    iam_mock.list_role_policies.return_value = {"PolicyNames": []}

    deployer = Boto3Deployer(
        auth_service=auth,
        ec2_client=ec2_mock,
        iam_client=iam_mock,
        iam_retry_attempts=1,
        iam_retry_delay_seconds=0,
        instance_wait_max_attempts=1,
        instance_wait_delay_seconds=0,
    )
    svc = DeploymentService(repository=repo, auth_service=auth, boto3_deployer=deployer, permission_service=_make_perm_svc())

    h = spec_hash(plan_res.normalized_spec)
    rec = DeploymentRecord(
        deployment_id="dep-e2e-1",
        user_request=interpreted.user_request,
        service="ec2",
        status=DeploymentStatus.APPROVED,
        approval_status=ApprovalStatus.APPROVED,
        plan_hash=h,
        normalized_spec=plan_res.normalized_spec.model_dump(mode="json"),
        aws_account_id="082229155432",
        aws_region="ap-south-1",
    )
    repo.create(rec)

    with patch.object(auth, "get_boto3_client", side_effect=lambda s, **kw: ec2_mock if s == "ec2" else iam_mock):
        out = svc.execute_deployment("dep-e2e-1", plan_res.normalized_spec, h)

    assert out["status"] == "SUCCEEDED"
    assert out["instance_id"] == "i-e2e001"
    assert out["private_ip"] == "10.90.2.99"
    assert ec2_mock.create_security_group.call_count == 1
    assert out["verification"]["overall_status"] == "VERIFIED"

    saved = repo.get("dep-e2e-1")
    assert saved.status == DeploymentStatus.COMPLETED
    assert "i-e2e001" in saved.aws_resource_ids
    assert "vpc-0d7185276e8dfb35c" not in saved.aws_resource_ids

    # Cleanup deletes only deployment-owned resources, never VPC
    with patch.object(auth, "get_boto3_client", side_effect=lambda s, **kw: ec2_mock if s == "ec2" else iam_mock):
        cl_res = svc.cleanup_deployment("dep-e2e-1", approved=True)
    assert cl_res["overall_status"] == "CLEANED_UP"
    ec2_mock.delete_vpc.assert_not_called()


# ---------------------------------------------------------------------------
# 2. Complete ECS Application Stack with ALB (E2E)
# ---------------------------------------------------------------------------

def test_e2e_complete_ecs_fargate_stack_with_alb(tmp_path: Path, monkeypatch):
    _enable_real_mode(monkeypatch)
    repo = _setup_repo(tmp_path, "ecs_alb.db")
    auth = _make_auth()

    dep_resolver = MagicMock()
    dep_resolver.discover_subnets.return_value = [
        {"subnet_id": "subnet-pub-a", "availability_zone": "ap-south-1a", "classification": SubnetClassification.PUBLIC},
        {"subnet_id": "subnet-pub-b", "availability_zone": "ap-south-1b", "classification": SubnetClassification.PUBLIC},
    ]

    interpreted = InterpretedInfrastructure(
        service=AWSService.MULTI_SERVICE,
        region="ap-south-1",
        user_request="Deploy complete ECS Fargate app with ECR, CloudWatch logs, IAM, and internet-facing ALB.",
        service_specs=[
            ServiceResourceItem(
                logical_id="sg_alb",
                service=AWSService.SECURITY_GROUP,
                config={"name": "alb-sg", "vpc_id": "vpc-1", "ingress_rules": [{"protocol": "tcp", "from_port": 80, "to_port": 80, "cidr_blocks": ["0.0.0.0/0"]}]},
            ),
            ServiceResourceItem(
                logical_id="exec_role",
                service=AWSService.IAM,
                config={
                    "name": "ecs-exec-role",
                    "assume_role_service": "ecs-tasks.amazonaws.com",
                    "managed_policy_arns": ["arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"],
                    "create_instance_profile": False,
                },
            ),
            ServiceResourceItem(
                logical_id="cw1",
                service=AWSService.CLOUDWATCH,
                config={"log_group_name": "/ecs/api-app", "retention_in_days": 7},
            ),
            ServiceResourceItem(
                logical_id="ecr1",
                service=AWSService.ECR,
                config={"repository_name": "api-app-repo", "image_tag_mutability": "IMMUTABLE"},
            ),
            ServiceResourceItem(
                logical_id="alb1",
                service=AWSService.ALB,
                depends_on=["sg_alb"],
                config={
                    "name": "api-alb",
                    "scheme": "internet-facing",
                    "vpc_id": "vpc-1",
                    "subnet_ids": ["subnet-pub-a", "subnet-pub-b"],
                    "security_group_refs": ["sg_alb"],
                    "target_groups": [{"name": "api-tg", "port": 8080, "target_type": "ip", "health_check_path": "/health"}],
                    "listeners": [{"protocol": "HTTP", "port": 80, "target_group_name": "api-tg"}],
                },
            ),
            ServiceResourceItem(
                logical_id="ecs1",
                service=AWSService.ECS,
                depends_on=["alb1", "ecr1", "exec_role", "cw1"],
                config={
                    "cluster_name": "api-cluster",
                    "service_name": "api-svc",
                    "task_family": "api-task",
                    "container_name": "api",
                    "container_port": 8080,
                    "cpu": "1024",
                    "memory": "2048",
                    "desired_count": 2,
                    "ecr_ref": "ecr1",
                    "execution_role_ref": "exec_role",
                    "log_group_ref": "cw1",
                    "target_group_ref": "alb1",
                    "subnet_ids": ["subnet-pub-a", "subnet-pub-b"],
                    "security_group_refs": ["sg_alb"],
                    "assign_public_ip": True,
                },
            ),
        ],
    )

    plan_res = InfrastructurePlanner(dependency_resolver=dep_resolver).plan(interpreted)
    assert plan_res.readiness == PlannerReadinessStatus.READY
    order = plan_res.normalized_spec.dependency_order
    assert order.index("sg_alb") < order.index("alb1") < order.index("ecs1")
    assert order.index("ecr1") < order.index("ecs1")
    assert order.index("exec_role") < order.index("ecs1")

    ec2_mock = MagicMock()
    ec2_mock.create_security_group.return_value = {"GroupId": "sg-alb-1"}
    iam_mock = MagicMock()
    iam_mock.create_role.return_value = {"Role": {"Arn": "arn:aws:iam::082229155432:role/ecs-exec-role"}}
    logs_mock = MagicMock()
    logs_mock.describe_log_groups.return_value = {"logGroups": [{"logGroupName": "/ecs/api-app"}]}
    ecr_mock = MagicMock()
    ecr_mock.create_repository.return_value = {"repository": {"repositoryUri": "082229155432.dkr.ecr.ap-south-1.amazonaws.com/api-app-repo"}}
    ecr_mock.describe_repositories.return_value = {"repositories": [{"repositoryName": "api-app-repo", "repositoryUri": "082229155432.dkr.ecr.ap-south-1.amazonaws.com/api-app-repo", "imageTagMutability": "IMMUTABLE", "imageScanningConfiguration": {"scanOnPush": True}}]}
    elbv2_mock = MagicMock()
    elbv2_mock.create_target_group.return_value = {"TargetGroups": [{"TargetGroupArn": "arn:aws:elasticloadbalancing:ap-south-1:082229155432:targetgroup/api-tg/111"}]}
    elbv2_mock.create_load_balancer.return_value = {"LoadBalancers": [{"LoadBalancerArn": "arn:aws:elasticloadbalancing:ap-south-1:082229155432:loadbalancer/app/api-alb/222", "DNSName": "api-alb-222.ap-south-1.elb.amazonaws.com"}]}
    elbv2_mock.create_listener.return_value = {"Listeners": [{"ListenerArn": "arn:aws:elasticloadbalancing:ap-south-1:082229155432:listener/app/api-alb/222/333"}]}
    elbv2_mock.describe_load_balancers.return_value = {"LoadBalancers": [{"LoadBalancerArn": "arn:aws:elasticloadbalancing:ap-south-1:082229155432:loadbalancer/app/api-alb/222", "DNSName": "api-alb-222.ap-south-1.elb.amazonaws.com", "State": {"Code": "active"}, "Scheme": "internet-facing", "AvailabilityZones": [{"ZoneName": "ap-south-1a"}, {"ZoneName": "ap-south-1b"}]}]}
    elbv2_mock.describe_listeners.return_value = {"Listeners": [{"Protocol": "HTTP", "Port": 80, "Certificates": []}]}
    elbv2_mock.describe_target_groups.return_value = {"TargetGroups": [{"TargetGroupArn": "arn:aws:elasticloadbalancing:ap-south-1:082229155432:targetgroup/api-tg/111", "TargetGroupName": "api-tg", "TargetType": "ip", "HealthCheckPath": "/health"}]}
    elbv2_mock.describe_target_health.return_value = {"TargetHealthDescriptions": []}
    ecs_mock = MagicMock()
    ecs_mock.register_task_definition.return_value = {"taskDefinition": {"taskDefinitionArn": "arn:aws:ecs:ap-south-1:082229155432:task-definition/api-task:1"}}
    ecs_mock.describe_clusters.return_value = {"clusters": [{"clusterName": "api-cluster", "status": "ACTIVE"}]}
    ecs_mock.describe_services.return_value = {
        "services": [
            {
                "status": "ACTIVE",
                "desiredCount": 2,
                "runningCount": 2,
                "taskDefinition": "arn:aws:ecs:ap-south-1:082229155432:task-definition/api-task:1",
                "loadBalancers": [{"targetGroupArn": "arn:aws:elasticloadbalancing:ap-south-1:082229155432:targetgroup/api-tg/111"}],
                "networkConfiguration": {"awsvpcConfiguration": {"subnets": ["subnet-pub-a", "subnet-pub-b"], "securityGroups": ["sg-alb-1"], "assignPublicIp": "ENABLED"}},
            }
        ]
    }
    ecs_mock.describe_task_definition.return_value = {"taskDefinition": {"family": "api-task", "revision": 1, "cpu": "1024", "memory": "2048", "executionRoleArn": "arn:aws:iam::082229155432:role/ecs-exec-role"}}

    clients_map = {"ec2": ec2_mock, "iam": iam_mock, "logs": logs_mock, "cloudwatch": MagicMock(), "ecr": ecr_mock, "elbv2": elbv2_mock, "ecs": ecs_mock}

    deployer = Boto3Deployer(auth_service=auth, ec2_client=ec2_mock, iam_client=iam_mock)
    orig_stack = deployer.deploy_stack
    deployer.deploy_stack = lambda **kw: orig_stack(clients=clients_map, **kw)

    svc = DeploymentService(repository=repo, auth_service=auth, boto3_deployer=deployer, permission_service=_make_perm_svc())
    h = spec_hash(plan_res.normalized_spec)
    repo.create(DeploymentRecord(
        deployment_id="dep-ecs-alb-e2e",
        user_request=interpreted.user_request,
        service="multi_service",
        status=DeploymentStatus.APPROVED,
        approval_status=ApprovalStatus.APPROVED,
        plan_hash=h,
        normalized_spec=plan_res.normalized_spec.model_dump(mode="json"),
        aws_account_id="082229155432",
        aws_region="ap-south-1",
    ))

    with patch.object(auth, "get_boto3_client", side_effect=lambda s, **kw: clients_map[s]):
        res = svc.execute_deployment("dep-ecs-alb-e2e", plan_res.normalized_spec, h)

    assert res["status"] == "SUCCEEDED", (res.get("error"), res.get("logs"), res.get("verification"))
    assert res["verification"]["overall_status"] == "VERIFIED"


# ---------------------------------------------------------------------------
# 3. Lambda + IAM + S3 Combination
# ---------------------------------------------------------------------------

def test_e2e_lambda_iam_s3_combination(tmp_path: Path, monkeypatch):
    _enable_real_mode(monkeypatch)
    repo = _setup_repo(tmp_path, "lam_s3.db")
    auth = _make_auth()

    interpreted = InterpretedInfrastructure(
        service=AWSService.MULTI_SERVICE,
        region="ap-south-1",
        user_request="Create S3 bucket and Python Lambda function.",
        service_specs=[
            ServiceResourceItem(
                logical_id="role1",
                service=AWSService.IAM,
                config={"name": "lam-s3-role", "assume_role_service": "lambda.amazonaws.com", "managed_policy_arns": ["arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"], "create_instance_profile": False},
            ),
            ServiceResourceItem(
                logical_id="s3_1",
                service=AWSService.S3,
                config={"bucket_name": "cc-lam-events-2026"},
            ),
            ServiceResourceItem(
                logical_id="fn1",
                service=AWSService.LAMBDA,
                depends_on=["role1", "s3_1"],
                config={"function_name": "event-handler", "role_ref": "role1", "inline_code": "def handler(e, c): return 'ok'", "environment": {"SECRET_KEY": "do-not-leak"}},
            ),
        ],
    )
    plan_res = InfrastructurePlanner().plan(interpreted)
    assert plan_res.readiness == PlannerReadinessStatus.READY
    order = plan_res.normalized_spec.dependency_order
    assert order.index("role1") < order.index("fn1")
    assert order.index("s3_1") < order.index("fn1")


# ---------------------------------------------------------------------------
# 4. Pending / Failed Verification Handling
# ---------------------------------------------------------------------------

def test_verification_surfaces_pending_ecs_tasks_as_warnings():
    auth = _make_auth()
    ecs_mock = MagicMock()
    ecs_mock.describe_clusters.return_value = {"clusters": [{"status": "ACTIVE"}]}
    ecs_mock.describe_services.return_value = {
        "services": [{"status": "ACTIVE", "desiredCount": 2, "runningCount": 0}]
    }
    spec = NormalizedInfrastructureSpec(
        service=AWSService.ECS,
        region="ap-south-1",
        user_request="ECS pending check",
        service_specs=[
            ServiceResourceItem(
                logical_id="ecs1",
                service=AWSService.ECS,
                config={"cluster_name": "c1", "service_name": "s1", "desired_count": 2, "subnet_ids": ["sub-1"]},
            )
        ],
    )
    with patch.object(auth, "get_boto3_client", return_value=ecs_mock):
        rep = AWSVerificationService(auth_service=auth).verify_deployment(
            "dep-pend", spec, ["c1", "c1/s1"], expected_account_id="082229155432", expected_region="ap-south-1"
        )
    assert rep.verification_status == VerificationStatus.VERIFIED_WITH_WARNINGS
