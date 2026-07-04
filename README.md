# Claude Apps Gateway — AWS CDK Deployment

This CDK app deploys [Claude Apps Gateway](https://code.claude.com/docs/en/claude-apps-gateway)
on AWS: ECS Fargate behind an internal ALB, RDS PostgreSQL, an Amazon
Bedrock upstream reached via VPC PrivateLink, a standalone ADOT collector
service forwarding gateway metrics to CloudWatch, and an AWS Client VPN
endpoint for developer access.

## Architecture

```
Developer laptop
  └── AWS Client VPN (mutual TLS)
        └── Internal ALB
              ├── :443  → Gateway ECS service (ECS Fargate)
              │           ├── Bedrock via VPC PrivateLink
              │           └── RDS PostgreSQL (session store + spend tracking)
              └── :4318 → ADOT Collector ECS service (standalone Fargate service)
                          └── CloudWatch Metrics (awsemf exporter, ClaudeGateway namespace)
```

**Why a standalone ADOT service (not a sidecar):** The gateway binary has
a built-in SSRF guard that blocks loopback (`localhost`) destinations,
which is where a same-task sidecar would be reachable. The collector runs
as its own Fargate service, reached via a second HTTPS listener on the
same ALB.

## Prerequisites

Before deploying, complete these steps:

- AWS CDK v2, Python 3.11+
- `pip install -r requirements.txt -r requirements-dev.txt`
- AWS credentials for the target account/region (`us-east-1`)
- An ACM certificate covering your gateway hostname, imported or issued in
  `us-east-1`. Put the ARN in `gateway_stack.py`.
- An OIDC client secret stored in Secrets Manager. Update the ARN in
  `app.py` (JSON key `OIDC_CLIENT_SECRET`).
- Fill in all `YOUR_*` placeholders in `app.py` and `gateway_image/gateway.yaml`
  before running `cdk synth`.

## Deploy order

```bash
cdk bootstrap                          # once per account/region
cdk synth                              # review generated CloudFormation
cdk deploy ClaudeGatewayNetworkStack
cdk deploy ClaudeGatewayDatabaseStack
cdk deploy ClaudeGatewayStack
cdk deploy ClaudeGatewayClientVpnStack # after completing "Client VPN setup" below
cdk deploy ClaudeGatewayDashboardStack # independent, can deploy any time
```

Or `cdk deploy --all` once you're comfortable — stack dependencies are
declared via `add_dependency()` in `app.py`.

**Note on `ClaudeGatewayClientVpnStack`:** deploying this stack for the
first time requires a redeploy of `ClaudeGatewayNetworkStack` first — it
adds a new CloudFormation export (the VPC CIDR block) that didn't exist in
earlier deploys. This is additive only and won't recreate any existing
VPC resources.

**Docker builds:** CDK builds container images using Docker by default.
If you're using Finch on Apple Silicon:

```bash
CDK_DOCKER=finch cdk deploy ClaudeGatewayStack
```

## Client VPN setup (manual, one-time, before deploying ClaudeGatewayClientVpnStack)

The internal ALB is only reachable from within the VPC. `ClientVpnStack`
provisions an AWS Client VPN endpoint using **mutual TLS** authentication.
This is a one-time imperative step using `easy-rsa`, per
[AWS's documented procedure](https://docs.aws.amazon.com/vpn/latest/clientvpn-admin/mutual.html):

```bash
git clone https://github.com/OpenVPN/easy-rsa.git
cd easy-rsa/easyrsa3

./easyrsa init-pki
./easyrsa build-ca nopass
./easyrsa --san=DNS:server build-server-full server nopass
./easyrsa build-client-full <your-name> nopass   # repeat per developer

mkdir ~/claude-gateway-vpn-certs/
cp pki/ca.crt ~/claude-gateway-vpn-certs/
cp pki/issued/server.crt ~/claude-gateway-vpn-certs/
cp pki/private/server.key ~/claude-gateway-vpn-certs/
cp pki/issued/<your-name>.crt ~/claude-gateway-vpn-certs/
cp pki/private/<your-name>.key ~/claude-gateway-vpn-certs/
cd ~/claude-gateway-vpn-certs/
```

Import the certificates into ACM:

```bash
aws acm import-certificate \
  --certificate fileb://server.crt \
  --private-key fileb://server.key \
  --certificate-chain fileb://ca.crt \
  --region us-east-1

aws acm import-certificate \
  --certificate fileb://<your-name>.crt \
  --private-key fileb://<your-name>.key \
  --certificate-chain fileb://ca.crt \
  --region us-east-1
```

Each command returns a `CertificateArn`. Put those ARNs into
`VPN_SERVER_CERTIFICATE_ARN` and `VPN_CLIENT_CERTIFICATE_ARN` in `app.py`.

**Keep the CA private key and `pki/` directory safe** — you need the CA
to issue certificates for additional developers. Do not commit it to source
control (it is gitignored).

After deploying `ClaudeGatewayClientVpnStack`, download the Client VPN
configuration from the AWS Console (VPC → Client VPN Endpoints → your
endpoint → Download client configuration), then append your client cert
and key per [AWS's format](https://docs.aws.amazon.com/vpn/latest/clientvpn-admin/add-config-file-cert-key.html):

```
<cert>
(contents of <your-name>.crt)
</cert>

<key>
(contents of <your-name>.key)
</key>
```

Import the `.ovpn` file into the AWS Client VPN desktop app or any
OpenVPN-compatible client.

## Manual steps required after deploy

These are out of scope for the CDK stack:

1. **DNS** — create a private Route 53 hosted zone (or split-horizon DNS)
   for `claude-gateway.YOUR_DOMAIN`, pointing at the `AlbDnsName` stack
   output. The gateway hostname must resolve to a private IP only —
   Claude Code's `/login` flow rejects any gateway hostname that resolves
   to a public address.
2. **OAuth redirect URI** — register
   `https://claude-gateway.YOUR_DOMAIN/oauth/callback` on your Okta app.
3. **Network connectivity** — peering, Transit Gateway, or Direct Connect
   from developer machines into the VPC (or use the Client VPN above).
   Use the `VpcId` and `PrivateAppSubnetIds` outputs from `NetworkStack`.
4. **Bedrock model access** — enable the target Claude models in the
   Bedrock console, `us-east-1` region.

## Verifying after deploy

Three checks confirm the OAuth surface works:

```bash
curl -s https://claude-gateway.YOUR_DOMAIN/.well-known/oauth-authorization-server | jq
curl -s -X POST https://claude-gateway.YOUR_DOMAIN/oauth/device_authorization | jq
# then open the returned verification_uri_complete in a browser
```

These validate OAuth only. A real developer sign-in (below) validates the
full path including JWT signing and the Postgres-backed session store.

## Connecting a developer

**`claude auth login` is the wrong command** — it only handles Anthropic's
hosted accounts and has no gateway option. When `forceLoginMethod` and
`forceLoginGatewayUrl` are set in managed settings, Claude Code
automatically prompts for gateway sign-in on startup.

**1. Connect the Client VPN** so the developer's machine can reach the
private ALB.

**2. Write the managed-settings file** (requires `sudo` on macOS —
`forceLoginGatewayUrl` is only honored at the managed policy tier):

```bash
# macOS
sudo mkdir -p "/Library/Application Support/ClaudeCode"
sudo tee "/Library/Application Support/ClaudeCode/managed-settings.json" > /dev/null << 'EOF'
{
  "forceLoginMethod": "gateway",
  "forceLoginGatewayUrl": "https://claude-gateway.YOUR_DOMAIN"
}
EOF

# Linux / WSL
sudo mkdir -p /etc/claude-code
sudo tee /etc/claude-code/managed-settings.json > /dev/null << 'EOF'
{
  "forceLoginMethod": "gateway",
  "forceLoginGatewayUrl": "https://claude-gateway.YOUR_DOMAIN"
}
EOF
```

**3. Launch `claude`.** Because `forceLoginMethod` and `forceLoginGatewayUrl`
are set in managed settings, Claude Code automatically prompts for gateway
sign-in on startup — no `/login` command needed. It opens directly on a
**Cloud gateway** screen with the URL pre-filled. Complete the browser
sign-in.

**4. Confirm with `/status`.** Check for:
- `API provider: Cloud gateway`
- Correct `Gateway URL`
- `Setting sources: Enterprise managed settings (remote)` (or `(file)` on
  first login before the gateway takes over settings delivery)

## Observability

Token usage and cost metrics flow from the gateway → ADOT collector →
CloudWatch via the EMF exporter under the `ClaudeGateway` namespace.

A CloudWatch dashboard (`ClaudeGateway`) is deployed by
`ClaudeGatewayDashboardStack` with the following widgets:

- Token usage over time by type (input / output / cache)
- Token usage per user
- Cost per user (USD)
- Token usage by model
- Token usage by group and cost by group (requires IdP groups claim)
- Token usage by query source (human vs autonomous subagent)
- ADOT collector ECS health (CPU + memory)

Metrics populate within ~60 seconds of inference activity. The `{user.groups}`
dimension requires users to have authenticated after the `groups` OIDC scope
was added — users must re-authenticate (restart Claude Code and complete the
gateway sign-in flow) to get a fresh JWT with the groups claim included.

## Cost controls

The gateway's built-in spend limits Admin API is enabled. After deploy,
retrieve the write key and set per-group caps:

```bash
# Get the write key
aws secretsmanager get-secret-value \
  --secret-id claude-gateway/admin-write-key \
  --query SecretString --output text

# Set an org-wide monthly default (amount in USD cents)
curl -sS https://claude-gateway.YOUR_DOMAIN/v1/organizations/spend_limits \
  -H "x-api-key: <write_key>" \
  -H "Content-Type: application/json" \
  -d '{"scope": {"type": "organization"}, "amount": "5000", "period": "monthly"}'

# Set a per-group cap
curl -sS https://claude-gateway.YOUR_DOMAIN/v1/organizations/spend_limits \
  -H "x-api-key: <write_key>" \
  -H "Content-Type: application/json" \
  -d '{"scope": {"type": "rbac_group", "rbac_group_id": "YOUR_GROUP_NAME"}, "amount": "10000", "period": "monthly"}'

# Check current spend for all users (sorted by spend)
curl -sS "https://claude-gateway.YOUR_DOMAIN/v1/organizations/spend_limits/effective?period[]=monthly&sort=spend_desc" \
  -H "x-api-key: <write_key>" | jq
```

See the [spend limits docs](https://code.claude.com/docs/en/claude-apps-gateway-spend-limits)
for the full API reference.

## Structure

```
app.py                       CDK app entrypoint — stack wiring, all parameters
stacks/
  network_stack.py           VPC, subnets, NAT, Bedrock VPC endpoint, security groups
  database_stack.py          RDS PostgreSQL + Secrets Manager credential
  gateway_stack.py           ECS Fargate service, ALB, task definition, IAM, JWT secret,
                             admin API secrets, standalone ADOT collector service
  client_vpn_stack.py        AWS Client VPN endpoint (mutual TLS)
  dashboard_stack.py         CloudWatch dashboard (token usage, cost, ADOT health)
gateway_image/
  Dockerfile                 Gateway container image — fetches and verifies claude binary
  gateway.yaml               Baked-in config (no literal secrets, ${VAR} expansion only)
  entrypoint.sh              Assembles GATEWAY_POSTGRES_URL from PG* env vars, execs claude
adot_collector/
  Dockerfile                 ADOT collector image
  config.yaml                OTLP receiver → awsemf exporter, metrics only,
                             NoDimensionRollup with explicit metric_declarations
```
