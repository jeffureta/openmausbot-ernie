# Security Policy for `openmausbot-ernie`

## Reporting a Vulnerability

If you discover a security vulnerability, credential leak vector, or guardrail bypass in `openmausbot-ernie`, please report it privately rather than opening a public GitHub issue:

- Use **GitHub Security Advisories** ("Report a vulnerability" under the repository's **Security** tab), or contact the repository maintainer directly.
- Include reproduction steps, affected modules, and any suggested mitigation.

## Credential & Data Handling

- Live Octopus Energy credentials and session caches are stored locally in `./data/config.json` (`0600` permissions) and ignored by `.gitignore`.
- Never include live API keys, passwords, account numbers, MPAN/MPRN values, or personal addresses in issues, pull requests, logs, or screenshots.
- All account-modifying operations enforce Strict Draft-First Guardrails and require explicit user approval before execution.
