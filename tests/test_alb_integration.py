from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest
from botocore.exceptions import ClientError

import config as app_config
from core.exceptions import ApprovalError
from core.models import (
    ALBListenerRuleSpec,
    ALBListenerSpec,
    ALBSpec,
    ALBTargetGroupSpec,
    ApprovalStatus,
    AWSAuthMethod,
    AWSIdentity,
    AWSService,
    DeploymentRecord,
    DeploymentStatus,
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
from services.boto3_service_handlers import cleanup_resources, deploy_alb_item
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
# 1. Model, HTTPS Certificate & Fargate Target Type Validation
# ---------------------------------------------------------------------------

def test_alb_https_certificate_and_type_validation():
    # Rejects Network/Gateway LB
    with pytest.raises(ValueError, match="only 'application'"):
        ALBSpec(name="net-lb", load_balancer_type="network")

    # HTTPS listener without valid ACM ARN rejected
    with pytest.raises(ValueError, match="ACM certificate ARN"):
        ALBListenerSpec(protocol="HTTPS", port=443, certificate_arn="not-an-arn")

    # Valid HTTPS listener with ACM ARN passes
    valid_https = ALBListenerSpec(
        protocol="HTTPS",
        port=443,
        certificate_arn="arn:aws:acm:ap-south-1:082229155432:certificate/12345678-1234-1234-1234-123456789012",
    )
    assert valid_https.protocol == "HTTPS"


# ---------------------------------------------------------------------------
# 2. Two-AZ, Internet-Facing, Internal & Fargate Target Type Validation
# ---------------------------------------------------------------------------

def test_alb_planner_subnet_az_internet_facing_internal_and_fargate_target_type():
    dep_resolver = MagicMock()
    dep_resolver.discover_subnets.return_value = [
        {"subnet_id": "subnet-pub-a", "availability_zone": "ap-south-1a", "classification": SubnetClassification.PUBLIC},
        {"subnet_id": "subnet-pub-b", "availability_zone": "ap-south-1b", "classification": SubnetClassification.PUBLIC},
        {"subnet_id": "subnet-priv-a", "availability_zone": "ap-south-1a", "classification": SubnetClassification.PRIVATE_WITH_NAT},
        {"subnet_id": "subnet-priv-b", "availability_zone": "ap-south-1b", "classification": SubnetClassification.PRIVATE_WITH_NAT},
    ]
    planner = InfrastructurePlanner(dependency_resolver=dep_resolver)

    # 1. Single subnet fails 2-AZ check
    one_sub = InterpretedInfrastructure(
        service=AWSService.ALB,
        region="ap-south-1",
        user_request="Create ALB",
        service_specs=[
            ServiceResourceItem(
                logical_id="alb1",
                service=AWSService.ALB,
                config={"name": "my-alb", "vpc_id": "vpc-1", "subnet_ids": ["subnet-pub-a"], "security_group_ids": ["sg-1"]},
            )
        ],
    )
    assert planner.plan(one_sub).readiness == PlannerReadinessStatus.VALIDATION_FAILED

    # 2. Internet-facing ALB with a private subnet fails (never silently treats private as public)
    mixed = InterpretedInfrastructure(
        service=AWSService.ALB,
        region="ap-south-1",
        user_request="Create internet-facing ALB",
        service_specs=[
            ServiceResourceItem(
                logical_id="alb1",
                service=AWSService.ALB,
                config={"name": "my-alb", "scheme": "internet-facing", "vpc_id": "vpc-1", "subnet_ids": ["subnet-priv-a", "subnet-pub-b"], "security_group_ids": ["sg-1"]},
            )
        ],
    )
    res_mixed = planner.plan(mixed)
    assert res_mixed.readiness == PlannerReadinessStatus.VALIDATION_FAILED
    assert any("PUBLIC" in e for e in res_mixed.validation_errors)

    # 3. Internal ALB with 2 private subnets across 2 AZs succeeds
    internal = InterpretedInfrastructure(
        service=AWSService.ALB,
        region="ap-south-1",
        user_request="Create internal ALB",
        service_specs=[
            ServiceResourceItem(
                logical_id="alb1",
                service=AWSService.ALB,
                config={"name": "int-alb", "scheme": "internal", "vpc_id": "vpc-1", "subnet_ids": ["subnet-priv-a", "subnet-priv-b"], "security_group_ids": ["sg-1"]},
            )
        ],
    )
    assert planner.plan(internal).readiness == PlannerReadinessStatus.READY

    # 4. ECS Fargate attached to target_type='instance' fails validation
    bad_fargate = InterpretedInfrastructure(
        service=AWSService.MULTI_SERVICE,
        region="ap-south-1",
        user_request="ALB + ECS",
        service_specs=[
            ServiceResourceItem(
                logical_id="alb1",
                service=AWSService.ALB,
                config={
                    "name": "pub-alb",
                    "scheme": "internet-facing",
                    "vpc_id": "vpc-1",
                    "subnet_ids": ["subnet-pub-a", "subnet-pub-b"],
                    "security_group_ids": ["sg-1"],
                    "target_groups": [{"name": "tg1", "port": 8080, "target_type": "instance"}],
                },
            ),
            ServiceResourceItem(
                logical_id="ecs1",
                service=AWSService.ECS,
                config={
                    "service_name": "api",
                    "image": "nginx:latest",
                    "execution_role_arn": "arn:aws:iam::082229155432:role/exec",
                    "subnet_ids": ["subnet-pub-a", "subnet-pub-b"],
                    "security_group_ids": ["sg-1"],
                    "target_group_ref": "alb1",
                    "container_port": 8080,
                },
            ),
        ],
    )
    res_fg = planner.plan(bad_fargate)
    assert res_fg.readiness == PlannerReadinessStatus.VALIDATION_FAILED
    assert any("target_type='ip'" in e for e in res_fg.validation_errors)


# ---------------------------------------------------------------------------
# 3. ALB + Target Group + Listener + Rule + ECS Target Group Integration
# ---------------------------------------------------------------------------

def test_deploy_alb_and_ecs_target_group_integration():
    elbv2_mock = MagicMock()
    elbv2_mock.create_target_group.return_value = {
        "TargetGroups": [{"TargetGroupArn": "arn:aws:elasticloadbalancing:ap-south-1:082229155432:targetgroup/app-tg/111"}]
    }
    elbv2_mock.create_load_balancer.return_value = {
        "LoadBalancers": [
            {
                "LoadBalancerArn": "arn:aws:elasticloadbalancing:ap-south-1:082229155432:loadbalancer/app/app-alb/222",
                "DNSName": "app-alb-222.ap-south-1.elb.amazonaws.com",
            }
        ]
    }
    elbv2_mock.create_listener.return_value = {
        "Listeners": [{"ListenerArn": "arn:aws:elasticloadbalancing:ap-south-1:082229155432:listener/app/app-alb/222/333"}]
    }
    elbv2_mock.create_rule.return_value = {
        "Rules": [{"RuleArn": "arn:aws:elasticloadbalancing:ap-south-1:082229155432:listener-rule/app/app-alb/222/333/444"}]
    }
    elbv2_mock.describe_load_balancers.return_value = {
        "LoadBalancers": [{"State": {"Code": "active"}, "DNSName": "app-alb-222.ap-south-1.elb.amazonaws.com"}]
    }

    ecs_mock = MagicMock()
    ecs_mock.register_task_definition.return_value = {
        "taskDefinition": {"taskDefinitionArn": "arn:aws:ecs:ap-south-1:082229155432:task-definition/api:1"}
    }
    ecs_mock.describe_services.return_value = {"services": [{"status": "ACTIVE"}]}

    spec = NormalizedInfrastructureSpec(
        service=AWSService.MULTI_SERVICE,
        region="ap-south-1",
        user_request="Create ALB + ECS",
        service_specs=[
            ServiceResourceItem(
                logical_id="alb1",
                service=AWSService.ALB,
                config={
                    "name": "app-alb",
                    "scheme": "internet-facing",
                    "vpc_id": "vpc-1",
                    "subnet_ids": ["subnet-pub-a", "subnet-pub-b"],
                    "security_group_ids": ["sg-alb"],
                    "target_groups": [
                        {
                            "name": "app-tg",
                            "port": 8080,
                            "protocol": "HTTP",
                            "target_type": "ip",
                            "health_check_path": "/health",
                            "health_check_interval_seconds": 15,
                        }
                    ],
                    "listeners": [
                        {
                            "protocol": "HTTP",
                            "port": 80,
                            "target_group_name": "app-tg",
                            "rules": [{"priority": 10, "path_patterns": ["/api/*"]}],
                        }
                    ],
                },
            ),
            ServiceResourceItem(
                logical_id="ecs1",
                service=AWSService.ECS,
                depends_on=["alb1"],
                config={
                    "cluster_name": "app-cluster",
                    "service_name": "api-svc",
                    "container_name": "api",
                    "container_port": 8080,
                    "image": "nginx:latest",
                    "execution_role_arn": "arn:aws:iam::082229155432:role/exec",
                    "subnet_ids": ["subnet-pub-a", "subnet-pub-b"],
                    "security_group_ids": ["sg-ecs"],
                    "assign_public_ip": True,
                    "target_group_ref": "alb1",
                },
            ),
        ],
    )

    deployer = Boto3Deployer(auth_service=_make_auth())
    res = deployer.deploy_stack(
        spec,
        "dep-alb-ecs",
        clients={"elbv2": elbv2_mock, "ecs": ecs_mock},
    )
    assert res["status"] == "SUCCEEDED"
    elbv2_mock.create_target_group.assert_called_once()
    assert elbv2_mock.create_target_group.call_args.kwargs["HealthCheckPath"] == "/health"
    assert elbv2_mock.create_target_group.call_args.kwargs["TargetType"] == "ip"
    elbv2_mock.create_load_balancer.assert_called_once()
    elbv2_mock.create_listener.assert_called_once()
    elbv2_mock.create_rule.assert_called_once()

    svc_kw = ecs_mock.create_service.call_args.kwargs
    assert svc_kw["loadBalancers"] == [
        {
            "targetGroupArn": "arn:aws:elasticloadbalancing:ap-south-1:082229155432:targetgroup/app-tg/111",
            "containerName": "api",
            "containerPort": 8080,
        }
    ]


# ---------------------------------------------------------------------------
# 4. Verification, Cleanup Ordering & Partial Failure Handling
# ---------------------------------------------------------------------------

def test_alb_verification_and_cleanup_and_partial_failure(tmp_path: Path, monkeypatch):
    # Partial failure: listener fails after TG and ALB are created
    elbv2_fail = MagicMock()
    elbv2_fail.create_target_group.return_value = {"TargetGroups": [{"TargetGroupArn": "arn:tg"}]}
    elbv2_fail.create_load_balancer.return_value = {"LoadBalancers": [{"LoadBalancerArn": "arn:lb", "DNSName": "dns"}]}
    elbv2_fail.create_listener.side_effect = ClientError({"Error": {"Code": "ValidationError", "Message": "Bad cert"}}, "CreateListener")
    fail_spec = NormalizedInfrastructureSpec(
        service=AWSService.ALB,
        region="ap-south-1",
        user_request="Create ALB",
        service_specs=[
            ServiceResourceItem(
                logical_id="alb1",
                service=AWSService.ALB,
                config={"name": "fail-alb", "vpc_id": "vpc-1", "subnet_ids": ["s1", "s2"], "security_group_ids": ["sg-1"]},
            )
        ],
    )
    fail_res = Boto3Deployer(auth_service=_make_auth()).deploy_stack(fail_spec, "dep-alb-fail", clients={"elbv2": elbv2_fail})
    assert fail_res["status"] == "PARTIALLY_DEPLOYED"
    assert "arn:tg" in fail_res["partial_resource_ids"]
    assert "arn:lb" in fail_res["partial_resource_ids"]

    # Verification
    auth = _make_auth()
    elbv2_ok = MagicMock()
    elbv2_ok.describe_load_balancers.return_value = {
        "LoadBalancers": [
            {
                "LoadBalancerArn": "arn:aws:elasticloadbalancing:ap-south-1:082229155432:loadbalancer/app/app-alb/222",
                "DNSName": "app-alb-222.ap-south-1.elb.amazonaws.com",
                "State": {"Code": "active"},
                "Scheme": "internet-facing",
                "VpcId": "vpc-1",
                "AvailabilityZones": [{"ZoneName": "ap-south-1a"}, {"ZoneName": "ap-south-1b"}],
                "SecurityGroups": ["sg-alb"],
            }
        ]
    }
    elbv2_ok.describe_listeners.return_value = {
        "Listeners": [{"Protocol": "HTTP", "Port": 80, "Certificates": []}]
    }
    elbv2_ok.describe_target_groups.return_value = {
        "TargetGroups": [{"TargetGroupArn": "arn:tg", "TargetGroupName": "app-tg", "TargetType": "ip", "HealthCheckPath": "/health", "HealthCheckIntervalSeconds": 30}]
    }
    elbv2_ok.describe_target_health.return_value = {
        "TargetHealthDescriptions": [{"Target": {"Id": "10.0.1.5"}, "TargetHealth": {"State": "healthy"}}]
    }
    ver_spec = NormalizedInfrastructureSpec(
        service=AWSService.ALB,
        region="ap-south-1",
        user_request="Create ALB",
        service_specs=[
            ServiceResourceItem(
                logical_id="alb1",
                service=AWSService.ALB,
                config={
                    "name": "app-alb",
                    "scheme": "internet-facing",
                    "vpc_id": "vpc-1",
                    "subnet_ids": ["s1", "s2"],
                    "target_groups": [{"name": "app-tg", "health_check_path": "/health"}],
                },
            )
        ],
    )
    with patch.object(auth, "get_boto3_client", return_value=elbv2_ok):
        rep = AWSVerificationService(auth_service=auth).verify_deployment(
            "dep-alb-ver", ver_spec, ["arn:lb"], expected_account_id="082229155432", expected_region="ap-south-1"
        )
    assert rep.verification_status == VerificationStatus.VERIFIED
    assert rep.resources[0].raw_details["DNSName"] == "app-alb-222.ap-south-1.elb.amazonaws.com"

    # Cleanup ordering
    order = []
    elbv2_clean = MagicMock()
    elbv2_clean.delete_rule.side_effect = lambda **kw: order.append("rule")
    elbv2_clean.delete_listener.side_effect = lambda **kw: order.append("listener")
    elbv2_clean.delete_load_balancer.side_effect = lambda **kw: order.append("alb")
    elbv2_clean.delete_target_group.side_effect = lambda **kw: order.append("tg")
    ecs_clean = MagicMock()
    ecs_clean.delete_service.side_effect = lambda **kw: order.append("ecs_svc")

    res_clean = cleanup_resources(
        [
            {"type": "alb_target_group", "id": "arn:aws:elasticloadbalancing:ap-south-1:082229155432:targetgroup/app-tg/111"},
            {"type": "alb", "id": "arn:aws:elasticloadbalancing:ap-south-1:082229155432:loadbalancer/app/app-alb/222"},
            {"type": "alb_listener", "id": "arn:aws:elasticloadbalancing:ap-south-1:082229155432:listener/app/app-alb/222/333"},
            {"type": "alb_listener_rule", "id": "arn:aws:elasticloadbalancing:ap-south-1:082229155432:listener-rule/app/app-alb/222/333/444"},
            {"type": "ecs_service", "id": "c1/s1"},
        ],
        lambda s: ecs_clean if s == "ecs" else elbv2_clean,
    )
    assert all(r["status"] == "DELETED" for r in res_clean)
    assert order == ["ecs_svc", "rule", "listener", "alb", "tg"]
