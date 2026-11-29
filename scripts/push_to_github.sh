#!/usr/bin/env bash
# Helper script to create a new GitHub repository and push this codebase.
# Usage:
#   ./scripts/push_to_github.sh <repo-name> [--private|--public]
# Defaults to a PRIVATE repository; pass --public only when you mean it.

set -euo pipefail

REPO_NAME="${1:-pdf-to-docx}"
BRANCH="$(git rev-parse --abbrev-ref HEAD)"
VISIBILITY="${2:---private}"  # publishing source is an explicit decision

if command -v gh >/dev/null 2>&1; then
    echo "Creating GitHub repository '${REPO_NAME}' (${VISIBILITY}) via GitHub CLI..."
    gh repo create "${REPO_NAME}" "${VISIBILITY}" --source=. --remote=origin --push
    echo "Done! Repository pushed to GitHub."
else
    echo "GitHub CLI ('gh') is not installed."
    echo "1. Create an empty repository named '${REPO_NAME}' at https://github.com/new"
    echo "2. Then run:"
    echo "   git remote add origin https://github.com/<your-username>/${REPO_NAME}.git"
    echo "   git push -u origin ${BRANCH}"
fi
