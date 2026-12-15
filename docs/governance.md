# Production review and repository administration

Use a pull request against `production`. The [agent instructions](../AGENTS.md) describe how to survey public sources, document uncertainty, request an owner decision and hand off a change. The [workflow](../.github/workflows/catalog-check.yml) runs the [five catalog checks](../scripts/catalog/README.md) on pull requests and pushes to production. A failed provider request belongs in the source review, outside the required CI jobs.

## Who reviews what

| Change | Required review under the production policy |
| --- | --- |
| Every pull request | Update from `production`, pass all five catalog checks, resolve discussions and satisfy any reviews GitHub requires. A reviewer request alone does not block a merge. |
| A change of source authority, rights, access, distribution terms or vertical reference policy | Get the responsible steward's decision. Record the safe outcome in `policy/` or `registry/` in a reviewed PR before depending on it in a survey. |
| Publication | The release owner verifies coverage, permissions, sample reads, exceptions and rollback before tagging. Merging a PR does not authorize creating a tag or releasing a dataset. |

Escalate changes in meaning even when CI passes. Keep private decisions out of the public repository.

## Verify repository settings

Check the live [repository rules](https://github.com/Town-of-Provincetown/data-catalog/rules) for enforced protections. The [previous ruleset](../.github/rulesets/protect-production.json) includes additional review requirements. The verifier compares GitHub with that configuration, so a mismatch alone does not block a PR.

Use a trusted checkout of `production` with Python 3 and GitHub CLI authenticated for this repository. The default command is read-only. The second command reinstates the previous ruleset and requires explicit administrator authorization.

```sh
python3 scripts/github/configure.py
python3 scripts/github/configure.py --apply
```

The installer checks the default branch, GitHub's CODEOWNERS diagnostics and all five successful GitHub Actions checks on the current production revision. It creates the missing **Protect production** ruleset with no bypass actors and verifies which rules apply. It leaves unrelated protections alone and stops short of replacing a differing ruleset of the same name.

The ruleset follows the default branch. It requires pull requests, resolved threads, code owner review where applicable, up-to-date checks from GitHub Actions and linear history. It blocks deletion and force pushes. The command separately enables auto-merge, squash-only merges, merged branch cleanup, secret scanning and push protection. A nonzero exit means at least one check could not be verified. Verify the results again after resolving account or organization restrictions. Never give a pull request or a CI job an administrator token.

Keep the five job names stable. When changing a required job, run the replacement alongside it on production first, verify the replacement and update the live requirement before retiring the old name. Coordinate default branch renames with the workflow branch filters and issue links.
