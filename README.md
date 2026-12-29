# secure-cicd-lab

A secure CI/CD pipeline for a small containerized app. It runs for free on a single PC: GitHub Actions for CI, GHCR for images, and Argo CD on a local kind cluster for GitOps delivery.

## TL;DR

- **What it does:** every merge to `main` is checked for secrets, tested, built, scanned with Trivy, pushed to GHCR, **signed with cosign (keyless)**, and deployed to kind by Argo CD. No `kubectl` deploy commands, and no credentials stored anywhere.
- **Supply chain:** every GitHub Action is pinned to a full commit SHA, the base image is pinned by digest, and Dependabot proposes updates with a 7-day cooldown. These choices respond directly to the [March 2026 trivy-action tag hijack](https://github.com/aquasecurity/trivy/security/advisories/GHSA-69fq-xp46-6x23).
- **Least privilege:** the workflow starts with `permissions: {}`. The Trivy job gets the image file only (no checkout, no write token). Only the push job can write packages, and only the render job can write to Git.
- **GitOps:** `main` holds the Kustomize source and is protected (PR plus 4 required checks, no bypass). CI renders the final YAML to an `env/kind` branch, and Argo CD pulls from that branch. GitHub never connects to the cluster.
- **Hardened runtime:** non-root UID 10001, no pip in the image, read-only root filesystem, all Linux capabilities dropped, and a namespace that enforces Pod Security `restricted`.
- **Verifiable:** `cosign verify` proves an image was built by `ci.yml` on `main`, and a signed CycloneDX SBOM is attached to every image.

![All 6 CI jobs green on main](docs/img/00-pipeline-green.png)

## Architecture

```mermaid
flowchart LR
  dev[Developer PR] -->|pre-commit gitleaks| main[(main<br/>protected)]
  main --> ci

  subgraph ci[GitHub Actions: ci.yml]
    direction LR
    gl[gitleaks] --> build
    test[pytest] --> build
    build[build image.tar] --> scan[Trivy scan<br/>+ SBOM]
    scan --> push[push to GHCR<br/>cosign sign + attest]
    push --> render[render manifests]
  end

  push --> ghcr[(GHCR<br/>public image)]
  render --> env[(env/kind<br/>rendered YAML)]

  subgraph pc[My PC: kind cluster cicd-lab]
    argo[Argo CD] --> app[secure-app namespace<br/>web x2]
  end

  env -. pull every ~3 min .-> argo
  ghcr -. image pull .-> app
```

## Pipeline

| Job | Runs on | Permissions | What it does |
|---|---|---|---|
| `gitleaks` | PR + main | `contents: read`, `pull-requests: read` | Scans the full Git history for secrets |
| `test` | PR + main | `contents: read` | `pytest`; any `DeprecationWarning` fails the run |
| `build` | PR + main | `contents: read` | Builds the image once, saves it as `image.tar` |
| `scan` | PR + main | `contents: read`, **no checkout** | Trivy: fails on fixable HIGH/CRITICAL; generates a CycloneDX SBOM |
| `push` | main only | `packages: write`, `id-token: write` | Pushes the scanned tarball, signs the **digest** with cosign keyless, attaches the SBOM attestation |
| `render` | main only | `contents: write` | `kubectl kustomize` with the new tag, commits `manifests.yaml` to `env/kind` |

Images are tagged with the full commit SHA only, never `latest`, so a tag always refers to the same image.

## Security decisions

| Decision | Why |
|---|---|
| Actions pinned to commit SHAs (`uses: x@<sha> # vX`) | Tags can be moved to point at other code; on March 19, 2026, 75 trivy-action tags were rewritten to point at a credential stealer. A full SHA can't change. |
| Trivy binary version pinned (`version: v0.77.0`) | That same attack also shipped a malicious Trivy binary release, so pinning only the action isn't enough. |
| Scan job has no checkout and only `contents: read` | If the scanner were ever compromised, the job it runs in has no source code and no write token to steal. |
| Build once → scan → push the same tarball | The image in GHCR is byte-for-byte the image Trivy scanned. |
| `GITHUB_TOKEN` only, no personal access tokens | Scoped to this repo, expires when the job ends. `docker login --password-stdin` and `trap ... EXIT` logout. |
| `persist-credentials: false` on every read-only checkout | Keeps the token out of `.git/config`, where later steps could read it. |
| Keyless cosign signing via GitHub OIDC | No signing key exists, so there's nothing to leak. Signatures are recorded in the public Rekor transparency log. |
| Dependabot with `cooldown: 7 days` | Freshly poisoned releases are usually caught within days; a delay means they're never proposed. |
| Base image pinned by digest | `python:3.13-slim` gets rebuilt; the digest doesn't change. Dependabot updates it. |
| pip and ensurepip removed from the runtime image | Trivy found 5 HIGH CVEs in libraries bundled inside pip. The app never uses pip at runtime, so removing it fixed all five and leaves an attacker inside the container nothing to install tools with. |
| `main` ruleset: PR + `gitleaks`/`test`/`build`/`scan`, linear history, no force push, empty bypass list | Every change is reviewed and checked, even the owner's. |
| Rendered manifests on `env/kind` (no force push, no deletion) | Keeps `main` fully protected with zero stored credentials. `git log env/kind` is the complete deployment history. |
| Argo CD `AppProject` limited to one repo and one namespace | Even a malicious manifest couldn't create cluster-wide resources, apart from the namespace itself. |
| Pod Security `restricted` on the namespace | Kubernetes refuses root, privileged or capability-holding pods. |
| GHCR package public, Argo CD reads a public repo | No pull secret in the cluster, and no kubeconfig in CI. |
| Local gitleaks pre-commit hook + GitHub push protection | Secrets are blocked on the PC and again on the server. |

## Repo layout

```
.github/workflows/ci.yml   CI pipeline (6 jobs)
.github/dependabot.yml     Actions, Docker and pip updates, 7-day cooldown
.githooks/pre-commit       gitleaks on staged changes (core.hooksPath)
app/                       FastAPI app (/ and /healthz)
tests/                     pytest
Dockerfile                 multi-stage, digest-pinned, non-root, no pip
deploy/                    Kustomize source (namespace, deployment, service);
                           newTag here is not what's deployed, CI sets it on env/kind
argocd/                    AppProject + Application (bootstrap, applied once)
```

Branch `env/kind` contains only `manifests.yaml`, written by CI.

## Run it locally

Prerequisites: Docker Desktop, kind, kubectl, Helm, GitHub CLI, gitleaks, cosign.

```powershell
git clone https://github.com/pimartinatto/secure-cicd-lab.git
cd secure-cicd-lab
git config core.hooksPath .githooks          # enable the gitleaks pre-commit hook

kind create cluster --name cicd-lab
helm repo add argo https://argoproj.github.io/argo-helm
helm install argocd argo/argo-cd -n argocd --create-namespace `
  --version 10.20.14 --set dex.enabled=false --set notifications.enabled=false --wait

kubectl apply -f argocd\project.yaml -f argocd\app.yaml
kubectl -n argocd get applications -w        # wait for Synced / Healthy

kubectl -n secure-app port-forward svc/web 8080:80
Invoke-RestMethod http://localhost:8080/     # message + version (commit SHA)
```

If you fork the repo, update `repoURL` in `argocd/*.yaml` and the image name in `deploy/kustomization.yaml` and the Dockerfile `LABEL`.

## Verify an image

```powershell
$IMG = "ghcr.io/pimartinatto/secure-cicd-lab:<commit-sha>"
$ID  = "https://github.com/pimartinatto/secure-cicd-lab/.github/workflows/ci.yml@refs/heads/main"
$ISS = "https://token.actions.githubusercontent.com"

cosign verify $IMG --certificate-identity $ID --certificate-oidc-issuer $ISS
cosign verify-attestation $IMG --type cyclonedx --certificate-identity $ID --certificate-oidc-issuer $ISS
```

A signature produced from any other branch, fork or workflow fails verification.

## Things I learned along the way

- **The security gate worked on day one.** Trivy blocked the first image over 5 HIGH CVEs. The cause was libraries bundled inside pip, not my app's dependencies. The fix was to remove pip, not to add exceptions to an ignore list.
- **A workflow input can turn into shell code.** An unreplaced `<TRIVY_VERSION>` placeholder broke the install with a shell syntax error. It was a harmless reminder of how script injection works.
- **Sign the digest, and choose it explicitly.** `RepoDigests[0]` returned the local image name, not the GHCR one, so cosign tried Docker Hub. The fix selects the `ghcr.io/...@sha256:` entry and fails loudly if it's missing.
- **Protected `main` vs. a bot that commits.** A PR from `GITHUB_TOKEN` doesn't trigger workflows, so its required checks never run. Rendering to a separate branch solved this without a GitHub App key.

## Screenshots

**Argo CD: the app synced from `env/kind`, healthy, 2 pods**

![Argo CD application tree](docs/img/03-argocd-app-tree.png)

**gitleaks pre-commit hook blocking a (fake) token**

![gitleaks blocking a commit](docs/img/01-gitleaks-precommit-block.png)

**Branch ruleset: a direct push to `main` is rejected, even from the repo owner**

![direct push to main rejected](docs/img/10-main-direct-push-rejected.png)

**Trivy gate: the first image was blocked by 5 HIGH CVEs in libraries bundled inside pip** (CI log excerpt)

<details>
<summary>Show the Trivy output</summary>

```
Python (python-pkg)
===================
Total: 5 (HIGH: 5, CRITICAL: 0)

Library     Vulnerability        Severity  Installed  Fixed
msgpack     CVE-2026-114613      HIGH      1.1.2      1.2.3
msgpack     GHSA-6v7p-g79w-8964  HIGH      1.1.2      1.2.1
setuptools  CVE-2025-47273       HIGH      70.3.0     78.1.1
urllib3     CVE-2026-97687       HIGH      2.7.0      2.8.0
urllib3     CVE-2026-97689       HIGH      2.7.0      2.8.0

Error: Process completed with exit code 1.
```

</details>

**The fix: pip is gone from the runtime image**

![pip removed](docs/img/02-pip-removed-from-image.png)

**GitOps: CI renders the manifest to `env/kind`, and Argo CD and the cluster run that exact tag**

![env/kind rendered manifest](docs/img/04-env-kind-rendered-manifest.png)
![Argo CD revision matches the cluster](docs/img/05-argocd-revision-matches-cluster.png)

**cosign: signature and SBOM attestation verify, and a different identity is rejected**

![cosign verify](docs/img/06-cosign-verify.png)
![cosign verify-attestation](docs/img/07-cosign-verify-attestation.png)
![wrong identity rejected](docs/img/08-cosign-wrong-identity-rejected.png)

**The signed v3 image running on kind**

![app v3 running](docs/img/09-app-v3-running.png)

## Possible next steps

- Enforce signatures in the cluster (Kyverno or Sigstore policy-controller) so unsigned images are refused.
- Upload Trivy results as SARIF to GitHub code scanning.
- A `setup.ps1` script that creates the whole environment with one command.
- In a team setting: a GitHub App as the single bypass on `main`, instead of the separate `env/kind` branch.
