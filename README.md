# **virt-install-cloud-init**

Python tools to **create, deploy, and remove cloud-init-enabled virtual
machines** using `virt-install` and the libvirt Python bindings.

Version 2.0.0 was tested end to end on **Ubuntu 26.04 LTS** (Python 3.14,
libvirt 12.0, `virt-install` 5.1). The CI workflow runs the unit tests on Ubuntu
22.04 and 24.04. Other Debian-based systems with Python 3.10 or later and a
working libvirt setup should work but are untested.

---

## **Requirements**

```bash
sudo apt update
sudo apt install libvirt-daemon-system libvirt-clients qemu-kvm qemu-utils \
    virtinst python3-libvirt pipx
```

For non-root usage, add your user to the `libvirt` and `kvm` groups:

```bash
sudo usermod -aG libvirt,kvm $USER
```

The tools need the system Python 3 (3.10 or later) with the libvirt bindings
(`python3-libvirt`) and `python3-gi`, which comes with `virtinst`. They use
only the standard library beyond that. When you deploy to a remote hypervisor
with `LIBVIRT_DEFAULT_URI`, the remote host only needs libvirt.

---

## **Installation**

From a checkout of this repository:

```bash
make install
```

This runs `pipx install --python /usr/bin/python3 --system-site-packages .`,
which puts `launch-vm`, `remove-vm`, `list-vm-ips`, `diagnose-vm-network` and
`gen-passwd-hash` in `~/.local/bin`. The two options matter: the libvirt and
`gi` bindings are not on PyPI, so the environment must use the system
interpreter and see its packages.

After pulling changes, run `make install` again. After a distribution
upgrade that changes the Python version (for example 3.12 to 3.14), the
installed environment no longer starts; run `pipx reinstall-all`. `make
uninstall` removes the commands.

To run the tools without installing them, use the wrappers in `bin/`, for
example `bin/launch-vm`.

---

## **Configuration**

The configuration lives in `~/.config/virt-install-cloud-init/` (or
`$XDG_CONFIG_HOME/virt-install-cloud-init/`):

```bash
mkdir -p ~/.config/virt-install-cloud-init
cp examples/launch-vm.ini examples/cloud-config.yml ~/.config/virt-install-cloud-init/
```

- **`launch-vm.ini`** sets the network, DNS domain, CPUs, memory, storage
  pool, how long to wait for cloud-init (`wait_minutes`) and which cloud-config
  to use. Every setting is optional; see `examples/launch-vm.ini` for the
  defaults. Unknown settings are an error, so typos do not go unnoticed.
- **`cloud-config.yml`** is the cloud-init user-data: the default user,
  password and SSH key.

`LAUNCH_VM_INI` and `CLOUD_CONFIG` point the tools at other files:

```bash
LAUNCH_VM_INI=~/lab/launch-vm.ini CLOUD_CONFIG=~/lab/cloud-config.yml \
    launch-vm -d ubuntu24.04 -n test-vm
```

### **Generate a password hash**

Create a SHA-512 hash for the `passwd:` field in `cloud-config.yml`:

```bash
gen-passwd-hash                                   # prompts twice, prints a YAML line
echo 'secret' | gen-passwd-hash --stdin --raw     # first line of stdin, hash only
gen-passwd-hash --password 'secret'               # visible in ps and shell history
```

The output without `--raw` is a ready-to-paste line: `passwd: "$6$..."`.

### **Distributions**

The available distributions are listed in
[`cloudvm/distributions.ini`](cloudvm/distributions.ini), which ships with the
package. To add one, or to change one (for example to use a local mirror), add
a section to your `launch-vm.ini`:

```ini
[fedora42]
url = https://example.org/Fedora-Cloud-Base-42.qcow2
os_variant = fedora41
```

Only `url` is required. `os_variant` defaults to the section name, `source`
(the base volume name) to `source-<name>.img`, and `console` to
`pty,target_type=virtio`. Run `osinfo-query os` for valid `os_variant` values.

---

## **Storage Pool Setup**

The tools store base images and cloned VMs in a libvirt storage pool
(`vm-pool` by default). Create it if it does not exist:

```bash
virsh pool-define-as vm-pool dir - - - - "/var/lib/libvirt/images/vms"
virsh pool-build vm-pool
virsh pool-start vm-pool
virsh pool-autostart vm-pool
```

---

## **Creating a Virtual Machine**

```bash
launch-vm -d ubuntu24.04 -n my-ubuntu-vm -c 2 -m 2048 -s 32 -a 50 -N isolated
```

- **`-d ubuntu24.04`** → Distribution, a section of `distributions.ini` or
  `launch-vm.ini`
- **`-n my-ubuntu-vm`** → VM name. It is also the hostname, so use lower-case
  letters, digits and `-`
- **`-c 2`** → CPUs
- **`-m 2048`** → Memory (MB)
- **`-s 32`** → Root disk size (GB). Without it the disk is as small as the
  cloud image (often 2-4 GB), which may be too small for the package upgrade
  that cloud-init runs
- **`-a 50`** → Additional data disk size (GB)
- **`-N isolated`** → Secondary NIC attached to libvirt network `isolated`
- **`-f`** → Force a fresh download of the base image even if it already exists
- **`-r`** → Recreate: destroy an existing VM of the same name and its
  volumes, then rebuild
