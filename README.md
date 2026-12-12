# winlab

Reproducible, debloated Windows 11 VM lab CLI and one-click desktop launcher for developers on **Linux x86_64 (KVM)** and **macOS Apple Silicon (HVF)**.

`winlab` automates a clean, read-only Windows 11 baseline (UEFI + TPM 2.0 via `swtpm`), layers fast Copy-on-Write (`qcow2`) overlays on top for both persistent development sessions and disposable clean-room release verification, and wraps QEMU + FreeRDP 3 into a zero-friction desktop workflow.

## Why winlab

- **Dual-host, single CLI**:
  - **Linux x86_64 (`KVM`)**: `q35` + Secure Boot OVMF + `swtpm` TPM 2.0 + single-socket `-cpu host` + SATA AHCI + `e1000e`.
  - **macOS Apple Silicon (`HVF`)**: `virt,highmem=on` + EDK2 ARM64 + NVMe + `virtio-net-pci` + `ramfb` (omits `tpm-tis-device` due to upstream macOS HVF 16 KiB page alignment limits and automatically applies Windows Setup `LabConfig` bypass in `Autounattend.xml`).
- **Immutable baseline + instant CoW overlays**:
  - `baseline.qcow2` is sealed read-only (`0444`) and SHA-256 verified against `manifest.json`.
  - **Release mode (`--mode release`)**: boots a fresh ephemeral overlay, runs PowerShell or elevated Session 1 GUI verification scripts, collects logs/artifacts, shuts down cleanly, and deletes the overlay.
  - **Dev mode (`--mode dev`)**: reuses a persistent overlay (`work/dev/dev.qcow2`) for interactive testing; `winlab reset-dev` resets it to baseline in one second.
- **Instant desktop launcher UI (`winlab ui`) & one-click GUI (`winlab gui`)**:
  - `winlab ui` opens a lightweight native launcher window (Tkinter / Tk 9, auto EN/ZH) in under 200ms with live boot stages, progress bar, timer, Dev / Clean Snapshot switcher, LabShare opener, dev-overlay reset, graceful cancel/shutdown, and collapsible diagnostic logs (`Copy Diagnostics`).
  - Boots Windows headless, attaches via FreeRDP 3 (`sdl-freerdp` / `xfreerdp`) using `/from-stdin:force` (never leaks passwords in `ps`), with automatic Linux Wayland -> X11 -> `xfreerdp` -> no-sound fallback and redacted `viewer.log` diagnostics.
  - Closing the RDP window gracefully shuts down Windows and releases all host RAM and locks.
- **Surgical Windows 11 debloat (`--debloat`)**:
  - Removes consumer bloatware Appx packages, OneDrive, Copilot/Widgets, telemetry tasks, and unnecessary background services while keeping **Windows Defender real-time protection**, **OpenSSH Server**, **Remote Desktop**, and **input methods** intact.
- **External disk friendly**:
  - Point `--root` (or `WINLAB_ROOT`) at any external SSD or build volume—nothing is forced onto your internal disk.
- **Strict host hygiene**:
  - Single-VM host lock (`--host-lock` / `WINLAB_HOST_LOCK`), live memory-budget check, and PID/start-time + TCP port verified teardown.
  - Zero third-party Python dependencies (pure Python 3.10+ stdlib).

## Prerequisites

You need QEMU, `swtpm`, `freerdp` (FreeRDP 3 `sdl-freerdp` or `xfreerdp`), `xorriso` (`libisoburn`), `openssh`, and `zstd`.

### Nix (recommended on NixOS or nix-darwin)

Run directly with zero manual dependency setup:

```bash
nix run github:keithxc/winlab -- doctor
```

Or add `github:keithxc/winlab` to your flake inputs (`inputs.nixpkgs.follows = "nixpkgs"`).

### Manual install (Linux / macOS)

```bash
pip install .
winlab doctor
```

On macOS without Nix, install `qemu`, `swtpm`, `freerdp`, `xorriso`, and `zstd` via Homebrew. On Linux, install `qemu-system-x86`, `ovmf`, `swtpm`, `freerdp3`, `xorriso`, and `zstd` from your distribution packages.

## Quick Start (Unattended Windows 11 ISO Install)

> `winlab` never bundles or redistributes Windows ISOs or keys. Download an official Microsoft Windows 11 ISO yourself (x64 for Linux KVM, or ARM64 for macOS Apple Silicon).

### 1. Pick a storage root (e.g. an external SSD on macOS)

```bash
export WINLAB_ROOT="/Volumes/ExternalSSD/winlab/windows-arm64"   # or ~/.local/share/winlab/windows-x86_64
winlab doctor
```

### 2. Fetch official signed Fedora `virtio-win.iso` drivers

```bash
winlab fetch-virtio
```

