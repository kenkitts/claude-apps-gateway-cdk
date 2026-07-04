"""
DashboardStack — single CloudWatch dashboard for Claude Gateway token usage
and ADOT collector health.

Metrics source: the awsemf exporter in adot_collector/config.yaml writes
EMF-formatted documents to the /claude-gateway/metrics log group. CloudWatch
converts them into classic CloudWatch Metrics under the ClaudeGateway
namespace. These are queryable via standard SEARCH() / metric-math / the
get-metric-statistics API -- NOT the PromQL-only native OTLP metrics path.

Token usage breakdown:
- Hourly trend line, split by token type (input / output / cache) -- org-wide
- Daily totals per user (user.email dimension), bar chart

ADOT collector health:
- ECS CPU and memory utilization for the AdotCollectorService, using the
  cluster name passed in from app.py (CDK-generated, not a fixed string).

This stack has no CDK object dependencies on NetworkStack, DatabaseStack, or
GatewayStack -- it references the metric namespace, dimension names, and
cluster name only as strings, so it can be deployed and iterated independently.
"""

import json

from aws_cdk import (
    Stack,
    aws_cloudwatch as cloudwatch,
)
from constructs import Construct

# CloudWatch namespace emitted by the awsemf exporter (must match
# adot_collector/config.yaml's `namespace: ClaudeGateway`).
NAMESPACE = "ClaudeGateway"

# Metric name emitted by the Claude apps gateway OTLP instrumentation.
# Confirmed against code.claude.com/docs/en/monitoring-usage.
TOKEN_METRIC = "claude_code.token.usage"


class DashboardStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        cluster_name: str,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        dashboard = cloudwatch.Dashboard(
            self,
            "ClaudeGatewayDashboard",
            dashboard_name="ClaudeGateway",
        )

        widgets = [
            # ---------------------------------------------------------------
            # Row 1: org-wide token usage over time (hourly)
            # ---------------------------------------------------------------
            # SEARCH() with SUM across the `type` dimension gives one series
            # per token type (input, output, cache_read, cache_creation).
            # Period 3600 = 1 hour bins. SEARCH() is chosen over hardcoded
            # metric references so new token types appear automatically without
            # a stack update.
            {
                "type": "metric",
                "x": 0,
                "y": 0,
                "width": 24,
                "height": 6,
                "properties": {
                    "title": "Token usage over time — by type (org-wide, hourly)",
                    "view": "timeSeries",
                    "stacked": False,
                    "region": self.region,
                    "stat": "Sum",
                    "period": 3600,
                    "metrics": [
                        [
                            {
                                "expression": (
                                    f'SEARCH(\'{{{NAMESPACE},type}}'
                                    f' MetricName="{TOKEN_METRIC}"\', "Sum", 3600)'
                                ),
                                "label": "${PROP('Dim.type')}",
                                "id": "e1",
                            }
                        ]
                    ],
                },
            },

            # ---------------------------------------------------------------
            # Row 2: daily tokens per user (bar chart)
            # ---------------------------------------------------------------
            # SEARCH() across the `user.email` dimension, 86400s = 1 day.
            # Each distinct user email that has emitted at least one datapoint
            # appears as its own bar automatically -- no hardcoding required.
            {
                "type": "metric",
                "x": 0,
                "y": 6,
                "width": 24,
                "height": 8,
                "properties": {
                    "title": "Token usage per user (daily totals)",
                    "view": "bar",
                    "stacked": False,
                    "region": self.region,
                    "stat": "Sum",
                    "period": 86400,
                    "metrics": [
                        [
                            {
                                "expression": (
                                    f'SEARCH(\'{{{NAMESPACE},"user.email"}}'
                                    f' MetricName="{TOKEN_METRIC}"\', "Sum", 86400)'
                                ),
                                "label": "${PROP('Dim.user.email')}",
                                "id": "e1",
                            }
                        ]
                    ],
                },
            },

            # ---------------------------------------------------------------
            # Row 3: cost per user (daily, USD)
            # ---------------------------------------------------------------
            {
                "type": "metric",
                "x": 0,
                "y": 14,
                "width": 24,
                "height": 8,
                "properties": {
                    "title": "Cost per user — daily USD (claude_code.cost.usage)",
                    "view": "bar",
                    "stacked": False,
                    "region": self.region,
                    "stat": "Sum",
                    "period": 86400,
                    "metrics": [
                        [
                            {
                                "expression": (
                                    f'SEARCH(\'{{{NAMESPACE},"user.email"}}'
                                    f' MetricName="claude_code.cost.usage"\', "Sum", 86400)'
                                ),
                                "label": "${PROP('Dim.user.email')}",
                                "id": "e1",
                            }
                        ]
                    ],
                },
            },

            # ---------------------------------------------------------------
            # Row 4: token usage by model (daily)
            # ---------------------------------------------------------------
            {
                "type": "metric",
                "x": 0,
                "y": 22,
                "width": 24,
                "height": 8,
                "properties": {
                    "title": "Token usage by model (daily totals)",
                    "view": "bar",
                    "stacked": False,
                    "region": self.region,
                    "stat": "Sum",
                    "period": 86400,
                    "metrics": [
                        [
                            {
                                "expression": (
                                    f'SEARCH(\'{{{NAMESPACE},model}}'
                                    f' MetricName="{TOKEN_METRIC}"\', "Sum", 86400)'
                                ),
                                "label": "${PROP('Dim.model')}",
                                "id": "e1",
                            }
                        ]
                    ],
                },
            },

            # ---------------------------------------------------------------
            # Row 5: tokens by group (daily)
            # ---------------------------------------------------------------
            {
                "type": "metric",
                "x": 0,
                "y": 30,
                "width": 12,
                "height": 8,
                "properties": {
                    "title": "Token usage by group (daily totals)",
                    "view": "bar",
                    "stacked": False,
                    "region": self.region,
                    "stat": "Sum",
                    "period": 86400,
                    "metrics": [
                        [
                            {
                                "expression": (
                                    f'SEARCH(\'{{{NAMESPACE},"user.groups"}}'
                                    f' MetricName="{TOKEN_METRIC}"\', "Sum", 86400)'
                                ),
                                "label": "${PROP('Dim.user.groups')}",
                                "id": "e1",
                            }
                        ]
                    ],
                },
            },

            # ---------------------------------------------------------------
            # Row 5: cost by group (daily)
            # ---------------------------------------------------------------
            {
                "type": "metric",
                "x": 12,
                "y": 30,
                "width": 12,
                "height": 8,
                "properties": {
                    "title": "Cost by group — daily USD",
                    "view": "bar",
                    "stacked": False,
                    "region": self.region,
                    "stat": "Sum",
                    "period": 86400,
                    "metrics": [
                        [
                            {
                                "expression": (
                                    f'SEARCH(\'{{{NAMESPACE},"user.groups"}}'
                                    f' MetricName="claude_code.cost.usage"\', "Sum", 86400)'
                                ),
                                "label": "${PROP('Dim.user.groups')}",
                                "id": "e1",
                            }
                        ]
                    ],
                },
            },

            # ---------------------------------------------------------------
            # Row 6: tokens by query_source — main vs subagent (daily)
            # ---------------------------------------------------------------
            {
                "type": "metric",
                "x": 0,
                "y": 38,
                "width": 24,
                "height": 6,
                "properties": {
                    "title": "Token usage by query source — main (human) vs subagent (autonomous)",
                    "view": "bar",
                    "stacked": False,
                    "region": self.region,
                    "stat": "Sum",
                    "period": 86400,
                    "metrics": [
                        [
                            {
                                "expression": (
                                    f'SEARCH(\'{{{NAMESPACE},query_source}}'
                                    f' MetricName="{TOKEN_METRIC}"\', "Sum", 86400)'
                                ),
                                "label": "${PROP('Dim.query_source')}",
                                "id": "e1",
                            }
                        ]
                    ],
                },
            },

            # ---------------------------------------------------------------
            # Row 7: ADOT collector ECS health
            # ---------------------------------------------------------------
            # CPU and memory utilization for the AdotCollectorService. Uses
            # the ECS/ContainerInsights namespace (enabled on the cluster via
            # container_insights=True in gateway_stack.py). SEARCH() is used
            # so the CDK-generated service name doesn't need to be hardcoded
            # -- it will match any service in the cluster whose name contains
            # "AdotCollector". A flat line here while the token graphs are
            # also flat distinguishes "no usage" from "collector is down and
            # telemetry is silently dropping."
            {
                "type": "metric",
                "x": 0,
                "y": 44,
                "width": 12,
                "height": 6,
                "properties": {
                    "title": "ADOT collector — ECS CPU utilization",
                    "view": "timeSeries",
                    "stacked": False,
                    "region": self.region,
                    "stat": "Average",
                    "period": 300,
                    "metrics": [
                        [
                            {
                                "expression": (
                                    f'SEARCH(\'{{ECS/ContainerInsights,ClusterName,ServiceName}}'
                                    f' ClusterName="{cluster_name}" MetricName="CpuUtilized"\','
                                    ' "Average", 300)'
                                ),
                                "label": "",
                                "id": "cpu",
                            }
                        ]
                    ],
                },
            },
            {
                "type": "metric",
                "x": 12,
                "y": 44,
                "width": 12,
                "height": 6,
                "properties": {
                    "title": "ADOT collector — ECS memory utilization",
                    "view": "timeSeries",
                    "stacked": False,
                    "region": self.region,
                    "stat": "Average",
                    "period": 300,
                    "metrics": [
                        [
                            {
                                "expression": (
                                    f'SEARCH(\'{{ECS/ContainerInsights,ClusterName,ServiceName}}'
                                    f' ClusterName="{cluster_name}" MetricName="MemoryUtilized"\','
                                    ' "Average", 300)'
                                ),
                                "label": "",
                                "id": "mem",
                            }
                        ]
                    ],
                },
            },
        ]

        cfn_dashboard = dashboard.node.default_child
        cfn_dashboard.dashboard_body = json.dumps({"widgets": widgets})
