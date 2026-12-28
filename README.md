<p align="center">
  <img src="assets/radeon-forge.svg" alt="RadeonForge Icon" width="96" />
</p>

<h1 align="center">RadeonForge</h1>

<p align="center">
  <strong>Automated AMD GPU Overclocking, Undervolting, Fan Curves &amp; Telemetry Suite for Linux (CachyOS)</strong>
</p>

<p align="center">
  <a href="https://github.com/kestrol83/radeon-forge/actions/workflows/security.yml">
    <img src="https://github.com/kestrol83/radeon-forge/actions/workflows/security.yml/badge.svg" alt="Security &amp; Antivirus Scan" />
  </a>
  <a href="https://github.com/kestrol83/radeon-forge/actions/workflows/release.yml">
    <img src="https://github.com/kestrol83/radeon-forge/actions/workflows/release.yml/badge.svg" alt="Build &amp; Release Linux Packages" />
  </a>
  <a href="https://github.com/kestrol83/radeon-forge/releases/latest">
    <img src="https://img.shields.io/github/v/release/kestrol83/radeon-forge?color=ed1c24&amp;label=release" alt="Latest Release" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="MIT License" />
  </a>
</p>

A native GTK4 / Libadwaita AMD Black &amp; Red overclocking, undervolting, fan curve, thermal telemetry, and driver inspection suite built for **CachyOS** and Linux, with first-class support for **RDNA 4 (RX 9070 / 9070 XT)** as well as **RDNA 2 / RDNA 3** `amdgpu` GPUs.

---

## Screenshots

### Dashboard &amp; Live Thermal Telemetry
![Dashboard & Live Telemetry](docs/screenshots/dashboard.png)

### Safe One-Click Preset Profiles
![Safe One-Click Preset Profiles](docs/screenshots/presets.png)

### Manual Tuning (Core, Voltage, Memory &amp; Power Limit)
![Manual Tuning](docs/screenshots/tuning.png)

### Interactive Hardware Fan Curve Editor
![Fan Curve Editor](docs/screenshots/fan-curve.png)

### Automated GPU Tuning &amp; Efficiency UV
![Auto Tune](docs/screenshots/auto-tune.png)

### Linux AMD Driver &amp; Firmware Stack
![Linux Driver Info](docs/screenshots/drivers.png)

---

## Key Features

- **Safe One-Click Preset Profiles (`Preset Profiles`)**:
  - Community-researched daily profiles automatically scaled to your GPU's stock TDP and ranges: **Efficiency** (`-45 mV`, `-10% Power`, `-50 MHz Core`), **Safe Overclock** (`-40 mV`, `+10% Power`, `+100 MHz Core`), **Low Power** (`-50 mV`, `-20% Power`, `-150 MHz Core`), and **Stock Defaults**.
- **Automated GPU Tuning (`Auto Tune`)**:
  - Five modes: **Efficiency UV** (matches stock performance while undervolting and lowering Power Limit), **Undervolt**, **Full Tune**, **Core OC**, and **VRAM OC**.
  - Safe undervolt guardrails: fine **`-5 mV` steps**, hard-capped at **`-70 mV`**, with `+10 mV` daily-stability backoff.
  - Built-in headless **EGL / OpenGL ES 3.1 Compute Shader** stress &amp; VRAM integrity benchmarker (`native/gpu_stress`) that verifies bit-exact VRAM checksums and detects GDDR6 ECC slowdown.
  - **5-layer `amdgpu` crash protection**: live `journalctl -k` reset/timeout monitoring, `glGetGraphicsResetStatus()`, dispatch stall detection (>1.5s), strict buffer map checks, and post-pass OverDrive readback verification with instant rollback.
- **Interactive Hardware Fan Curve (`Fan Curve`)**:
  - Draggable 5-point Hotspot °C vs. Fan % curve with live temperature/PWM crosshair, **Quiet / Balanced / Aggressive** presets, **Zero RPM Mode**, **Stop Temp**, **Min Speed**, **Max Acoustic RPM**, and one-click **Reset Auto**.
