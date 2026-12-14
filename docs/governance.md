# Production review and repository administration

Use a pull request against `production`. The [agent instructions](../AGENTS.md) describe how to survey public sources, document uncertainty, request an owner decision and hand off a change. The [workflow](../.github/workflows/catalog-check.yml) runs the [five catalog checks](../scripts/catalog/README.md) on pull requests and pushes to production. A failed provider request belongs in the source review, outside the required CI jobs.

## Who reviews what

| Change | Required review under the production policy |
| --- | --- |
| A survey or edition that follows approved policy | Pass all five checks on an up-to-date branch and resolve discussions. No routine approval count. Squash auto-merge is available once enabled. |
| Agent rules, CI, scripts, schemas, reference cases, shared policy, canonical registry, release files or V2 baseline | Obtain approval from an eligible [code owner](../.github/CODEOWNERS) other than the author. New commits dismiss stale approvals. |
| A change of source authority, rights, access, distribution terms or vertical reference policy | Get the responsible steward's decision. Record the safe outcome in `policy/` or `registry/` in a reviewed PR before depending on it in a survey. |
| Publication | The release owner verifies coverage, permissions, sample reads, exceptions and rollback before tagging. The review rule covers release files. It does not authorize creating a tag or releasing a dataset. |

GitHub enforces file patterns. A change in meaning inside a routine record still requires judgment. Agents must escalate such changes even when CI passes. Avoid a second copy of a private decision in the public repository.

## Install or verify

The [ruleset definition](../.github/rulesets/protect-production.json) is the desired configuration. GitHub applies it only after an administrator installs it. Check the live [repository rules](https://github.com/Town-of-Provincetown/data-catalog/rules) or run the verifier. A checked-in JSON file alone has no enforcement effect.

Use a trusted checkout of `production` with Python 3 and GitHub CLI authenticated for this repository. The default command is read-only. The second command requires repository administration write access.

```sh
python3 scripts/github/configure.py
python3 scripts/github/configure.py --apply
```

The installer checks the default branch, GitHub's CODEOWNERS diagnostics and all five successful GitHub Actions checks on the current production revision. It creates the missing **Protect production** ruleset with no bypass actors and verifies which rules apply. It leaves unrelated protections alone and stops short of replacing a differing ruleset of the same name.

The ruleset follows the default branch. It requires pull requests, resolved threads, code owner review where applicable, up-to-date checks from GitHub Actions and linear history. It blocks deletion and force pushes. The command separately enables auto-merge, squash-only merges, merged branch cleanup, secret scanning and push protection. A nonzero exit means at least one check could not be verified. Verify the results again after resolving account or organization restrictions. Never give a pull request or a CI job an administrator token.

Keep the five job names stable. When changing a required job, run the replacement alongside it on production first, verify the replacement and update the live requirement before retiring the old name. Coordinate default branch renames with the workflow branch filters and issue links.
