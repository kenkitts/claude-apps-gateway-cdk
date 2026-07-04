"""
ClientVpnStack: AWS Client VPN endpoint for developer access to the
private internal ALB fronting Claude Apps Gateway.

Decisions encoded here (per user, 2026-07-01):
  - Mutual TLS authentication (not SAML/AD federated)
  - Client CIDR: 10.100.0.0/22 (does not overlap the VPC's 10.0.0.0/16)
  - Split-tunnel: only VPC-destined traffic routes through the VPN

Prerequisite (NOT done by this stack -- see README.md "Client VPN setup"):
  Generate a CA + server certificate + client certificate via easy-rsa,
  import the CA and server certificate into ACM, per AWS's documented
  procedure: https://docs.aws.amazon.com/vpn/latest/clientvpn-admin/mutual.html
  This is a one-time imperative step, not something CDK models
  declaratively -- pass the resulting ACM certificate ARNs as parameters
  below (see app.py).
"""

from aws_cdk import (
    Stack,
    CfnOutput,
    aws_ec2 as ec2,
    aws_certificatemanager as acm,
    aws_logs as logs,
)
from constructs import Construct


class ClientVpnStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        vpc: ec2.IVpc,
        alb_security_group: ec2.ISecurityGroup,
        server_certificate_arn: str,
        client_certificate_arn: str,
        client_cidr_block: str = "10.100.0.0/22",
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        server_certificate = acm.Certificate.from_certificate_arn(
            self, "VpnServerCertificate", server_certificate_arn
        )
        client_certificate = acm.Certificate.from_certificate_arn(
            self, "VpnClientCertificate", client_certificate_arn
        )

        # Dedicated security group for VPN clients. This is what gets
        # granted ingress on the ALB security group below -- NOT the raw
        # client CIDR -- so revoking VPN access later is a security-group
        # change, not a route change.
        self.vpn_client_security_group = ec2.SecurityGroup(
            self,
            "VpnClientSecurityGroup",
            vpc=vpc,
            description="AWS Client VPN connected devices",
            allow_all_outbound=True,
        )

        # CloudWatch log group for connection logging -- required input
        # for ClientVpnEndpoint's logging config, and useful for auditing
        # who connected/when given this fronts a gateway holding your
        # Bedrock credential.
        log_group = logs.LogGroup(
            self,
            "VpnConnectionLogGroup",
            log_group_name="/claude-gateway/client-vpn",
            retention=logs.RetentionDays.ONE_MONTH,
        )

        self.vpn_endpoint = ec2.ClientVpnEndpoint(
            self,
            "GatewayClientVpn",
            vpc=vpc,
            cidr=client_cidr_block,
            server_certificate_arn=server_certificate.certificate_arn,
            client_certificate_arn=client_certificate.certificate_arn,
            # False because we add our own explicit authorization rule
            # below. The construct's default (True) would create an
            # equivalent "allow all to VPC CIDR" rule automatically,
            # which would collide with the explicit add_authorization_rule
            # call below and fail deployment with a duplicate rule error.
            authorize_all_users_to_vpc_cidr=False,
            # Split-tunnel: only traffic destined for the VPC's CIDR
            # routes through the VPN. Everything else (general internet
            # browsing) goes direct on the client's own connection.
            split_tunnel=True,
            security_groups=[self.vpn_client_security_group],
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
            self_service_portal=False,
            log_group=log_group,
        )

        # Authorization rule: VPN clients may reach the VPC's CIDR (where
        # the internal ALB lives) but nothing else. Per the AWS Client VPN
        # authorization model, access is deny-by-default -- this single
        # rule is what actually lets traffic through to the ALB.
        self.vpn_endpoint.add_authorization_rule(
            "AuthorizeVpcAccess",
            cidr=vpc.vpc_cidr_block,
            description="Allow VPN clients to reach the gateway VPC (ALB, etc.)",
        )

        # Grant the VPN client security group ingress on the ALB security
        # group, port 443. Uses the low-level CfnSecurityGroupIngress
        # resource rather than alb_security_group.add_ingress_rule(...).
        # The higher-level method mutates the imported NetworkStack
        # construct in place, which CDK interprets as ClientVpnStack's
        # security group needing to exist before NetworkStack's rule can
        # reference it -- combined with ClientVpnStack's OWN explicit
        # dependency on NetworkStack (for the VPC), that's a cycle CDK
        # refuses to synthesize ("DependencyCycle" error). Declaring the
        # ingress rule as its own resource, referencing both security
        # group IDs by value, avoids the ownership/ordering conflict
        # entirely -- CloudFormation just needs both groups to exist,
        # which the explicit add_dependency(network_stack) already
        # guarantees.
        ec2.CfnSecurityGroupIngress(
            self,
            "AlbIngressFromVpnClients",
            group_id=alb_security_group.security_group_id,
            source_security_group_id=self.vpn_client_security_group.security_group_id,
            ip_protocol="tcp",
            from_port=443,
            to_port=443,
            description="HTTPS from Client VPN-connected developers",
        )

        CfnOutput(self, "ClientVpnEndpointId", value=self.vpn_endpoint.endpoint_id)
        CfnOutput(
            self,
            "ClientVpnSecurityGroupId",
            value=self.vpn_client_security_group.security_group_id,
        )
