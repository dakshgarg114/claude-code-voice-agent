# Turning on CI

`ci.yml` is the GitHub Actions workflow for this repo: the light tests (`tests/run_ci.py`), lint and syntax
checks on a `macos-14` (Apple silicon) runner. It lives here because the GitHub token used for the first
push lacked the `workflow` scope, and GitHub refuses workflow files without it. To turn it on:

```bash
gh auth refresh -s workflow
mkdir -p .github/workflows && git mv docs/ci/ci.yml .github/workflows/ci.yml
git commit -m "Turn on CI" && git push
```
