# Contributing to Synapse

Thanks for your interest in Synapse! This guide explains how to propose changes.

By participating, you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Before you start

- **Bugs:** search [existing issues](../../issues) first, then open a bug report using the template.
- **Features:** open a feature request and describe the problem before the solution. Larger changes
  should be discussed in an issue before any code is written.
- **Security issues:** never open a public issue. Follow [SECURITY.md](SECURITY.md).

## Development workflow

1. Fork the repository and create a branch from `main` for your feature or fix:
   ```sh
   git switch -c feat/short-description
   ```
   Branch prefixes: `feat/`, `fix/`, `docs/`, `test/`, `refactor/`, `chore/`, `ci/`.
2. Make your changes in small, focused commits (see [Commit messages](#commit-messages)).
3. Add or update tests. **Every change ships with tests**, and CI must pass.
4. Push your branch and open a pull request against `main` using the PR template.
5. Address review comments. PRs are merged with a merge commit once CI is green and all
   conversations are resolved.

Set up the project as described in the [README](README.md#getting-started), then run the same checks
as CI before you push. The integration tests start their own throwaway Postgres and Redis containers
with Testcontainers, so Docker must be running (the dev stack from the README is not needed):

```sh
# API (in apps/api)
uv run ruff check . && uv run ruff format --check .
uv run mypy && uv run lint-imports
uv run pytest --cov=synapse          # plain `uv run pytest` skips coverage
uv run pytest -m "not integration"   # without Docker: skips the Postgres and Redis tests

# Web (in the repository root)
npm run lint && npm run typecheck && npm test && npm run build
```

## Commit messages

Synapse uses [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/). Every commit on a
branch is kept in history, so every commit message matters.

```
<type>(<optional scope>): <summary in the imperative, lower case, no period>

<optional body: what and why, wrapped at 72 characters>

<optional footer: BREAKING CHANGE: ..., Closes #123>
```

| Type       | Use for                                             |
| ---------- | --------------------------------------------------- |
| `feat`     | A new user-facing feature                           |
| `fix`      | A bug fix                                           |
| `docs`     | Documentation only                                  |
| `test`     | Adding or fixing tests                              |
| `refactor` | Code change that neither fixes a bug nor adds a feature |
| `perf`     | Performance improvement                             |
| `build`    | Build system or dependencies                        |
| `ci`       | CI configuration                                    |
| `chore`    | Maintenance that doesn't touch source or tests      |

Examples:

```
feat(map): stream prerequisite nodes over server-sent events
fix(mastery): keep state at learning when a check is skipped
docs: add self-hosting guide
```

## Code standards

- **Python:** formatted and linted with Ruff, type-checked with mypy.
- **TypeScript:** ESLint and Prettier, strict TypeScript.
- **Line endings:** LF everywhere (enforced by `.gitattributes`).
- **Secrets:** never commit secrets. Use a local `.env` file; only `.env.example` is committed.
- **Deterministic core:** graph checks (cycles, learning-path ordering), mastery scoring and review
  scheduling are plain, tested code. Language models generate content and grade individual answers;
  they never decide state directly.

## License

By contributing, you agree that your contributions are licensed under the
[GNU Affero General Public License v3.0](LICENSE).
