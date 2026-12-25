# talos-k8s-cluster

Enterprise-structured GitOps monorepo for the **Talos + Argo CD + Longhorn (+ future Azure Arc)** Kubernetes cluster (`michael-homelab-kube-dc`).

## Directory Structure

```text
talos-k8s-cluster/
  talos/
    common/        # Talos Omni schematic (extensions) & shared worker kubelet mounts
    nodes/         # Per-node UserVolumeConfig disk definitions (matched by serial/WWID)
  bootstrap/
    argocd/        # Argo CD install kustomization & root App-of-Apps
  clusters/
    dev/           # Dev environment Argo CD Applications
  platform/
    longhorn/      # Longhorn namespace (PSS privileged), Helm values, StorageClasses
    azure-arc/     # Reserved for future Azure Arc integration (no Flux conflict!)
    monitoring/    # Reserved for Prometheus/Grafana
    ingress/       # Reserved for ingress controller
  apps/            # Application workloads
  docs/            # Runbooks (disk labeling, onboarding)
  .github/
    workflows/     # Reserved for CI validation (kubeconform / yamllint)
```

## Storage Tiers (Dev — Minimum 2 Replicas)

| StorageClass | Disk Tag | Replicas | Default | Nodes |
|---|---|---:|:---:|---|
| `longhorn-ssd` | `ssd` | `2` | Yes | `talos-exy-w81`, `talos-vbk-d1q`, `talos-eac-tmf` |
| `longhorn-nvme` | `nvme` | `2` | No | `talos-exy-w81`, `talos-vbk-d1q`, `talos-eac-tmf` |
| `longhorn-hdd` | `hdd` | `2` | No | `talos-exy-w81` (3× 1 TB HDDs; soft anti-affinity) |

## Azure Arc Notes (Future)
- Keep **Argo CD** as the single GitOps engine—do **not** enable Azure Arc Flux (`microsoft.flux`) on the same namespaces.
- Check Azure Arc's supported Kubernetes version matrix before onboarding (cluster is currently `v1.37.4`).
