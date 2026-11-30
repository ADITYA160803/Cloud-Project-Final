from core.models import AWSService, InterpretedInfrastructure, ServiceResourceItem
from services.boto3_deployer import Boto3Deployer
from services.infrastructure_planner import InfrastructurePlanner
from ui.plan_review_view import (
    resolve_permission_gate_untested_notice,
    resolve_plan_network_notice,
)


def _stage1_vpc_interpreted() -> InterpretedInfrastructure:
    return InterpretedInfrastructure(
        service=AWSService.VPC,
        region="ap-south-1",
        resources=[],
        service_specs=[
            ServiceResourceItem(
                logical_id="cc_stage1_vpc",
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
        user_request="Create Stage 1 VPC cc-stage1-vpc in ap-south-1 without EC2 or NAT Gateway",
    )


def test_vpc_only_plan_contains_all_7_actions_in_dependency_order():
    interp = _stage1_vpc_interpreted()
    plan_res = InfrastructurePlanner().plan(interp)
    b_plan = Boto3Deployer().build_plan("dep-vpc-only-1", plan_res.normalized_spec)

    assert b_plan.plan_passed is True
    assert b_plan.to_add == 7
    assert [a["type"] for a in b_plan.actions] == [
        "aws_vpc",
        "aws_internet_gateway",
        "aws_subnet",
        "aws_subnet",
        "aws_route_table",
        "aws_route",
        "aws_route_table_association",
    ]
    assert [a["resource"] for a in b_plan.actions] == [
        "aws_vpc.cc-stage1-vpc",
        "aws_internet_gateway.cc-stage1-vpc-igw",
        "aws_subnet.cc-stage1-private-a",
        "aws_subnet.cc-stage1-public-b",
        "aws_route_table.cc-stage1-vpc-public-rt",
        "aws_route.cc-stage1-vpc-public-rt-default",
        "aws_route_table_association.cc-stage1-public-b",
    ]
    assert "DnsSupport" in b_plan.actions[0]["details"]
    assert "DnsHostnames" in b_plan.actions[0]["details"]
    assert "MapPublicIpOnLaunch=True" in b_plan.actions[3]["details"]
    assert "0.0.0.0/0 -> cc-stage1-vpc-igw" in b_plan.actions[5]["details"]


def test_vpc_only_plan_has_no_ec2_no_nat_and_no_primary_vpc():
    interp = _stage1_vpc_interpreted()
    plan_res = InfrastructurePlanner().plan(interp)
    b_plan = Boto3Deployer().build_plan("dep-vpc-only-2", plan_res.normalized_spec)

    joined = " ".join(str(a) for a in b_plan.actions)
    assert "aws_instance" not in joined
    assert "nat_gateway" not in joined.lower()
    assert "PrimaryVPC" not in joined
    assert "vpc-067c82112084129a7" not in joined
    assert plan_res.normalized_spec.resources == []


def test_vpc_only_network_notice_does_not_show_ec2_security_guarantee():
    lvl, msg = resolve_plan_network_notice(res_spec=None, has_vpc_service=True)
    assert lvl == "info"
    assert "VPC-Only Network Plan" in msg
    assert "zero EC2 instances" in msg
    assert "The EC2 instance has zero direct public internet exposure" not in msg


def test_permission_gate_untested_notice_matches_real_vs_mock_mode():
    real_lvl, real_msg = resolve_permission_gate_untested_notice(is_real_mode=True)
    assert real_lvl == "warning"
    assert "Real AWS Deployment Mode is active" in real_msg
    assert "Mock Mode is active" not in real_msg

    mock_lvl, mock_msg = resolve_permission_gate_untested_notice(is_real_mode=False)
    assert mock_lvl == "info"
    assert "Mock Mode is active" in mock_msg
