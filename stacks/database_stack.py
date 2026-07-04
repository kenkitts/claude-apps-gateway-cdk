"""
DatabaseStack: RDS PostgreSQL instance for Claude Apps Gateway's `store`.

Decisions encoded here (see PLAN.md):
  #2 RDS for PostgreSQL, single instance (not Aurora)
  #7 DB credential auto-created in Secrets Manager by CDK

Implementation note (open question #3 from PLAN.md, resolved):
The gateway wants ONE `postgres://` connection string in `GATEWAY_POSTGRES_URL`.
RDS's `Credentials.from_generated_secret()` stores username/password as JSON
keys but does NOT include a pre-assembled URL. Rather than reach for a custom
resource / Lambda to compose one, this stack builds the connection string
directly in the CDK app at synth time from the DB instance's resolved
attributes (endpoint address/port, known db name) plus references to the
secret's `password` JSON field. CDK's `ecs.Secret.fromSecretsManager(secret,
field)` resolves individual JSON fields at task-start time, so the full URL
can't be a single Secrets Manager value without a custom resource UNLESS we
pass the pieces separately and construct the URL as an ECS container
environment variable via a small init step.

For v1 simplicity, this stack takes the straightforward path: expose the DB
secret and instance as constructs, and GatewayStack assembles
GATEWAY_POSTGRES_URL by combining a plain-text host/port/dbname (safe to be
a normal env var — not secret) with the password pulled from Secrets Manager
via ecs.Secret, and username likewise from Secrets Manager. The gateway
requires the full DSN as one string, though — see the container command
wrapper described in gateway_stack.py, which composes the URL from
individual env vars at container startup via a shell wrapper. This avoids
a custom resource while keeping the password out of plain-text CFN outputs
and out of the baked image.
"""

from aws_cdk import (
    Stack,
    aws_ec2 as ec2,
    aws_rds as rds,
    RemovalPolicy,
    CfnOutput,
)
from constructs import Construct


class DatabaseStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        vpc: ec2.IVpc,
        database_security_group: ec2.ISecurityGroup,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self.db_name = "claude_gateway"

        # Auto-generated master credential -> Secrets Manager (decision #7).
        # JSON secret with keys: username, password, host, port, dbname,
        # engine, dbInstanceIdentifier (CDK/RDS populates host/port/dbname
        # automatically once attached via `credentials`).
        self.db_instance = rds.DatabaseInstance(
            self,
            "GatewayDatabase",
            # VER_16_4 and VER_17_1 were both rejected by live RDS in this
            # account/region ("Cannot find version X for postgres") --
            # aws-cdk-lib 2.170.0's version constants had drifted behind
            # RDS's live deprecation schedule. Upgraded aws-cdk-lib to
            # 2.260.0 (see requirements.txt) and confirmed 17.7 against
            # the account's live list via:
            #   aws rds describe-db-engine-versions --engine postgres \
            #     --region us-east-1 --query 'DBEngineVersions[].EngineVersion'
            # which returned (among others) 17.5, 17.6, 17.7, 17.8, 17.9,
            # 17.10, 18.1-18.4. Chose 17.7 as a mature (non-bleeding-edge)
            # major version with a matching CDK constant.
            engine=rds.DatabaseInstanceEngine.postgres(
                version=rds.PostgresEngineVersion.VER_17_7
            ),
            instance_type=ec2.InstanceType.of(
                ec2.InstanceClass.BURSTABLE4_GRAVITON, ec2.InstanceSize.MICRO
            ),
            vpc=vpc,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_ISOLATED),
            security_groups=[database_security_group],
            credentials=rds.Credentials.from_generated_secret(
                "claude_gateway_admin",
                secret_name="claude-gateway/db-credentials",
            ),
            database_name=self.db_name,
            allocated_storage=20,
            max_allocated_storage=100,
            storage_encrypted=True,
            # Multi-AZ off by default for v1 cost — see PLAN.md open question #4.
            # Flip to True for production HA:
            multi_az=False,
            deletion_protection=True,
            removal_policy=RemovalPolicy.SNAPSHOT,
            backup_retention=None,  # uses RDS default (1 day); raise for production
        )

        self.db_secret = self.db_instance.secret

        CfnOutput(self, "DbSecretArn", value=self.db_secret.secret_arn)
        CfnOutput(self, "DbEndpointAddress", value=self.db_instance.db_instance_endpoint_address)
        CfnOutput(self, "DbEndpointPort", value=self.db_instance.db_instance_endpoint_port)
        CfnOutput(self, "DbName", value=self.db_name)
