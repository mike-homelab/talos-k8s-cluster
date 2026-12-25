# Node Labels & Annotations for Longhorn Disk Discovery

After applying the Talos schematic (`iscsi-tools`, `util-linux-tools`), `worker-longhorn-mounts.yaml`, and per-node `UserVolumeConfig` patches in Omni, run these commands so Longhorn registers each mounted disk with the right tier tag (`nvme`, `ssd`, `hdd`).

> Keep `talos-9zx-7s1` (control-plane) unlabelled so Longhorn does not schedule replicas on it.

## 1. Label the 3 worker nodes

```powershell
kubectl label node talos-exy-w81 node-role.kubernetes.io/worker=true node.longhorn.io/create-default-disk=config --overwrite
kubectl label node talos-vbk-d1q node-role.kubernetes.io/worker=true node.longhorn.io/create-default-disk=config --overwrite
kubectl label node talos-eac-tmf node-role.kubernetes.io/worker=true node.longhorn.io/create-default-disk=config --overwrite
```

## 2. Annotate each worker with its tagged disk config

### `talos-exy-w81` (`10.0.0.21`) — 1× NVMe, 2× SSD, 3× HDD
```powershell
kubectl annotate node talos-exy-w81 `
  'node.longhorn.io/default-disks-config=[{"path":"/var/mnt/nvme-0","allowScheduling":true,"tags":["nvme"]},{"path":"/var/mnt/ssd-0","allowScheduling":true,"tags":["ssd"]},{"path":"/var/mnt/ssd-1","allowScheduling":true,"tags":["ssd"]},{"path":"/var/mnt/hdd-0","allowScheduling":true,"tags":["hdd"]},{"path":"/var/mnt/hdd-1","allowScheduling":true,"tags":["hdd"]},{"path":"/var/mnt/hdd-2","allowScheduling":true,"tags":["hdd"]}]' `
  --overwrite
```

### `talos-vbk-d1q` (`10.0.0.22`) — 1× NVMe, 2× SSD
```powershell
kubectl annotate node talos-vbk-d1q `
  'node.longhorn.io/default-disks-config=[{"path":"/var/mnt/nvme-0","allowScheduling":true,"tags":["nvme"]},{"path":"/var/mnt/ssd-0","allowScheduling":true,"tags":["ssd"]},{"path":"/var/mnt/ssd-1","allowScheduling":true,"tags":["ssd"]}]' `
  --overwrite
```

### `talos-eac-tmf` (`10.0.0.40`) — 1× NVMe, 3× SSD
```powershell
kubectl annotate node talos-eac-tmf `
  'node.longhorn.io/default-disks-config=[{"path":"/var/mnt/nvme-0","allowScheduling":true,"tags":["nvme"]},{"path":"/var/mnt/ssd-0","allowScheduling":true,"tags":["ssd"]},{"path":"/var/mnt/ssd-1","allowScheduling":true,"tags":["ssd"]},{"path":"/var/mnt/ssd-2","allowScheduling":true,"tags":["ssd"]}]' `
  --overwrite
```
