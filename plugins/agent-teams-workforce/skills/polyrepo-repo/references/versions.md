# Versions

The project's central version file is named in `.polyrepo/config.yaml` under
`versions_sync.spec_file` (in SkillSpoke, `repositories/versions/versions.yaml` in the control
repository). It holds every version rule and every compatibility constraint. A package it does
not list follows its ecosystem's default rule: the latest release, with no version written.

The `polyrepo` commands that read and write it:

| Command | What it does |
|---|---|
| `versions-list` | Prints the `entries` section and the Lambda runtime constraints as tables |
| `versions-resolve` | Looks up the latest releases and the AWS Lambda runtimes, proves which latest versions install together, writes the resolver columns, commits and pushes the file |
| `versions-sync` | Part A (tier 2): the exact copy `.skillspoke/versions.yaml` and the pre-commit `rev:` values, committed on the primary branch. Part B (tier 1): manifests, language version files, workflows, Taskfile `cdk` calls and regenerated lock files, on a `versions/<YYYY-MM-DD>` branch with one pull request per repository through `$ATW_PR_COMMAND` |
| `versions-update` | `versions-resolve`, then `versions-sync` |
| `versions-tools [--check]` | For every row with an `install` command: runs its `version_command`, compares the version it prints with the row's wanted version (`selected` for a `language` row, `latest` for any other) and, unless `--check`, runs `install`. A row whose `family` no fleet repository builds is skipped |

`versions-sync` takes `--check` (report only, exit 1 when anything is out of date), `--dry-run`
(print the planned changes), `--repo <name>` (one repository), and `--trailer` and `--pr-footer`
for the commit and pull request text. `create` runs it on every new repository.

The daily run is `ops/polyrepo-versions.sh` in the control repository, which its launchd job
`com.skillspoke.polyrepo-versions` starts: `versions-update`, then `versions-tools`.

`doctor` runs the `versions` check (see "Doctor check" below).

## File schema (`schema_version: 1`)

```yaml
schema_version: 1
defaults:            # one rule per ecosystem; every unlisted package follows it
  pypi: {kind: latest}
  npm: {kind: latest}
  ...
constraints:         # facts from outside that limit versions
  - id: aws-lambda-python
    description: ...
    source: [https://docs.aws.amazon.com/lambda/latest/dg/lambda-runtimes.html, ...]
    family: python   # Lambda runtime constraints only
    nag: enforce     # enforce | ignore (ignore needs reason)
    # written by versions-resolve:
    supported: [{id: python3.15, deprecation: ..., block_create: ..., block_update: ...}, ...]
    ga: python3.15
    selected: python3.14
    preview: []
    deprecated: [...]
    upcoming: [{name: Python 3.16, month: November 2027}]
    resolved_at: ...
entries:             # one row per thing whose rule is not the default
  - name: cdk-nag
    ecosystem: pypi
    kind: latest-major
    rule: ">=3,<4"
    reason: ...
    origin: owner     # owner | resolver
    description: ...
    # written by versions-resolve: latest, selected, syntax, resolved_at
  - name: maven
    ecosystem: tool
    lookup: https://...  # where the latest release is read, for a row no registry answers
    install: brew upgrade maven          # how this machine installs it; `{version}` is the wanted version
    version_command: mvn --version       # prints the installed version
    family: java                         # only a fleet repository of this family needs it
```

`lookup` names the release source of a row that no package registry answers (a `tool` or a
`language` row). `source_file` names a file whose content is the pinned version of a `pin` row.
`install`, `version_command` and `family` are read only by `versions-tools`; both commands run in
the user's login shell.

`ecosystem` is one of `pypi`, `npm`, `maven`, `nuget`, `rubygems`, `go-module`, `crates`,
`github-action`, `pre-commit-repo`, `tool`, `language`. `family` is one of `python`, `nodejs`,
`java`, `dotnet`, `ruby`, `os-only`.

| `kind` | Needs `rule` | Needs `reason` | Resolver behaviour |
|---|---|---|---|
| `latest` | no | no | Records `latest` and `selected` |
| `latest-major` | yes | yes | Newest release inside `rule` |
| `capped` | yes, or `constraint` | yes | Newest release below the cap; `origin: resolver` caps are recomputed and removed when no longer needed |
| `prerelease` | no | yes | Newest pre-release |
| `pin` | yes (or `source_file`) | yes | Never changes it; records `latest` |
| `own-library` | no | no | Never changes it; consumers keep `==0.*` |
| `managed-by` | `tool` names the fixing command | no | Runs that command in the sync pull request |

The loader (`versions_spec.py`) refuses a file that breaks any of these rules, with the row named.

## Confirmed syntax

Each item below was read from the tool's current documentation, or from the live service, before
any code used it.

### GitHub Actions language setup

- `actions/setup-python`: `python-version-file: .python-version`. The action fails when the
  file is missing; when `python-version` is also set, `python-version` wins, so the sync
  removes `python-version` when it adds `python-version-file`. Plain-file format: one version per
  line, `#` comments ignored.
- `actions/setup-node`: `node-version-file: .nvmrc`, relative to `GITHUB_WORKSPACE`. When
  `node-version` is also set, `node-version` wins, so the sync removes it. Plain-file format: the
  version spec, optionally `v`-prefixed; a bare major (`24`) is valid.
- `actions/setup-java` `java-version-file: .java-version` with `distribution: corretto`;
  `actions/setup-dotnet` `global-json-file: global.json`; `ruby/setup-ruby` reads `.ruby-version`
  when no `ruby-version` input is given; `actions/setup-go` `go-version-file: go.mod` (checked in
  the design).

### uv

- uv reads `.python-version` from the working directory and its parents up to the project root.
  Request order: `--python`, then `.python-version`, then `requires-python`. `uv python pin <v>`
  writes the file.
