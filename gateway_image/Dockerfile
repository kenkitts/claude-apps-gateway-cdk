# Claude Apps Gateway container image.
#
# Per the deployment guide's "Container image" requirements:
#   - Must use the native `claude` binary (glibc build) — the gateway
#     requires runtime features unavailable when Claude Code runs under
#     Node.
#   - Needs a writable state directory (CLAUDE_CONFIG_DIR) since minimal
#     images have no writable home for the invoking user.
#   - Command is: claude gateway --config /etc/claude/gateway.yaml
#
# This build resolves the latest released version at build time by fetching
# https://downloads.claude.ai/claude-code-releases/latest (returns a bare
# version string, e.g. "2.1.198"), then downloads and verifies the binary
# against the GPG-signed manifest.json, exactly per "Binary integrity and
# code signing" in the Claude Code setup docs
# (https://code.claude.com/docs/en/setup#binary-integrity-and-code-signing).
#
# Pass --build-arg CLAUDE_CODE_VERSION=x.y.z to pin to a specific release
# (e.g. for a rollback). Must be >= 2.1.195 (gateway subcommand minimum)
# and >= 2.1.89 (first release with a detached manifest signature).

# ---------------------------------------------------------------------------
# Stage 1: fetch + verify the claude binary
# ---------------------------------------------------------------------------
FROM debian:bookworm-slim AS fetch

# Leave empty to resolve latest at build time; override to pin a release.
ARG CLAUDE_CODE_VERSION=
ARG CLAUDE_CODE_PLATFORM=linux-x64
# Anthropic's release signing key fingerprint — verified against the value
# published in the Claude Code docs. If this ever fails to match, STOP and
# investigate before proceeding; do not bypass this check.
ARG EXPECTED_KEY_FINGERPRINT="31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE"

RUN apt-get update && \
    apt-get install -y --no-install-recommends curl gnupg ca-certificates jq && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /fetch

# 1. Import and verify the release signing key fingerprint.
RUN curl -fsSL https://downloads.claude.ai/keys/claude-code.asc | gpg --import && \
    FINGERPRINT=$(gpg --fingerprint security@anthropic.com | tr -d ' \n' | grep -o '[0-9A-F]\{40\}') && \
    if [ "$FINGERPRINT" != "$EXPECTED_KEY_FINGERPRINT" ]; then \
        echo "FATAL: signing key fingerprint mismatch. Got: $FINGERPRINT Expected: $EXPECTED_KEY_FINGERPRINT" >&2; \
        exit 1; \
    fi

# 2. Resolve the version: use the build arg if provided, otherwise fetch latest.
RUN REPO=https://downloads.claude.ai/claude-code-releases && \
    if [ -n "${CLAUDE_CODE_VERSION}" ]; then \
        VERSION="${CLAUDE_CODE_VERSION}"; \
        echo "Using pinned version: ${VERSION}"; \
    else \
        VERSION=$(curl -fsSL "$REPO/latest"); \
        if [ -z "$VERSION" ] || ! echo "$VERSION" | grep -qE '^[0-9]+\.[0-9]+\.[0-9]+'; then \
            echo "FATAL: could not resolve latest version (got: '$VERSION')" >&2; \
            exit 1; \
        fi; \
        echo "Resolved latest version: ${VERSION}"; \
    fi && \
    echo "$VERSION" > /fetch/version.txt && \
    curl -fsSLO "$REPO/${VERSION}/manifest.json" && \
    curl -fsSLO "$REPO/${VERSION}/manifest.json.sig"

# 3. Verify the manifest signature. Fails the build if verification fails.
RUN gpg --verify manifest.json.sig manifest.json

# 4. Extract the expected checksum and binary filename for our platform
#    from the verified manifest, download the binary, and verify its
#    checksum matches. Confirmed manifest.json schema:
#    { "platforms": { "linux-x64": { "binary": "claude", "checksum": "...", "size": N } } }
#    — there is no "url" field; the download path is constructed from the
#    release base path + platform + the "binary" filename.
RUN VERSION=$(cat /fetch/version.txt) && \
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
    BINARY_URL="https://downloads.claude.ai/claude-code-releases/${VERSION}/${CLAUDE_CODE_PLATFORM}/${BINARY_FILENAME}" && \
    echo "Downloading claude ${VERSION} from ${BINARY_URL}" && \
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
