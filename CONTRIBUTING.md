# Contributing to Kenweave

Thank you for your help. This file tells you how to report a bug, ask for a feature and send a change.

## Report a bug or ask for a feature

Open an issue and select a template. Do not report a security problem in an issue. Read [SECURITY.md](SECURITY.md) for the private report form.

## Send a change

1. Open an issue first for a large change, so we can agree on the design before you write the code.
2. Fork the repo and make a branch.
3. Make the change, with a test for it.
4. Sign off each commit (see "The sign-off" below).
5. Open a pull request.

A pull request merges only when the checks are green and a maintainer approves it.

## The sign-off

This repo uses the [Developer Certificate of Origin](https://developercertificate.org/) (DCO). The DCO is a short statement: you wrote the change, or you have the right to send it under the license of the project. There is no contributor license agreement.

Sign off each commit with `git commit -s`. Git adds a line at the end of the commit message:

```text
Signed-off-by: Your Name <you@example.com>
```

Use your real name and the e-mail address of the commit author. The check `dco` fails when a commit has no sign-off with that address. If you forgot the sign-off, run `git rebase --signoff main` and push again.

## The license of a change

The code of this repo is under the Apache-2.0 license. A change that you send comes under the same license. The [licensing page](https://kenweave.com/licensing.html) explains the free core and the paid version.

## Where the code comes from

The maintainers develop the store in another repo and export each release to this repo. When we accept your pull request, a maintainer applies the change there too, so the next release keeps it.
