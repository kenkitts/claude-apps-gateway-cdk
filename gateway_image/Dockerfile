# Claude Apps Gateway container image. Build: 2026-07-03
#
# Per the deployment guide's "Container image" requirements:
#   - Must use the native `claude` binary (glibc build) — the gateway
#     requires runtime features unavailable when Claude Code runs under
#     Node.
#   - Needs a writable state directory (CLAUDE_CONFIG_DIR) since minimal
#     images have no writable home for the invoking user.
#   - Command is: claude gateway --config /etc/claude/gateway.yaml
#
# This build fetches the pinned release binary from Anthropic's official
# release bucket and verifies it against the GPG-signed manifest.json,
# exactly per "Binary integrity and code signing" in the Claude Code setup
# docs (https://code.claude.com/docs/en/setup#binary-integrity-and-code-signing).
# No pre-downloaded binary is required — this avoids committing a binary
# artifact to source control.
#
# To bump the pinned version, change CLAUDE_CODE_VERSION below. Must be
# >= 2.1.195 (the gateway subcommand's minimum version) and >= 2.1.89
# (the first release with a detached manifest signature).
#
# Bumped 2.1.195 -> 2.1.198 on 2026-07-02: the deployed gateway was
# rejecting claude-sonnet-5 with "not in the operator's model allowlist"
# despite auto_include_builtin_models: true and no restrictive
# managed.policies block. Root-caused via `curl https://claude-gateway
# .../ | grep -i version`, confirming the running gateway was still on
# 2.1.195 -- pinned before claude-sonnet-5's Bedrock release (confirmed
# via `aws bedrock list-foundation-models`: startOfLifeTime 2026-06-30).
# 2.1.195's builtin model catalog predates that release and has no
# mapping for it. 2.1.198 was confirmed to be a real released version
# two ways: it's what the CLI already installed on the operator's own
# machine reports via `/status`, and its manifest.json exists at the
# release bucket URL below (confirmed via a successful fetch, not
# guessed). NOT independently confirmed that 2.1.198's release notes
# specifically add claude-sonnet-5 to the builtin catalog -- if this
# version still doesn't resolve the model after redeploy, check the
# actual "What's New" changelog entries for whichever version does.

# ---------------------------------------------------------------------------
# Stage 1: fetch + verify the claude binary
# ---------------------------------------------------------------------------
FROM debian:bookworm-slim AS fetch

ARG CLAUDE_CODE_VERSION=2.1.198
ARG CLAUDE_CODE_PLATFORM=linux-x64
# Anthropic's release signing key fingerprint — verified against the value
# published in the Claude Code docs. If this ever fails to match, STOP and
# investigate before proceeding; do not bypass this check.
ARG EXPECTED_KEY_FINGERPRINT="31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE"

RUN apt-get update && \
    apt-get install -y --no-install-recommends curl gnupg ca-certificates && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /fetch

# 1. Import and verify the release signing key fingerprint.
RUN curl -fsSL https://downloads.claude.ai/keys/claude-code.asc | gpg --import && \
    FINGERPRINT=$(gpg --fingerprint security@anthropic.com | tr -d ' \n' | grep -o '[0-9A-F]\{40\}') && \
    if [ "$FINGERPRINT" != "$EXPECTED_KEY_FINGERPRINT" ]; then \
        echo "FATAL: signing key fingerprint mismatch. Got: $FINGERPRINT Expected: $EXPECTED_KEY_FINGERPRINT" >&2; \
        exit 1; \
    fi

# 2. Download the manifest and its detached signature for the pinned version.
RUN REPO=https://downloads.claude.ai/claude-code-releases && \
    curl -fsSLO "$REPO/${CLAUDE_CODE_VERSION}/manifest.json" && \
    curl -fsSLO "$REPO/${CLAUDE_CODE_VERSION}/manifest.json.sig"

# 3. Verify the manifest signature. Fails the build if verification fails.
RUN gpg --verify manifest.json.sig manifest.json

# 4. Extract the expected checksum and binary filename for our platform
#    from the verified manifest, download the binary, and verify its
#    checksum matches. Confirmed manifest.json schema (2026-07-01):
#    { "platforms": { "linux-x64": { "binary": "claude", "checksum": "...", "size": N } } }
#    — there is no "url" field; the download path is constructed from the
#    release base path + platform + the "binary" filename.
RUN apt-get update && apt-get install -y --no-install-recommends jq && rm -rf /var/lib/apt/lists/* && \
    EXPECTED_SUM=$(jq -r ".platforms[\"${CLAUDE_CODE_PLATFORM}\"].checksum" manifest.json) && \
    BINARY_FILENAME=$(jq -r ".platforms[\"${CLAUDE_CODE_PLATFORM}\"].binary" manifest.json) && \
    if [ "$EXPECTED_SUM" = "null" ] || [ -z "$EXPECTED_SUM" ]; then \
        echo "FATAL: no checksum found for platform ${CLAUDE_CODE_PLATFORM} in manifest.json" >&2; \
        exit 1; \
    fi && \
    if [ "$BINARY_FILENAME" = "null" ] || [ -z "$BINARY_FILENAME" ]; then \
        echo "FATAL: no binary filename found for platform ${CLAUDE_CODE_PLATFORM} in manifest.json" >&2; \
        exit 1; \
    fi && \
    BINARY_URL="https://downloads.claude.ai/claude-code-releases/${CLAUDE_CODE_VERSION}/${CLAUDE_CODE_PLATFORM}/${BINARY_FILENAME}" && \
    curl -fsSLo claude "$BINARY_URL" && \
    ACTUAL_SUM=$(sha256sum claude | awk '{print $1}') && \
    if [ "$ACTUAL_SUM" != "$EXPECTED_SUM" ]; then \
        echo "FATAL: checksum mismatch for claude binary. Got: $ACTUAL_SUM Expected: $EXPECTED_SUM" >&2; \
        echo "This means either the download was corrupted/tampered, or the" >&2; \
        echo "BINARY_URL construction (${BINARY_URL}) does not match how" >&2; \
        echo "Anthropic actually serves this release. Investigate before retrying." >&2; \
        exit 1; \
    fi && \
    chmod +x claude

# ---------------------------------------------------------------------------
# Stage 2: runtime image
# ---------------------------------------------------------------------------
FROM debian:bookworm-slim

RUN apt-get update && \
    apt-get install -y --no-install-recommends ca-certificates && \
    rm -rf /var/lib/apt/lists/*

# Writable state directory — the gateway can run as any user, but this
# image has no writable home by default.
ENV CLAUDE_CONFIG_DIR=/tmp/.claude
RUN mkdir -p /tmp/.claude && chmod 1777 /tmp/.claude

# Verified binary from the fetch stage — no manual download step needed.
COPY --from=fetch /fetch/claude /usr/local/bin/claude
RUN chmod +x /usr/local/bin/claude

# --- Baked-in config (decision #8) ---------------------------------------
COPY gateway.yaml /etc/claude/gateway.yaml

# --- Entrypoint wrapper: assembles GATEWAY_POSTGRES_URL, then execs -------
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

EXPOSE 8080

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