- A cap on a package goes in `[tool.uv] constraint-dependencies`, which constrains the package
  whether it is a direct or an indirect dependency.

### pre-commit

- `pre-commit autoupdate` moves each `rev:` to the latest tag on the hook repository's default
  branch. `--repo <url>` (repeatable) limits it to those repositories; `--freeze` writes commit
  hashes instead of tags, which the project does not use. The sync writes the tag the resolver
  selected, rather than running `autoupdate`, so every repository gets the same tag.

### npm

- The npm package `cdk` is a wrapper whose only dependency is `aws-cdk` at the same version
  (`cdk@2.1151.0` depends on `aws-cdk@2.1151.0`); `aws-cdk` provides the `cdk` binary. The
  project runs `npx aws-cdk@latest`.
- `npm install --package-lock-only` writes `package-lock.json` without installing; `overrides`
  caps a package that comes in indirectly.

### Ruby

- Gemfile requirements: `gem "name"` (no requirement), `">= 4.1.0", "< 4.2.0"`, and the
  pessimistic `"~> 3.0"` (at least 3.0, below 4.0).
- `bundle update --all` regenerates `Gemfile.lock`; `bundle update --bundler` (or
  `--bundler=<version>`) moves `BUNDLED WITH` to the installed (or named) Bundler.

### Rust

- `"*"` in `Cargo.toml` means `>=0.0.0`, and Cargo takes the highest version at lock time.
  crates.io rejects packages with `*` requirements, which is irrelevant to SkillSpoke because it
  publishes no crate. `cargo update` regenerates `Cargo.lock`.

### Go

- `go get -u ./...` moves every dependency of the module's packages to its newest minor or patch
  release (a new major is a different module path and is never picked up). `go mod tidy` then adds
  missing modules, removes unused ones and reconciles `go.sum`.

### Gradle

- Dependency locking: `./gradlew dependencies --write-locks` rewrites the lock state of every
  resolved configuration (it is not written when the build fails).
- Wrapper: `./gradlew :wrapper --gradle-version <version>`.

### .NET

- `dotnet restore --use-lock-file --force-evaluate` re-evaluates every dependency and rewrites
  `packages.lock.json` even when one exists.

### Release and registry endpoints (read live)

| Source | URL | Field read |
|---|---|---|
| PyPI | `https://pypi.org/pypi/<name>/json` | `info.version`; `releases` keys for all versions; `info.requires_dist` |
| npm | `npm view <pkg> dist-tags versions peerDependencies --json` | `dist-tags.latest` |
| Maven Central | `https://repo1.maven.org/maven2/<group path>/<artifact>/maven-metadata.xml` | `<release>` |
| NuGet | `https://api.nuget.org/v3-flatcontainer/<lowercase id>/index.json` | `versions` (last stable) |
| RubyGems | `https://rubygems.org/api/v1/versions/<gem>/latest.json` | `version` |
| Go module proxy | `https://proxy.golang.org/<module>/@latest` | `Version` |
| crates.io | `https://crates.io/api/v1/crates/<crate>` (send a User-Agent) | `crate.max_stable_version` |
| GitHub actions and hook repositories | `gh api repos/<owner>/<repo>/releases/latest`, `gh api repos/<owner>/<repo>/tags` | `tag_name`; tag names |
| Node.js | `https://nodejs.org/dist/index.json` | newest entry whose `lts` is not `false` |
| Python | `uv python list --only-downloads --output-format json` | newest stable CPython `version` |
| .NET | `https://builds.dotnet.microsoft.com/dotnet/release-metadata/releases-index.json` | per `channel-version`: `latest-sdk`, `support-phase` |
| Go | `https://go.dev/dl/?mode=json` | first entry with `stable: true`: `version` (`go1.27.5`) |
| Rust | `https://static.rust-lang.org/dist/channel-rust-stable.toml` | `[pkg.rust] version` (`1.100.1 (...)`) |
| AWS Lambda runtimes | `https://docs.aws.amazon.com/lambda/latest/dg/lambda-runtimes.html`, `https://docs.aws.amazon.com/lambda/latest/dg/runtime-support-policy.html` | the "Supported runtimes", "Supported OS-only runtimes", "New runtime releases" and "Deprecated runtimes" tables |

## Doctor check

`doctor` runs `versions-sync --check` as its `versions` check, which reports:

- a `.skillspoke/versions.yaml` that differs from the central file;
- a version expression in a repository that disagrees with the file;
- a Lambda runtime literal of any family outside `shared-cdk-lib`;
- a family whose `selected` trails its `ga`, as a notice;
- a central file whose `resolved_at` is more than 2 days old.

## The Lambda runtime check

`cdk-nag`'s own latest-runtime rules (`AwsSolutions-L1`, `Serverless-LambdaLatestVersion`) call a
preview runtime "latest" and flag the runtime CDK chooses for its own custom-resource handlers.
They are replaced by one check that reads `.skillspoke/versions.yaml`: every function runtime
and every layer's compatible runtime must be its family's `selected`, unless the family's
`nag` is `ignore`.

- In the checker payload, `cdk-nag.json` lists the replaced rules under `replaced_rules`
  (rule id to replacing check, `aws-lambda-runtime`). `cdk_nag_synth.py` drops their findings and
  runs `lambda_runtime_check.py` on the synthesized templates instead, but only in a repository
  that has `.skillspoke/versions.yaml`; anywhere else cdk-nag's own rules stay in force.
- In `shared-cdk-lib`, `lambda_runtime(family)` returns the family's `selected` runtime, the
  SkillSpoke pack's `SkillSpoke-LambdaRuntime` rule is the same check, and `DEFAULT_RULE_PACKS`
  runs AWS's packs without the two replaced rules.
