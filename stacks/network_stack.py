"""
NetworkStack: VPC, subnets, NAT gateways, Bedrock PrivateLink endpoint,
and security groups for Claude Apps Gateway.

Decisions encoded here (see PLAN.md):
  #4 New dedicated VPC (private subnets for Fargate+RDS, public for NAT only)
  #5 Bedrock VPC interface endpoint (PrivateLink) + NAT Gateway per AZ
  #6 No peering/TGW/VPN provisioned here — outputs are exported for the
     network team to wire up connectivity separately.
"""

import aws_cdk as cdk
from aws_cdk import (
    Stack,
    aws_ec2 as ec2,
    CfnOutput,
)
from constructs import Construct


class NetworkStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # ---------------------------------------------------------------
        # VPC: 2 AZs. Public subnets exist ONLY to host NAT gateways —
        # nothing internet-facing is deployed into them. Private subnets
        # (egress via NAT) host the ALB, Fargate tasks, and RDS.
        # ---------------------------------------------------------------
        self.vpc = ec2.Vpc(
            self,
            "GatewayVpc",
            # Explicit rather than relying on CDK's implicit default (which
            # happens to also be 10.0.0.0/16) — gateway_image/gateway.yaml's
            # `trusted_proxies` field hardcodes this same CIDR, so keep them
            # in lockstep if you ever change one.
            ip_addresses=ec2.IpAddresses.cidr("10.0.0.0/16"),
            # Explicit AZs rather than max_azs. Without this, CDK performs a
            # live AWS context lookup to enumerate available AZs in the
            # target account/region, which fails `cdk synth` when no AWS
            # credentials are configured (as during local-only validation).
            # us-east-1a/b are virtually always available; adjust here if
            # you deploy to a different region.
            availability_zones=["us-east-1a", "us-east-1b"],
            nat_gateways=2,  # one per AZ, per decision #5
            subnet_configuration=[
                ec2.SubnetConfiguration(
                    name="Public-NatOnly",
                    subnet_type=ec2.SubnetType.PUBLIC,
                    cidr_mask=24,
                ),
                ec2.SubnetConfiguration(
                    name="Private-App",
                    subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS,
                    cidr_mask=24,
                ),
                ec2.SubnetConfiguration(
                    name="Private-Data",
                    subnet_type=ec2.SubnetType.PRIVATE_ISOLATED,
                    cidr_mask=24,
                ),
            ],
        )

        # ---------------------------------------------------------------
        # Security groups
        # ---------------------------------------------------------------
        # ALB SG: inbound 443 restricted to the VPC's own CIDR for now.
        # This must be tightened/opened by whoever wires up developer
        # connectivity (decision #6) — e.g. widen to a peered VPC's CIDR
        # or a Client VPN's assigned range. Deliberately NOT 0.0.0.0/0.
        self.alb_security_group = ec2.SecurityGroup(
            self,
            "AlbSecurityGroup",
            vpc=self.vpc,
            description="Internal ALB for Claude Apps Gateway - private access only",
            allow_all_outbound=True,
        )
        self.alb_security_group.add_ingress_rule(
            peer=ec2.Peer.ipv4(self.vpc.vpc_cidr_block),
            connection=ec2.Port.tcp(443),
            description="HTTPS from within this VPC (widen after connectivity is wired up)",
        )

        # Gateway (ECS task) SG: only accepts traffic from the ALB SG.
        self.gateway_security_group = ec2.SecurityGroup(
            self,
            "GatewaySecurityGroup",
            vpc=self.vpc,
            description="Claude Apps Gateway ECS task",
            allow_all_outbound=True,
        )
        self.gateway_security_group.add_ingress_rule(
            peer=self.alb_security_group,
            connection=ec2.Port.tcp(8080),
            description="Gateway HTTP listener, from ALB only",
        )

        # Database SG: only accepts traffic from the gateway task SG.
        self.database_security_group = ec2.SecurityGroup(
            self,
            "DatabaseSecurityGroup",
            vpc=self.vpc,
            description="RDS PostgreSQL for Claude Apps Gateway",
            allow_all_outbound=False,
        )
        self.database_security_group.add_ingress_rule(
            peer=self.gateway_security_group,
            connection=ec2.Port.tcp(5432),
            description="Postgres from the gateway ECS task only",
        )

        # ADOT collector SG: standalone service (not a sidecar), reached
        # via the gateway ALB's :4318 listener rather than localhost.
        # This exists because the gateway's SSRF guard rejects loopback/
        # link-local destinations for telemetry.forward_to, so the
        # collector must be a real, routable address behind the ALB
        # rather than a same-task sidecar. Only the ALB SG may reach it —
        # the gateway container never talks to it directly.
        self.adot_collector_security_group = ec2.SecurityGroup(
            self,
            "AdotCollectorSecurityGroup",
            vpc=self.vpc,
            description="Standalone ADOT collector for Claude Apps Gateway telemetry",
            allow_all_outbound=True,
        )
        self.adot_collector_security_group.add_ingress_rule(
            peer=self.alb_security_group,
            connection=ec2.Port.tcp(4318),
            description="OTLP/HTTP from the gateway ALB only",
        )

        # ---------------------------------------------------------------
        # Bedrock VPC Interface Endpoint (PrivateLink) — decision #5.
        # Keeps every inference request off the public internet and off
        # NAT (no data-processing charges on this path).
        # ---------------------------------------------------------------
        self.bedrock_endpoint = ec2.InterfaceVpcEndpoint(
            self,
            "BedrockRuntimeEndpoint",
            vpc=self.vpc,
            service=ec2.InterfaceVpcEndpointAwsService("bedrock-runtime"),
            subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
            private_dns_enabled=True,
            security_groups=[self.gateway_security_group],
        )

        # ---------------------------------------------------------------
        # Outputs — for the network team to consume when wiring up
        # developer connectivity (decision #6, explicitly out of scope
        # for this stack).
        # ---------------------------------------------------------------
        CfnOutput(self, "VpcId", value=self.vpc.vpc_id)
        CfnOutput(
            self,
            "PrivateAppSubnetIds",
            value=",".join(
                s.subnet_id
                for s in self.vpc.select_subnets(
                    subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS
                ).subnets
            ),
        )
        CfnOutput(
            self,
            "PrivateDataSubnetIds",
            value=",".join(
                s.subnet_id
                for s in self.vpc.select_subnets(
                    subnet_type=ec2.SubnetType.PRIVATE_ISOLATED
                ).subnets
            ),
        )
        CfnOutput(self, "AlbSecurityGroupId", value=self.alb_security_group.security_group_id)
        CfnOutput(
            self,
            "AdotCollectorSecurityGroupId",
            value=self.adot_collector_security_group.security_group_id,
        )
