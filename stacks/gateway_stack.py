"""
GatewayStack: ECS Fargate service + internal ALB for Claude Apps Gateway,
with a standalone ADOT collector service forwarding metrics to CloudWatch.

Decisions encoded here:
  #1 ECS on Fargate
  #3 Internal ALB
  #7 JWT secret + admin API keys auto-generated in Secrets Manager;
     OIDC client secret is an existing ARN passed in
  #8 gateway.yaml baked into the Docker image at build time
  #9 Standalone ADOT collector ECS service -> CloudWatch Metrics via awsemf
     (not a sidecar — the gateway's SSRF guard blocks loopback destinations)

Note: the ACM certificate ARN in from_certificate_arn() below is a
placeholder. Replace YOUR_ACCOUNT_ID and YOUR_CERT_ID with your real
ACM certificate ARN covering your gateway public URL.
"""

from aws_cdk import (
    Stack,
    Duration,
    CfnOutput,
    aws_ec2 as ec2,
    aws_ecs as ecs,
    aws_ecr_assets as ecr_assets,
    aws_elasticloadbalancingv2 as elbv2,
    aws_iam as iam,
    aws_secretsmanager as secretsmanager,
    aws_rds as rds,
    aws_logs as logs,
    aws_certificatemanager as acm,
)
from aws_cdk.aws_ecr_assets import Platform
from constructs import Construct


class GatewayStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        vpc: ec2.IVpc,
        gateway_security_group: ec2.ISecurityGroup,
        alb_security_group: ec2.ISecurityGroup,
        adot_collector_security_group: ec2.ISecurityGroup,
        db_instance: rds.DatabaseInstance,
        db_secret: secretsmanager.ISecret,
        oidc_issuer: str,
        oidc_client_id: str,
        oidc_client_secret_arn: str,
        allowed_email_domain: str,
        gateway_public_url: str,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # -----------------------------------------------------------
        # Secrets: JWT signing secret (decision #7 — CDK-generated)
        # -----------------------------------------------------------
        jwt_secret = secretsmanager.Secret(
            self,
            "GatewayJwtSecret",
            secret_name="claude-gateway/jwt-secret",
            generate_secret_string=secretsmanager.SecretStringGenerator(
                # >= 32 bytes entropy per the config reference recommendation
                password_length=44,
                exclude_punctuation=True,
            ),
        )

        # Admin API keys for spend limits (decision: CDK-generated, same
        # pattern as JWT secret). Two separate secrets so read-only keys
        # can be distributed independently without exposing write access.
        admin_write_secret = secretsmanager.Secret(
            self,
            "GatewayAdminWriteKey",
            secret_name="claude-gateway/admin-write-key",
            generate_secret_string=secretsmanager.SecretStringGenerator(
                password_length=44,
                exclude_punctuation=True,
            ),
        )
        admin_read_secret = secretsmanager.Secret(
            self,
            "GatewayAdminReadKey",
            secret_name="claude-gateway/admin-read-key",
            generate_secret_string=secretsmanager.SecretStringGenerator(
                password_length=44,
                exclude_punctuation=True,
            ),
        )

        # Existing secret — NOT created here. Must contain JSON key
        # "OIDC_CLIENT_SECRET" (see PLAN.md for how this was provisioned).
        oidc_client_secret = secretsmanager.Secret.from_secret_complete_arn(
            self, "OidcClientSecret", oidc_client_secret_arn
        )

        # -----------------------------------------------------------
        # ECS cluster (Fargate only — no EC2 capacity provider)
        # -----------------------------------------------------------
        cluster = ecs.Cluster(self, "GatewayCluster", vpc=vpc, container_insights=True)

        # -----------------------------------------------------------
        # Docker image: built from gateway_image/, gateway.yaml baked in
        # (decision #8). CDK builds + pushes to a CDK-managed ECR repo
        # at deploy time.
        # -----------------------------------------------------------
        gateway_image_asset = ecr_assets.DockerImageAsset(
            self,
            "GatewayImage",
            directory="gateway_image",
            # Explicit platform, not left to the build host's native arch.
            # Fargate's runtime_platform defaults to X86_64 (not overridden
            # below), but Finch on Apple Silicon builds ARM64 natively by
            # default, which produced "exec format error" at container
            # start when the mismatch went unnoticed. Forcing amd64 here
            # keeps the build platform in lockstep with the task
            # definition's default, and matches the Dockerfile's
            # CLAUDE_CODE_PLATFORM=linux-x64 build arg for the claude
            # binary fetch (already verified working for linux-x64).
            platform=Platform.LINUX_AMD64,
        )

        # -----------------------------------------------------------
        # CloudWatch log group (application logs — separate from the
        # ADOT metrics path, which is decision #9's OTLP forwarding)
        # -----------------------------------------------------------
        log_group = logs.LogGroup(
            self,
            "GatewayLogGroup",
            log_group_name="/claude-gateway/service",
            retention=logs.RetentionDays.ONE_MONTH,
        )

        # -----------------------------------------------------------
        # Task role: what the RUNNING gateway container is allowed to call.
        # Bedrock permissions scoped to inference-profile + foundation
        # model ARNs per the docs' IAM configuration section.
        # The AllowAdotCloudWatchMetrics statement is retained for
        # compatibility but is not used by the gateway container itself —
        # the ADOT collector has its own task role (AdotCollectorTaskRole).
        # -----------------------------------------------------------
        task_role = iam.Role(
            self,
            "GatewayTaskRole",
            assumed_by=iam.ServicePrincipal("ecs-tasks.amazonaws.com"),
        )
        task_role.add_to_policy(
            iam.PolicyStatement(
                sid="AllowModelAndInferenceProfileAccess",
                effect=iam.Effect.ALLOW,
                actions=[
                    "bedrock:InvokeModel",
                    "bedrock:InvokeModelWithResponseStream",
                    "bedrock:ListInferenceProfiles",
                    "bedrock:GetInferenceProfile",
                ],
                resources=[
                    f"arn:aws:bedrock:{self.region}:{self.account}:inference-profile/us.anthropic.*",
                    "arn:aws:bedrock:*::foundation-model/anthropic.*",
                ],
            )
        )
        task_role.add_to_policy(
            iam.PolicyStatement(
                sid="AllowAdotCloudWatchMetrics",
                effect=iam.Effect.ALLOW,
                actions=["cloudwatch:PutMetricData"],
                resources=["*"],
                conditions={
                    "StringEquals": {"cloudwatch:namespace": "ClaudeGateway"}
                },
            )
        )

        # -----------------------------------------------------------
        # Task definition
        # -----------------------------------------------------------
        task_definition = ecs.FargateTaskDefinition(
            self,
            "GatewayTaskDefinition",
            cpu=512,       # 0.5 vCPU — v1 starting point, see PLAN.md open Q5
            memory_limit_mib=1024,
            task_role=task_role,
        )

        gateway_container = task_definition.add_container(
            "gateway",
            image=ecs.ContainerImage.from_docker_image_asset(gateway_image_asset),
            logging=ecs.LogDrivers.aws_logs(stream_prefix="gateway", log_group=log_group),
            environment={
                # Non-secret config passed as plain env vars, consumed by
                # gateway.yaml's ${VAR} expansion.
                "CLAUDE_GATEWAY_LOG_LEVEL": "info",
                # Postgres host/port/dbname are not secret; only the
                # credential is. The gateway needs ONE postgres:// URL in
                # GATEWAY_POSTGRES_URL — assembled by the container's
                # entrypoint wrapper script (see gateway_image/Dockerfile)
                # from these discrete pieces plus the two secret-sourced
                # env vars below. This avoids a custom resource just to
                # pre-compose a connection string.
                "PGHOST": db_instance.db_instance_endpoint_address,
                "PGPORT": db_instance.db_instance_endpoint_port,
                "PGDATABASE": "claude_gateway",
                "PGSSLMODE": "require",
            },
            secrets={
                "OIDC_CLIENT_SECRET": ecs.Secret.from_secrets_manager(
                    oidc_client_secret, "OIDC_CLIENT_SECRET"
                ),
                "GATEWAY_JWT_SECRET": ecs.Secret.from_secrets_manager(jwt_secret),
                "PGUSER": ecs.Secret.from_secrets_manager(db_secret, "username"),
                "PGPASSWORD": ecs.Secret.from_secrets_manager(db_secret, "password"),
                "GATEWAY_ADMIN_WRITE_KEY": ecs.Secret.from_secrets_manager(admin_write_secret),
                "GATEWAY_ADMIN_READ_KEY": ecs.Secret.from_secrets_manager(admin_read_secret),
            },
            port_mappings=[ecs.PortMapping(container_port=8080, protocol=ecs.Protocol.TCP)],
        )

        # -----------------------------------------------------------
        # Fargate service
        # -----------------------------------------------------------
        service = ecs.FargateService(
            self,
            "GatewayService",
            cluster=cluster,
            task_definition=task_definition,
            desired_count=2,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
            security_groups=[gateway_security_group],
            assign_public_ip=False,
            health_check_grace_period=Duration.seconds(60),
        )

        # Autoscaling: floor of 2 tasks so the service never drops below
        # that, even during scale-in events.
        gateway_scaling = service.auto_scale_task_count(
            min_capacity=2,
            max_capacity=4,
        )
        gateway_scaling.scale_on_cpu_utilization(
            "GatewayCpuScaling",
            target_utilization_percent=70,
        )

        # -----------------------------------------------------------
        # Internal ALB (decision #3)
        #
        # NOTE: certificate_arn below is a PLACEHOLDER. Per PLAN.md open
        # question #1, you must supply a real ACM certificate ARN
        # covering `claude-gateway.YOUR_DOMAIN` (or its
        # validated equivalent) before this will synth/deploy correctly.
        # -----------------------------------------------------------
        alb = elbv2.ApplicationLoadBalancer(
            self,
            "GatewayAlb",
            vpc=vpc,
            internet_facing=False,
            security_group=alb_security_group,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
        )

        certificate = acm.Certificate.from_certificate_arn(
            self,
            "GatewayCertificate",
            "arn:aws:acm:us-east-1:YOUR_ACCOUNT_ID:certificate/YOUR_GATEWAY_CERT_ID",
        )
        listener = alb.add_listener(
            "HttpsListener",
            port=443,
            certificates=[certificate],
        )

        listener.add_targets(
            "GatewayTargets",
            port=8080,
            protocol=elbv2.ApplicationProtocol.HTTP,
            targets=[service],
            health_check=elbv2.HealthCheck(
                path="/healthz",
                healthy_http_codes="200",
                interval=Duration.seconds(30),
                timeout=Duration.seconds(5),
            ),
        )

        # -----------------------------------------------------------
        # Standalone ADOT collector (decision #9, revised) — the gateway's
        # SSRF guard rejects loopback/link-local telemetry.forward_to
        # destinations, so a same-task sidecar reached over localhost
        # cannot work (confirmed by a real ECONNREFUSED_SSRF error in
        # production — see PLAN.md deployment log). Moved to its own
        # Fargate service, reached via a second HTTPS listener on the
        # SAME gateway ALB (reusing the existing ACM cert) rather than a
        # new load balancer. This collector is NOT in the inference
        # path -- if it's down, telemetry drops but gateway auth/
        # inference continue unaffected.
        #
        # Uses the awsemf exporter (see adot_collector/config.yaml),
        # which only needs CloudWatch Logs write permissions -- no SigV4
        # signing extension required, since awsemf writes EMF-formatted
        # metric documents to a log group rather than calling CloudWatch's
        # native OTLP metrics endpoint directly.
        # -----------------------------------------------------------
        adot_log_group = logs.LogGroup(
            self,
            "AdotCollectorLogGroup",
            log_group_name="/claude-gateway/adot-collector",
            retention=logs.RetentionDays.ONE_MONTH,
        )

        adot_task_role = iam.Role(
            self,
            "AdotCollectorTaskRole",
            assumed_by=iam.ServicePrincipal("ecs-tasks.amazonaws.com"),
        )
        # awsemf exporter writes EMF-formatted metric documents to a
        # CloudWatch Logs log group (/claude-gateway/metrics) -- it does
        # NOT call cloudwatch:PutMetricData directly. CloudWatch converts
        # the embedded metric format documents into CloudWatch Metrics
        # automatically. No SigV4 signing extension is required.
        adot_task_role.add_to_policy(
            iam.PolicyStatement(
                sid="AllowEmfMetricsWrite",
                effect=iam.Effect.ALLOW,
                actions=[
                    "logs:PutLogEvents",
                    "logs:CreateLogStream",
                    "logs:CreateLogGroup",
                    "logs:DescribeLogGroups",
                    "logs:DescribeLogStreams",
                ],
                resources=[
                    f"arn:aws:logs:{self.region}:{self.account}:log-group:/claude-gateway/metrics*"
                ],
            )
        )

        adot_image_asset = ecr_assets.DockerImageAsset(
            self,
            "AdotCollectorImage",
            directory="adot_collector",
            platform=Platform.LINUX_AMD64,
        )

        adot_task_definition = ecs.FargateTaskDefinition(
            self,
            "AdotCollectorTaskDefinition",
            cpu=256,
            memory_limit_mib=512,
            task_role=adot_task_role,
        )
        adot_task_definition.add_container(
            "adot-collector",
            image=ecs.ContainerImage.from_docker_image_asset(adot_image_asset),
            logging=ecs.LogDrivers.aws_logs(stream_prefix="adot", log_group=adot_log_group),
            port_mappings=[ecs.PortMapping(container_port=4318, protocol=ecs.Protocol.TCP)],
        )

        adot_service = ecs.FargateService(
            self,
            "AdotCollectorService",
            cluster=cluster,
            task_definition=adot_task_definition,
            desired_count=2,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
            security_groups=[adot_collector_security_group],
            assign_public_ip=False,
        )

        # Autoscaling: floor of 2 tasks so telemetry collection stays
        # available even during scale-in.
        adot_scaling = adot_service.auto_scale_task_count(
            min_capacity=2,
            max_capacity=4,
        )
        adot_scaling.scale_on_cpu_utilization(
            "AdotCpuScaling",
            target_utilization_percent=70,
        )

        # Second HTTPS listener on the SAME ALB, same cert, different
        # port -- keeps telemetry traffic on a separate listener/target
        # group from gateway inference/auth traffic on :443, without
        # standing up a second load balancer.
        telemetry_listener = alb.add_listener(
            "TelemetryHttpsListener",
            port=4318,
            protocol=elbv2.ApplicationProtocol.HTTPS,
            certificates=[certificate],
        )
        telemetry_listener.add_targets(
            "AdotCollectorTargets",
            port=4318,
            protocol=elbv2.ApplicationProtocol.HTTP,
            targets=[adot_service],
            health_check=elbv2.HealthCheck(
                path="/",
                healthy_http_codes="200-404",  # OTLP receiver has no dedicated health path
                interval=Duration.seconds(30),
                timeout=Duration.seconds(5),
            ),
        )

        CfnOutput(self, "AlbDnsName", value=alb.load_balancer_dns_name)
        CfnOutput(self, "EcsClusterName", value=cluster.cluster_name)
        CfnOutput(self, "EcsServiceName", value=service.service_name)
        CfnOutput(self, "GatewayPublicUrlExpected", value=gateway_public_url)
