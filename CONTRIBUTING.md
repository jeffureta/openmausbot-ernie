# Contributing to `openmausbot-ernie`

Thank you for helping improve **Ernie**!

## Development Setup

1. Fork the repository and create a feature branch from `main`.
2. Create a virtual environment and install in editable mode:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e .
   ```
3. Run the unit test suite before opening a pull request:
   ```bash
   python3 -m unittest discover -s tests -v
   ```

## Guidelines

- **Preserve Strict Draft-First Guardrails:** Any financial or account-modifying operation must stage a `pending` draft and require explicit approval before executing.
- **Privacy & Secret Hygiene:** Never commit live Octopus API keys, account numbers (`A-XXXXXXXX`), MPAN/MPRN identifiers, home addresses, session cookies, or files under `data/`.
- **Keep Offline Mock Mode Working:** New CLI commands should support `--transport mock` and include unit tests under `tests/`.
- **Keep Pull Requests Focused:** Explain the problem, the user impact (especially for chatbot usability or electricity-savings insights), and how you tested your change.
