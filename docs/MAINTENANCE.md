# Maintaining the external review repository

Open Chamber has one production codebase and a public technical review snapshot. Preserve relative paths, data contracts, and the test suite across both. The public repository has its own Git history. Keep review configuration, examples, and fixture redactions as explicit differences.

## Refresh the public snapshot

1. Select the reviewed production revision and export its tracked tree with `git archive` to an empty staging directory. Apply the review configuration and material exclusions again. Use the published snapshot as the comparison base and explain intentional diffs in the refresh commit.
2. Verify the complete staging tree for credentials, connection identifiers, personal data, internal references, source-material rights, and unexpected binary files. Verify fixture provenance. Confirm the local database guard, disabled operational workflows, inert scheduler configuration and Vercel Git settings before committing.
3. Build the frontend and run the offline tests from the staging tree, including database reconstruction and the read-boundary checks. Transfer the reviewed file changes to a branch based on the public `main` and review the diff before integration. Keep future refresh commits in the public history.
4. Transfer the vetted tree only. Keep private refs, PR metadata, manifests, receipts, raw Actions logs and settings outside the public repository. Keep both remotes free of automation that can write into the other.

## Bring an external change into production review

1. Review the public PR diff against its public base and confirm the contributor's [permission](../CONTRIBUTING.md) covers the exact revision. Record the public PR and SHA in the integration review.
2. Export a patch from the public review branch with `git diff --binary BASE HEAD -- <reviewed-paths>`. Review the whole patch, including new files, tooling, workflows, and binaries. Run `git apply --stat PATCH` and `git apply --check PATCH` on an isolated branch from private `main`. Apply the approved patch there. A Git patch can be applied across unrelated histories.
3. If the check fails, compare the public base, the proposed result, and the current private version for each affected file. Port the intent manually when review settings or production contracts differ. Leave the private configuration in force and add a focused regression test.
4. Run the relevant local tests and standard CI on a private PR. Review database contracts, publication safety and operational changes independently. Obtain separate approval for production integration and deployment.
