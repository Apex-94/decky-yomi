# Contributing to Decky Yomi

Thank you for helping improve Decky Yomi!

## Development Setup

1. Clone the repository and install Node dependencies:
   ```bash
   npm install
   ```
2. Build the frontend bundle:
   ```bash
   npm run build
   ```

## Verification Checks

Before opening a pull request, run all unit tests:

1. **Python unit tests**:
   ```bash
   PYTHONPATH="tests:$HOME/homebrew/settings/decky-yomi/py_modules" /usr/bin/python3 -m unittest discover -s tests -q
   ```
2. **TypeScript typecheck**:
   ```bash
   npx tsc --noEmit
   ```

## Guidelines

- Keep `defaults/config.json` free of any API keys or secret fields.
- Never commit `secrets.json`, `.test_data/`, or `__pycache__/`.
- Preserve Japanese script + furigana formatting conventions (no romaji) in AI explanation prompts and outputs.
- See [ARCHITECTURE.md](ARCHITECTURE.md) for an overview of the frontend, Decky backend, and isolated OCR/dictionary worker.

## AI Usage Policy

When using AI tools (including LLMs like ChatGPT, Claude, Copilot, etc.) to contribute to Decky Yomi:

- Please disclose AI usage to reduce maintainer fatigue.
- You are responsible for all AI-generated issues or PRs you submit.
- Low-quality or unreviewed AI content will be closed immediately.

We encourage the use of AI tools to assist with development, but all contributions must be thoroughly reviewed and tested by the contributor before submission. AI-generated code should be understood, validated, and adapted to meet Decky Yomi's standards.