- **`-S`** → Leave the VM shut off when cloud-init has finished

Run `launch-vm -h` for the full list with the current defaults. Every command
takes `-h` for help and `-v` for its version.

### **What happens during a run**

`virt-install` boots the VM with a cloud-init ISO attached and waits for the
`power_state` section of `cloud-config.yml` to power the VM off. It then
restarts the VM without the ISO, so the VM is left **running** after one
reboot. With `-S` the VM is left **shut off** instead; start it with
`virsh start <name>`.

If the VM does not power off within `wait_minutes`, the run fails. Keep the
`power_state` section in any custom cloud-config.

Every check that can fail (arguments, configuration, the storage pool, an
existing VM) runs before anything is created. A failed or interrupted image
upload deletes the partial base volume, and runs that need the same missing
image take turns importing it.

### **Deploying to a Remote Hypervisor**

The tools use the system libvirt instance (`qemu:///system`) unless
`LIBVIRT_DEFAULT_URI` says otherwise:

```bash
export LIBVIRT_DEFAULT_URI="qemu+ssh://user@hypervisor/system"
```

---

## **Removing a Virtual Machine**

```bash
remove-vm -d <VM_NAME>
```

Stops and undefines the VM and deletes the disk volumes that belong to a
storage pool. Disks outside a pool are left in place and listed.

---

## **Deleting a Base Image**

```bash
virsh vol-delete --pool vm-pool --vol source-ubuntu24.04.img
```

The next VM deployment will download a fresh image.

---

## **Inspecting VMs**

### **List running VMs and their IP addresses**

```bash
list-vm-ips
```

Prints a table of VMs that are not shut off, with their state, hostname
(`<name>.<domain>`), and DHCP-leased IP address on the primary network. Leases
are matched by MAC address, so an old lease of a removed VM with the same name
is never shown. VMs without a lease yet show `pending`.

### **Diagnose networking for a VM**

```bash
diagnose-vm-network <vm-name> [vm-name ...]
```

Shows, per VM, how libvirt can discover its networking: domain state, whether
the QEMU guest agent responds, its interfaces, the addresses known from DHCP
leases and from the guest agent, and matching DHCP leases on the primary
network.

---

## **Local VM Name Resolution**

To resolve VM hostnames locally:

1. Install `libnss-libvirt`:

   ```bash
   sudo apt install libnss-libvirt
   ```

2. Edit `/etc/nsswitch.conf`, adding `libvirt libvirt_guest` to the `hosts`
   line:

   ```txt
   hosts: files libvirt libvirt_guest dns
   ```

Now you can SSH to VMs using their hostname.

---

## **Upgrading from 1.x**

Version 2.0.0 replaced the Bash scripts with Python and changed the
configuration. Nothing from 1.x is read any more:

- The commands lost their `.sh` suffix and are installed with `make install`.
  Their options are unchanged.
- `launch-vm.ini` moved to `~/.config/virt-install-cloud-init/` and uses INI
  sections: a `[launch]` section with lower-case keys (`VMEM` became `memory`,
  `VMPOOL` became `pool`). `LVTEMPLATES` is gone.
- `cloud-config.yml` moved to the same directory.
- The per-distribution files in `templates/` are replaced by
  `distributions.ini`; add your own distributions to `launch-vm.ini`.
- `-h` prints help and exits 0; invalid options exit 2. `remove-vm` exits 1
  when the VM does not exist.
- `wget` and `flock` are no longer needed; `python3-libvirt` is. `PYTHON` and
  `VIRT_INSTALL_PYTHON` are no longer read.

---

## **Development**

```bash
make check               # lint, type check, then tests with coverage
make test                # tests only
make integration         # build, log in to, check and remove a real VM
make integration-clean   # remove cloudvm-it-* VMs left by an aborted run
make format              # apply the formatter and safe lint fixes
```

`make check` needs these tools:

- `python3-pytest` and `python3-coverage` from apt;
- [`ruff`](https://docs.astral.sh/ruff/), at the version pinned by
  `required-version` in `pyproject.toml`;
- `pipx`, which runs [basedpyright](https://docs.basedpyright.com/) for type
  checking.

The unit tests run against libvirt's in-memory test driver
(`tests/data/testnode.xml`) and never touch the host's VMs or storage.
Warnings count as failures, and coverage below 90% (branches included) fails
the run.

`make integration` creates a VM named `cloudvm-it-*` on `qemu:///system` (or
`LIBVIRT_DEFAULT_URI`). It generates an SSH key pair for the run and logs in
to the VM. From inside, it checks that cloud-init finished without errors and
set the hostname, user and key, that `runcmd` ran, and that the disks have the
requested sizes. It then removes the VM again, also when the test fails. It
uses your `launch-vm.ini` for the pool and network; `CLOUDVM_IT_DISTRO`
(default `ubuntu24.04`) picks the image.

CI (`.github/workflows/ci.yml`) runs the lint, type check and coverage steps
on Ubuntu 24.04 and 26.04. Dependabot keeps its commit-pinned actions
current.

---

## **Contributors**

Contributors to the previous shell-based version (1.x):

- **rotflol (Ronald Offerman)** – Testing and contributions.
- **Steve Arnold**
