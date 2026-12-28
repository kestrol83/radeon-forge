# RadeonForge — AMD GPU Auto-Overclocking Suite for Linux (CachyOS)

A native GTK4 / Libadwaita AMD Radeon Black & Red overclocking, undervolting, thermal telemetry, and driver inspection suite built for **CachyOS** and Linux, with first-class support for **RDNA 4 (RX 9070 / 9070 XT)** as well as **RDNA 2 / RDNA 3** `amdgpu` GPUs.

## Features

- **AMD Black & Red Native Linux UI**: Crisp GTK4 + Libadwaita dark interface with custom Cairo 60-second live temperature charts.
- **Automated Overclock, Undervolt & Efficiency Engine (`Auto Overclock`)**:
  - Five modes: **Full Auto Tune**, **Efficiency UV (Stock Perf, Lower Power)**, **Auto Undervolt**, **Auto Core OC**, and **Auto VRAM OC**.
  - **Efficiency UV** benchmarks true stock performance, finds your lowest stable undervolt, and steps the Power Limit down while maintaining stock performance (within your chosen tolerance) for significantly lower watts and temperatures.
  - Built-in headless **EGL / OpenGL ES 3.1 Compute Shader** stress & integrity runner (`native/gpu_stress`):
    - Heavy ALU compute pass (GFLOPS) for Core OC & Undervolt stability.
    - 128 MB ping-pong VRAM bandwidth & bit-exact checksum pass (GB/s) that catches **silent VRAM corruption** and **GDDR6 ECC/EDC throughput regression**.
  - **Multi-layer `amdgpu` Crash & Reset Protection**: Monitors `journalctl -k` for `GPU reset` / ring timeout / wedged events, checks `glGetGraphicsResetStatus()`, detects dispatch stalls (>1.5s), verifies OverDrive sysfs readback after every pass, immediately halts on any driver reset, waits for GPU recovery, and restores safe settings with safety backoff.
- **Custom Hardware Fan Curve Editor (`Fan Curve`)**:
  - Interactive draggable 5-point Hotspot °C vs. Fan % Cairo graph with live temperature/PWM crosshair marker and **Quiet / Balanced / Aggressive** presets.
  - Native RDNA 3 / RDNA 4 `gpu_od/fan_ctrl/` support: **Zero RPM Mode**, **Zero RPM Stop Temp**, **Minimum Fan PWM**, **Acoustic RPM Limit**, and one-click **Reset to VBIOS Auto**.
- **Manual Tuning**:
  - Core Clock Offset (`OD_SCLK_OFFSET` on RDNA 4, or Max `OD_SCLK` on RDNA 2/3).
  - Voltage Offset / Undervolt (`OD_VDDGFX_OFFSET`).
  - Power Limit (`power1_cap` in Watts and `%` vs default TDP).
  - Memory Frequency (`OD_MCLK` with live Effective MHz & Gbps calculation).
  - **Memory Timing Mode (`Default (Normal)` / `Fast Timing`)** Adrenalin-style toggle with live kernel sysfs capability probe. *(Note: Upstream Linux `amdgpu` does not yet expose VBIOS VRAM timing strap switching; RadeonForge detects this transparently and automatically enables the toggle if a future kernel exposes it.)*
  - AMDGPU Power Profile selector (`pp_power_profile_mode`).
  - Save / Load profiles + one-click CachyOS `systemd` boot service generator.
- **Live Thermal Telemetry**:
  - **GPU**: Edge, Hotspot (Junction), VRAM temperatures + clocks, voltage, PPT watts, fan RPM, VRAM usage.
  - **CPU**: AMD `k10temp` / `zenpower` / Intel `coretemp` (`Tctl`, `Tdie`, `Tccd`).
  - **Motherboard & System**: DMI board/BIOS identification, Chipset (`prom21_xhci`), Super-I/O (`nct6775` / `it87` / `asus-ec-sensors` / `gigabyte_wmi`), DDR5 DIMMs (`spd5118`), NVMe, LAN/Wi-Fi.
- **Linux AMD Driver & Firmware Inspector**:
  - Distro, Kernel, `amdgpu.ppfeaturemask` OverDrive status, Mesa, OpenGL renderer, Vulkan API / RADV version, installed Arch/CachyOS packages, active daemon conflict checks (`lactd`), and all GPU `fw_version/*` firmware modules.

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

## Notes for CachyOS & Linux

- **Single Password Prompt**: RadeonForge uses a persistent `pkexec` worker (`radeon_forge/root_worker.py`) restricted strictly to validated AMD GPU sysfs paths and hardware-clamped ranges, backed by a Polkit action policy so you authenticate once per session.
- **OverDrive Kernel Parameter**: OverDrive requires `amdgpu.ppfeaturemask=0xfff7ffff` (or `0xffffffff`) on your kernel command line. RadeonForge checks this automatically on startup.
- **Extra Motherboard VRM Sensors**: On ASRock/ASUS boards, loading the Nuvoton Super-I/O driver unlocks additional motherboard VRM and fan sensors:
  ```bash
  sudo modprobe nct6775
  ```
- **Running alongside LACT / CoreCtrl**: If `lactd` is active, disable overlapping clock/power overrides in LACT so the two tools don't overwrite each other's sysfs values.

## License

MIT License — see [LICENSE](LICENSE).
