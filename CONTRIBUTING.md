# Contributing to X-dex

Contributions are welcome. Here is how to get started.

## Dev Setup

```bash
git clone https://github.com/adrian-bnt/x-dex.git
cd x-dex
python -m venv venv
source venv/bin/activate  # or venv\Scripts\activate on Windows
pip install -r requirements.txt
pip install -e ".[dev,all]"
cp .env.example .env
# Configure at least one LLM provider in .env
```

## Running Tests

```bash
pytest tests/ -v
```

## Code Style

- Follow existing patterns in the codebase.
- Use type hints for function signatures (e.g. `def foo(bar: str) -> dict:`).
- Keep functions focused -- one responsibility per function.
- Use `httpx` for HTTP requests in new code (not `requests`).
- Print progress messages for any operation that takes more than a second.

## Adding a New LLM Provider

1. Add the provider name to the `SUPPORTED_PROVIDERS` set in `bookmarks_sync.py`.
2. In `init_llm()`, add an `elif` branch that initializes `_llm_client` for the new provider.
3. In `_call_llm()`, add an `elif` branch that calls the provider's API and returns the text response. The function receives a `system_prompt` and `user_content` string and must return the LLM's text output.
4. Add a default model name in the `defaults` dict inside `main()`.
5. Add a commented example block to `.env.example` showing the required env vars.
6. Test with `--limit 1` to verify the round trip works:
   ```bash
   python bookmarks_sync.py --import bookmarks.json --limit 1
   ```

## Submitting Changes

1. Fork the repo and create a feature branch.
2. Make your changes with clear, descriptive commit messages.
3. Verify tests pass and the import/query/dashboard/export pipeline works end-to-end.
4. Open a pull request describing what you changed and why.