- **Manual Tuning (`Manual Tuning`)**:
  - Core Clock Offset, Voltage Offset (Undervolt), Power Limit (Watts &amp; `%`), Memory Frequency (Base, Effective MHz &amp; Gbps), Adrenalin-style Memory Timing toggle (auto-probing Linux `amdgpu` sysfs), Power Profile selector, user profiles, and CachyOS `systemd` boot service generator.
- **System Telemetry &amp; Driver Stack**:
  - Live GPU (Edge, Hotspot, VRAM), CPU (`k10temp` / `zenpower` / `coretemp`), and Motherboard/Chipset/DDR5/NVMe temperatures + full Linux kernel, `ppfeaturemask`, Mesa, Vulkan/RADV, package, and GPU firmware inspection.

---

## Security, Transparency &amp; Antivirus Verification

RadeonForge is **100% open-source** and makes **zero network requests** at runtime. For complete peace of mind:

- **Automated ClamAV Antivirus &amp; Static Security Scans**: Every push, pull request, release, and weekly schedule runs [ClamAV](https://www.clamav.net/) antivirus scanning across the entire source tree, compiled `gpu_stress` binary, and all packaged installers, alongside a [Bandit](https://bandit.readthedocs.io/) Python security audit. View live public scan logs and SHA-256 hashes under [Actions → Security &amp; Antivirus Scan](https://github.com/kestrol83/radeon-forge/actions/workflows/security.yml).
- **Cryptographic Build Provenance**: Every release package is built directly on GitHub's clean CI runners (never uploaded pre-compiled from a private machine) and signed with **GitHub Artifact Attestations** (Sigstore). Verify any downloaded package with:
  ```bash
  gh attestation verify radeon-forge-*.pkg.tar.zst --owner kestrol83
  ```
- **SHA-256 Checksums &amp; VirusTotal**: Every release publishes `SHA256SUMS.txt` so you can verify downloads locally (`sha256sum -c SHA256SUMS.txt`) or check any hash across 60+ antivirus engines on [VirusTotal](https://www.virustotal.com/).
- **Strict Privilege Isolation**: Elevated writes go exclusively through a small, auditable Polkit helper ([root_worker.py](radeon_forge/root_worker.py)) that validates vendor `0x1002` (AMD) and strictly clamps values against hardware limits under `/sys/class/drm/card*/device/`.

---

## Installation

### CachyOS / Arch Linux (Recommended)

Download the `.pkg.tar.zst` package from the [Releases](https://github.com/kestrol83/radeon-forge/releases) page and install with `pacman`:

```bash
sudo pacman -U radeon-forge-*.pkg.tar.zst
```

Or build from the included `PKGBUILD`:

```bash
git clone https://github.com/kestrol83/radeon-forge.git
cd radeon-forge/packaging/arch
makepkg -si
```

### Debian / Ubuntu / Pop!_OS

Download the `.deb` package from [Releases](https://github.com/kestrol83/radeon-forge/releases):

```bash
sudo apt install ./radeon-forge_*.deb
```

### Fedora / Nobara / openSUSE

Download the `.rpm` package from [Releases](https://github.com/kestrol83/radeon-forge/releases):

```bash
sudo dnf install ./radeon-forge-*.rpm
```

### Run Directly From Source

```bash
git clone https://github.com/kestrol83/radeon-forge.git
cd radeon-forge
./run.sh
```

Or install system-wide via `make`:

```bash
make build
sudo make install
radeon-forge
```

---

## Notes for CachyOS &amp; Linux

- **OverDrive Kernel Parameter**: OverDrive requires `amdgpu.ppfeaturemask=0xfff7ffff` (or `0xffffffff`) on your kernel command line. RadeonForge checks this automatically on startup.
- **Extra Motherboard VRM Sensors**: On ASRock/ASUS boards, loading the Nuvoton Super-I/O driver unlocks additional motherboard VRM and fan sensors:
  ```bash
  sudo modprobe nct6775
  ```
- **Running alongside LACT / CoreCtrl**: If `lactd` is active, disable overlapping clock/power overrides in LACT so the two tools don't overwrite each other's sysfs values.

## License

MIT License — see [LICENSE](LICENSE).
