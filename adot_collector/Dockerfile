# ADOT Collector standalone ECS service image — receives OTLP metrics from
# the gateway via the ALB's :4318 listener and forwards to CloudWatch Metrics
# via the awsemf exporter (decision #9). No logs or traces pipeline.
# Build: 2026-07-03
#
# Uses AWS's own published ADOT collector base image, overriding only the
# config file.

FROM public.ecr.aws/aws-observability/aws-otel-collector:latest

COPY config.yaml /etc/ecs/config.yaml

CMD ["--config=/etc/ecs/config.yaml"]
