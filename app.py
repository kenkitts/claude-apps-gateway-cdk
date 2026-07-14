#!/usr/bin/env python3
"""
Claude Apps Gateway — AWS CDK app entrypoint.

This app wires up five stacks in dependency order:

  NetworkStack   -> VPC, subnets, NAT, Bedrock VPC interface endpoint, SGs
  DatabaseStack  -> RDS PostgreSQL + auto-generated credential secret
  GatewayStack   -> ECS Fargate service, ALB, task def, IAM roles, JWT secret,
                    admin API secrets, standalone ADOT collector service
  ClientVpnStack -> Client VPN endpoint for developer access to the
                    private ALB (mutual TLS, split-tunnel)
  DashboardStack -> CloudWatch dashboard for token usage, cost, and ADOT health

NOTHING in this app is deployed until `cdk deploy` is run explicitly.
"""

import os

import aws_cdk as cdk

from stacks.network_stack import NetworkStack
from stacks.database_stack import DatabaseStack
from stacks.gateway_stack import GatewayStack
from stacks.client_vpn_stack import ClientVpnStack
from stacks.dashboard_stack import DashboardStack

# ---------------------------------------------------------------------------
# Parameters (from PLAN.md — fill these in before deploying)
# ---------------------------------------------------------------------------
AWS_REGION = "us-east-1"

OIDC_ISSUER = "https://YOUR_OKTA_DOMAIN.okta.com"
OIDC_CLIENT_ID = "YOUR_OIDC_CLIENT_ID"
# Existing secret, NOT created by this stack. JSON key expected: OIDC_CLIENT_SECRET
OIDC_CLIENT_SECRET_ARN = (
    "arn:aws:secretsmanager:us-east-1:YOUR_ACCOUNT_ID:secret:dev/claude-gateway/oidc-client-secret-XXXXXX"
)

ALLOWED_EMAIL_DOMAIN = "YOUR_DOMAIN.com"
GATEWAY_PUBLIC_URL = "https://claude-gateway.YOUR_DOMAIN"

# Client VPN — mutual TLS. These ARNs do NOT exist until you run the
# easy-rsa procedure and import the resulting certs into ACM yourself.
# See README.md "Client VPN setup" for the exact commands. Placeholder
# values below WILL fail cdk synth/deploy until replaced with real ARNs.
VPN_SERVER_CERTIFICATE_ARN = "arn:aws:acm:us-east-1:YOUR_ACCOUNT_ID:certificate/YOUR_VPN_SERVER_CERT_ID"
VPN_CLIENT_CERTIFICATE_ARN = "arn:aws:acm:us-east-1:YOUR_ACCOUNT_ID:certificate/YOUR_VPN_CLIENT_CERT_ID"
VPN_CLIENT_CIDR = "10.100.0.0/22"

app = cdk.App()

env = cdk.Environment(
    account=os.environ.get("CDK_DEFAULT_ACCOUNT"),
    region=AWS_REGION,
)

# Applied at the App level so it propagates to every taggable resource in
# every stack below (VPC, subnets, security groups, RDS instance, ECS
# cluster/service/task definition, ALB, Secrets Manager secrets, etc.)
# via CloudFormation's tag propagation.
cdk.Tags.of(app).add("auto-delete", "no")
cdk.Tags.of(app).add("project", "claude-gateway")

network_stack = NetworkStack(
    app,
    "ClaudeGatewayNetworkStack",
    env=env,
    description="VPC, subnets, NAT, Bedrock PrivateLink endpoint for Claude Apps Gateway",
)

database_stack = DatabaseStack(
    app,
    "ClaudeGatewayDatabaseStack",
    env=env,
    vpc=network_stack.vpc,
    database_security_group=network_stack.database_security_group,
    description="RDS PostgreSQL for Claude Apps Gateway session/spend store",
)
database_stack.add_dependency(network_stack)

gateway_stack = GatewayStack(
    app,
    "ClaudeGatewayStack",
    env=env,
    vpc=network_stack.vpc,
    gateway_security_group=network_stack.gateway_security_group,
    alb_security_group=network_stack.alb_security_group,
    adot_collector_security_group=network_stack.adot_collector_security_group,
    db_instance=database_stack.db_instance,
    db_secret=database_stack.db_secret,
    oidc_issuer=OIDC_ISSUER,
    oidc_client_id=OIDC_CLIENT_ID,
    oidc_client_secret_arn=OIDC_CLIENT_SECRET_ARN,
    allowed_email_domain=ALLOWED_EMAIL_DOMAIN,
    gateway_public_url=GATEWAY_PUBLIC_URL,
    description="ECS Fargate service, ALB, and IAM for Claude Apps Gateway",
)
gateway_stack.add_dependency(database_stack)

client_vpn_stack = ClientVpnStack(
    app,
    "ClaudeGatewayClientVpnStack",
    env=env,
    vpc=network_stack.vpc,
    alb_security_group=network_stack.alb_security_group,
    server_certificate_arn=VPN_SERVER_CERTIFICATE_ARN,
    client_certificate_arn=VPN_CLIENT_CERTIFICATE_ARN,
    client_cidr_block=VPN_CLIENT_CIDR,
    description="Client VPN endpoint for developer access to Claude Apps Gateway's internal ALB",
)
client_vpn_stack.add_dependency(network_stack)
client_vpn_stack.add_dependency(gateway_stack)

# No add_dependency here deliberately -- this stack references the ECS
# cluster only by its literal name string, not via a CDK object reference.
# It can be deployed, iterated on, or torn down independently of the
# gateway infrastructure itself.
dashboard_stack = DashboardStack(
    app,
    "ClaudeGatewayDashboardStack",
    env=env,
    cluster_name="ClaudeGatewayStack-GatewayCluster30039C24-REPLACE_WITH_YOUR_CLUSTER_NAME",
    description="CloudWatch dashboard for Claude Gateway token usage by user and ADOT collector health",
)

app.synth()
