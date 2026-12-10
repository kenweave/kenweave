# Releasing Kenweave

The release moves from a tag of people-store to a branch of the kenweave repo,
then to Docker Hub, and for a final release to PyPI. A release candidate goes to
Docker Hub only.

There are two artifacts for each version. The image of the store is
`kenweave/kenweave:<version>` on Docker Hub. The package is `kenweave` on PyPI.
The Compose file of a release pins the image by the tag and the digest of the push
(the version rule of the home repo: an image of a third party is pinned by tag and
digest). The digest exists only after the push, so the Compose file of the release
branch is written in two runs: first with the version, then with the digest.

The first release candidate is version 0.1.0-rc1, from the tag v0.38.0 of
people-store. Its tag in kenweave is v0.1.0-rc1.

## The steps

1. **The export.** First run the export of the tag of people-store with the
   version and `--test`, and without `--push`:

   ```
   scripts/export-kenweave.sh <tag> <version> --test
   ```

   The option `--test` runs the test suite of the exported tree after the five
   checks, as the CI of kenweave does. It starts a throwaway Postgres 18
   container and removes it afterwards. It needs docker, and a `pg_dump` and a
   `psql` of major version 18 on the PATH. If a test fails, fix the cause in
   people-store, make a new tag, and run the export again. When the run passes,
   run the export again with `--push`:

   ```
   scripts/export-kenweave.sh <tag> <version> --push
   ```

   The export opens the release branch `release/v<version>` in the kenweave repo
   and the pull request. The Compose file of the branch holds the image
   `kenweave/kenweave:<version>`.

2. **The image.** Run the workflow `image` on the release branch, and approve the
   run (the environment `dockerhub`). The build pushes
   `kenweave/kenweave:<version>` to Docker Hub. Copy the digest of the manifest
   list from the job summary.

3. **The digest.** Run the export with `--digest` and `--push` on the same branch:

   ```
   scripts/export-kenweave.sh --digest sha256:<digest> --branch release/v<version> --push
   ```

   The export writes `kenweave/kenweave:<version>@sha256:<digest>` into
   docker-compose.install.yml of the branch, makes one commit with a DCO sign-off,
   and pushes the commit.

4. **The merge.** Wait for the green checks of the pull request. Merge the pull
   request after the OK of the maintainer.

5. **The tag.** Tag the merge commit `v<version>`, and push the tag. The tag
   starts the workflow `publish` (the upload to PyPI, the environment `pypi`).
   For a release candidate, reject the approval of the publish run: the release
   candidate goes to Docker Hub, not to PyPI.

6. **The release.** The tag made a draft release with the files (the workflow
   `publish` of the kenweave repo). Check that the draft holds the five files
   (`install.sh`, `docker-compose.install.yml`, the wheel, the sdist and
   `SHA256SUMS`):

   ```
   gh release view v<version> --repo kenweave/kenweave
   ```

   Write the notes to a file before the command. The notes list the changes for a
   user. Each breaking change comes first, under the heading "Breaking changes".
   Add the notes to the draft, and publish it:

   ```
   gh release edit v<version> --repo kenweave/kenweave --notes-file <file> --draft=false
   ```

   The workflow already marks a release candidate as a prerelease.

7. **The check.** On a clean machine, pull the image with the digest, and run the
   install of the tag:

   ```
   docker pull kenweave/kenweave:<version>@sha256:<digest>
   KENWEAVE_TAG=v<version> bash install.sh
   ```

   The `install.sh` is the file of the tag (step 2 of the guide). The install must
   end with the health check and the printed next steps.