### 3. Run unattended install, debloat, and seal read-only baseline

Set a local VM login password via an environment variable (never passed on the command line):

```bash
read -rsp "Local Windows VM password: " WINLAB_PASSWORD && echo
export WINLAB_PASSWORD

winlab install-iso \
  --win-iso /path/to/Win11_25H2_English_Arm64.iso \
  --user tmp \
  --debloat
```

Defaults:
- `--user tmp` (local Windows administrator username)
- `--hostname WIN11-ARM64` on Apple Silicon / ARM64, or `WIN11-X64` on Linux x86_64 (override with `--hostname`)
- `--edition "Windows 11 Pro"` (or `--image-index N` to pick a specific WIM index)
- `--ui-lang en-US` (set `--ui-lang zh-TW`, `zh-CN`, `ja-JP`, etc. for localized ISOs)

Optional flags:
- `--enable-xiaohe` (configures `en-US` + `zh-Hans-CN` Microsoft Pinyin Xiaohe double pinyin IME)
- `--display cocoa` (macOS) or `--display vnc` to watch installation progress
- `--extra-pubkey ~/.ssh/id_ed25519.pub` to authorize additional SSH public keys
- `--cpus 6 --memory-mib 8192 --disk-gib 96`

Once Windows Setup finishes (~15–25 minutes), `winlab` automatically installs OpenSSH Server (key-only), enables RDP, runs surgical debloat, refreshes Defender signatures, shuts Windows down cleanly, compacts `baseline.qcow2`, marks it read-only (`0444`), and writes `sources/baseline/manifest.json`.

### 4. Launch the desktop UI or one-click GUI

```bash
winlab ui                  # Instant native launcher UI (pick mode, view logs, start)
winlab ui --auto-start     # Open launcher UI and start booting immediately
winlab gui                 # Headless-start direct RDP launcher (no control window)
```

- Default mode is `--mode dev` (persistent overlay); switch to `--mode release` (or toggle in `winlab ui`) for a disposable clean-room desktop session.
- Optional `--lang auto|en|zh` (or `WINLAB_UI_LANG`) sets the launcher UI language.
- Use `winlab reset-dev` (or **Reset Dev** in `winlab ui`) to wipe `work/dev/` and return to the clean baseline.
- Drop files into `<WINLAB_ROOT>/shared` (or `--shared-dir /path`) and open **Desktop -> LabShare** inside Windows.
- Per-run viewer output is written (with passwords redacted) to `<WINLAB_ROOT>/evidence/<run>/viewer.log`.

## Headless Automation & CI Verification

### Run PowerShell in a disposable clean-room overlay (`--net restricted` by default)

```bash
winlab run --mode release --net restricted \
  --upload ./dist/MyApp-Setup.exe:C:/LabIn/MyApp-Setup.exe \
  --download C:/LabOut/report.json:./report.json \
  -- 'Get-MpComputerStatus | Select-Object RealTimeProtectionEnabled, AntivirusSignatureVersion'
```

### Run an elevated GUI test script in Windows interactive Session 1

```bash
winlab exec-session1 --mode release --script ./verify-gui.ps1 --timeout 300
```

### Maintain the sealed baseline (update Defender signatures or re-run debloat)

```bash
winlab maintain --debloat --reset-dev
```

## Storage Layout

```text
<WINLAB_ROOT>/
  sources/
    iso/
      virtio-win.iso           # Official Fedora VirtIO drivers (x64 + ARM64)
    keys/
      lab_ed25519(.pub)        # Dedicated SSH keypair (0600)
      rdp-password             # Local-only RDP password (0600, never logged)
    baseline/
      baseline.qcow2           # Sealed read-only golden disk (0444)
      vars.fd                  # Sealed UEFI NVRAM (0444)
      tpm/                     # Sealed swtpm TPM 2.0 state
      manifest.json            # Integrity metadata, Windows build, Defender sig
  work/
    dev/                       # Persistent CoW overlay for interactive dev
    runs/                      # Ephemeral overlays (auto-deleted on teardown)
  shared/                      # Mounted into Windows as \\tsclient\LabShare
  evidence/                    # Per-session JSON records, logs, and latest.json
```

## Security & Isolation Notes

- QEMU port forwards (`ssh`, `rdp`, `vnc`) bind strictly to `127.0.0.1`.
- `--mode release` defaults to `--net restricted` (QEMU SLIRP `restrict=on`, zero outbound internet access).
- OpenSSH inside the guest is locked to key-based authentication (`PasswordAuthentication no`).
- FreeRDP receives the local password over stdin (`/from-stdin:force`) rather than command-line arguments.
- `winlab` never modifies your host firewall, never requires `sudo` or `libvirtd`, and verifies that both `qemu-system-*` and `swtpm` have exited and released all ports before returning.

## Development & Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
