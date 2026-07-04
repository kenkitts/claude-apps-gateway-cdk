#!/bin/sh
# Entrypoint wrapper: assembles GATEWAY_POSTGRES_URL from the discrete
# PGHOST/PGPORT/PGDATABASE/PGUSER/PGPASSWORD/PGSSLMODE environment
# variables (the latter two injected from Secrets Manager by ECS; see
# stacks/gateway_stack.py) into the single postgres:// URL that
# gateway.yaml's ${GATEWAY_POSTGRES_URL} expansion expects.
#
# This avoids needing a custom resource / Lambda just to pre-compose a
# connection string in Secrets Manager (see database_stack.py docstring).
set -eu

: "${PGHOST:?PGHOST is required}"
: "${PGPORT:?PGPORT is required}"
: "${PGDATABASE:?PGDATABASE is required}"
: "${PGUSER:?PGUSER is required}"
: "${PGPASSWORD:?PGPASSWORD is required}"
: "${PGSSLMODE:=require}"

# URL-encode the password in case it contains characters that would break
# the URL (Secrets Manager-generated passwords can include such chars).
# Uses a minimal POSIX-compatible percent-encoding via awk since the base
# image may not have python/perl available.
encoded_password=$(printf '%s' "$PGPASSWORD" | awk '
  BEGIN {
    for (i = 0; i <= 255; i++) ord[sprintf("%c", i)] = i
  }
  {
    out = ""
    for (i = 1; i <= length($0); i++) {
      c = substr($0, i, 1)
      if (c ~ /[A-Za-z0-9.~_-]/) {
        out = out c
      } else {
        out = out sprintf("%%%02X", ord[c])
      }
    }
    print out
  }
')

export GATEWAY_POSTGRES_URL="postgres://${PGUSER}:${encoded_password}@${PGHOST}:${PGPORT}/${PGDATABASE}?sslmode=${PGSSLMODE}"

exec claude gateway --config /etc/claude/gateway.yaml
