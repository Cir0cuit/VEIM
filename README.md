<div align="center">

<img src="src/assets/branding/veim-128.png" width="96" alt="">

# VEIM

**Ventoy Easy ISO Manager**

Download, manage & update Linux, BSD, Windows and rescue-tool ISOs straight onto your [Ventoy](https://www.ventoy.net/)
USB drive, and keep every one of them up to date — all from one window.

![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey.svg)
![License](https://img.shields.io/badge/license-MIT-green.svg)
[![Latest release](https://img.shields.io/github/v/release/Cir0cuit/VEIM)](https://github.com/Cir0cuit/VEIM/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/Cir0cuit/VEIM/total)](https://github.com/Cir0cuit/VEIM/releases)

[**Download**](https://github.com/Cir0cuit/VEIM/releases/latest) · 100 distributions and tools · 580 editions

Project page: https://cir0cuit.dev/veim

![The library](docs/images/library.png)

</div>

---

## What VEIM does

**Builds your drive.** Browse a catalog of 100 distributions and tools — 580
editions between them, 165 for ARM64 — and download any of them straight onto the drive. No
download pages, no mirror lists, no copying files around afterwards.

**Keeps it current.** One click checks every ISO VEIM manages against the
project that publishes it, and **Update All** downloads every newer release
and swaps it in.

**Looks after what's there.** ISOs you copied onto the drive yourself can be
adopted and kept up to date too, and any ISO can be read back to see whether it
is still intact. The Ventoy boot menu gets readable names — `Linux Mint
Cinnamon 22.3` instead of `linuxmint-22.3-cinnamon-64bit.iso`.

> **VEIM needs a Ventoy drive.** Ventoy is a separate tool that you install
> onto the USB drive once, [from its own site](https://www.ventoy.net/);
> installing it erases the drive. VEIM manages the ISO files on that drive. It never
> formats, partitions or reflashes anything.

## Get VEIM

Pick the file for your system from the
[latest release](https://github.com/Cir0cuit/VEIM/releases/latest). Nothing
else is needed.

| | |
|---|---|
| **Windows** | `VEIM-x.y.z-windows-setup.exe` installs for your user only, so there is no administrator prompt. Prefer not to install? `VEIM-x.y.z-windows-portable.zip` runs from wherever you unpack it. |
| **macOS** | `VEIM-x.y.z-macos-arm64.dmg` for Apple Silicon, `-x86_64.dmg` for Intel. Needs macOS 14 or newer. Open it and drag VEIM to Applications. |
| **Linux** | `VEIM-x.y.z-x86_64.AppImage`, which needs glibc 2.35 (Ubuntu 22.04, Debian 12, Fedora 36, or newer), or `-aarch64.AppImage` for ARM64, which needs glibc 2.39 (Ubuntu 24.04, Debian 13, Fedora 40, or newer). Make it executable (`chmod +x`) once, then double-click. |

> **The macOS builds are not tested by hand.** The maintainer has no Mac. The
> automated tests run on macOS, and every build is opened there and used with a
> virtual drive before it is released. Issues that occur only on
> macOS stay open until somebody with a Mac fixes them, tests the fix and opens a
> pull request. [CONTRIBUTING.md](CONTRIBUTING.md#macos) says how.

<details>
<summary>Windows or macOS says the app is unidentified</summary>

Releases are not code-signed — a certificate costs a few hundred dollars a
year, and this is a free tool. Every release ships `SHA256SUMS.txt` if you want
to verify what you downloaded.

- **Windows** — SmartScreen shows "Windows protected your PC". Click **More
  info**, then **Run anyway**.
- **macOS 15 and newer** — open VEIM once and close the message. Then open
  **System Settings → Privacy & Security**, scroll down and click **Open
  Anyway**.
- **macOS 14** — right-click VEIM in Applications, choose **Open**, confirm.

Double-clicking works from then on.

</details>

### Updating VEIM

VEIM checks for a new release of itself when it starts. If there is one, it
asks once — **Download**, **Skip This Version**, or **Remind Me in a Week** —
and closing the dialog simply means not now. The drive picker also has a
**Check for VEIM Updates** button. **Download** fetches the file for your
system. Close VEIM, then:

- **Windows, installed** — run the new installer.
- **Windows, portable** — replace the files in VEIM's folder with those in the
  zip.
- **macOS** — open the disk image, drag VEIM to Applications and choose
  **Replace**.
- **Linux** — make the new AppImage executable and use it in place of the old
  one.

Settings and the ISOs on your drives stay as they are.

## Getting started

1. Open VEIM and plug in the Ventoy drive. It appears in the list by itself,
   marked **Ventoy**. Pick it, or **Browse Folder…** to it. A freshly made drive
   and one you have been using for years both work.
2. **Downloaded** shows what is on the drive. If there are ISOs you copied there
   yourself, an **Adopt ISOs** button offers to take over the ones VEIM
   recognises, so they can be checked and updated like the rest. Every image
   VEIM does not manage is listed under **Not managed by VEIM**: the ones it
   recognises can be adopted from their own row, the rest given a name in the
   boot menu, and any of them deleted. `Managed_ISOs/` keeps only what VEIM
   manages. An ISO VEIM recognises that you drop in there is adopted; anything
   else is moved to the root of the drive, where Ventoy still boots it, and a
   dialog lists what was adopted or moved and why.
3. **Browse Catalogs** — open the one for the computer you want to boot, find
   something, choose an edition, press **Download**.
   The ISO lands on the drive, ready to boot. Queue as many as you like.
4. Come back any time, press **Check All Updates**, then **Update All**.
5. **Eject** in the sidebar says when the drive can be unplugged.

That's the whole workflow. The rest of this page is detail.

## The catalog

<div align="center">

![The catalog](docs/images/catalog.png)

</div>

100 distributions and tools, 580 editions, in eleven categories: Beginner
Friendly, General Purpose, Rolling Release, Enthusiast, Gaming & Performance,
Media & Retro Gaming, Security & Privacy, Server & Enterprise, Rescue &
Diagnostics, Lightweight, and Windows.

- **x86-64 or ARM64.** An ISO starts only on computers with the processor it is
  for, so there are two catalogs: blue for PCs with Intel or AMD, orange for
  ARM64 computers. The page and its **Download** buttons have the same colour.
  VEIM opens with the one for the computer it runs on (x86-64 on a Mac). An
  ARM64 image is marked **(ARM64)** in the library and in the boot menu; it
  needs an ARM64 computer with UEFI firmware, which most single-board computers
  and Macs do not have.
- **Warnings.** Some images can erase a disk with little or no confirmation.
  A red triangle marks automated installers: VEIM asks before it downloads one,
  and its name in Ventoy's menu begins with `[AUTO INSTALLER - ERASES DISK]`. A
  yellow triangle marks a dangerous option that is easy to choose by mistake.
  Point at a triangle, or click it, to read what the image does.
- **Search** matches names, descriptions and edition names, in any order:
  `fedora kde`, `mint xfce`, `net install`. A row found by an edition's name has
  that edition selected. When only the other catalog has a match, it says so.
- **One row per project.** The editions are in a selector on the row —
  Ubuntu's flavors, Debian's live images, Proxmox's products — instead of
  cluttering the list. Fedora has so many that it gets four entries, split the
  way fedoraproject.org splits them: Editions, Atomic Desktops, Spins and Labs.
- **Click a row** to look up the selected edition's current version and size,
  and whether it fits on the drive.
- **Download** starts right there and shows progress on the row, so you can
  keep browsing and start the next one.
- **Windows** comes from Microsoft and nowhere else: Windows 11 and 10, Home to
  Enterprise, in 15 languages, for x86-64 and ARM64, and Windows Server. See
  [Windows 11 and 10](#windows-11-and-10).
- An edition that is already on the drive shows **Downloaded**; its updates
  come from its row in the library. One that is on the drive but not managed by
  VEIM shows **Adopt**. The **On this drive** filter lists both.

<!-- catalog:start -->

| Category | Distributions |
|---|---|
| **Beginner Friendly** | AnduinOS, ChromeOS Flex, elementary OS, FydeOS, Linux Lite, Linux Mint, Pop!_OS, TUXEDO OS, Ubuntu, Ubuntu LTS, Zorin OS |
| **General Purpose** | Debian, deepin, Fedora, Fedora Atomic Desktops, Fedora Labs, Fedora Spins, GhostBSD, KDE Neon, Mageia, MX Linux, openSUSE Leap, openSUSE Tumbleweed, Pardus, Solus, Ultramarine Linux, Vanilla OS |
| **Rolling Release** | Arch Linux, Artix Linux, Artix Linux (dinit, runit, s6), EndeavourOS, Manjaro, Omarchy |
| **Enthusiast** | Chimera Linux, Devuan, Gentoo, GNU Guix System, NixOS, Slackware, Void Linux |
| **Gaming & Performance** | Bazzite, CachyOS, Garuda Linux, Nobara Project, PikaOS, SteamOS Recovery |
| **Media & Retro Gaming** | Batocera.linux, LibreELEC |
| **Security & Privacy** | CAINE, HackerOS, Kali Linux, Parrot OS, PureOS, Qubes OS, Tails |
| **Server & Enterprise** | AlmaLinux OS, CentOS Stream, FreeBSD, IPFire, openEuler, openmediavault, OPNsense, Oracle Linux, Proxmox, Rocky Linux, Talos Linux, TrueNAS, Univention Corporate Server, XCP-ng |
| **Rescue & Diagnostics** | Clonezilla, Finnix, Foxclone, FreeDOS, GParted Live, Grml, Hiren's BootCD PE, hrmpf, MemTest86 (PassMark), Memtest86+, netboot.xyz, Rescuezilla, ShredOS, Super GRUB2 Disk, SystemRescue, UEFI Shell |
| **Lightweight** | Alpine Linux, antiX, BunsenLabs Linux, MiniOS, Puppy Linux, Q4OS, Slax, SparkyLinux, SparkyLinux Rolling, Tiny Core Linux |
| **Windows** | Windows 10, Windows 10 Enterprise, Windows 11, Windows 11 Enterprise, Windows Server |

<details>
<summary>Every edition, by entry</summary>

**Beginner Friendly**

- **AnduinOS** — LTS, Latest · also for ARM64
- **ChromeOS Flex** — Stable
- **elementary OS** — Standard 64-bit Edition · ARM64: Standard Edition
- **FydeOS** — Intel Modern (6th - 14th Gen), AMD Graphics & APUs, Intel Slim (Celeron & Pentium), Surface Go, Surface Go 2, Surface Go 3, Surface Go 4, Surface Pro 4, Surface Pro 5, Surface Pro 6, Surface Pro 7, Surface Pro 7+, Surface Pro 8
- **Linux Lite** — 64-bit (Xfce)
- **Linux Mint** — Cinnamon, MATE, Xfce, LMDE (Debian Edition)
- **Pop!_OS** — Standard (Intel / AMD), NVIDIA Edition · ARM64: Standard, NVIDIA Edition
- **TUXEDO OS** — Standard Edition (KDE Plasma)
- **Ubuntu** — Ubuntu Desktop, Ubuntu Server, Kubuntu, Xubuntu, Lubuntu, Ubuntu MATE, Ubuntu Budgie, Ubuntu Cinnamon, Ubuntu Unity, Ubuntu Studio, Edubuntu, Ubuntu Kylin, Xubuntu Minimal · ARM64: Ubuntu Desktop, Ubuntu Server
- **Ubuntu LTS** — Ubuntu Desktop LTS, Ubuntu Server LTS, Kubuntu LTS, Xubuntu LTS, Xubuntu Minimal LTS, Lubuntu LTS, Ubuntu Budgie LTS, Ubuntu Cinnamon LTS, Ubuntu Unity LTS, Ubuntu Studio LTS, Edubuntu LTS, Ubuntu Kylin LTS · ARM64: Ubuntu Desktop LTS, Ubuntu Server LTS
- **Zorin OS** — Core Edition, Education Edition, Lite

**General Purpose**

- **Debian** — Net Install, Live GNOME, Live KDE Plasma, Live Xfce, Live Cinnamon, Live MATE, Live LXQt, Live LXDE, Live Standard (Console), DVD-1 (offline installer), Debian Edu netinst, Live Debian Junior · ARM64: Net Install, DVD-1 (offline installer)
- **deepin** — Desktop · also for ARM64
- **Fedora** — Workstation (GNOME), KDE Plasma Desktop, Server (DVD), Server (Net Install), IoT, Everything (Net Install), CoreOS · also for ARM64
- **Fedora Atomic Desktops** — Silverblue (GNOME), Kinoite (KDE Plasma), Sway Atomic, Budgie Atomic, COSMIC Atomic · ARM64: Silverblue (GNOME), Kinoite (KDE Plasma), COSMIC Atomic
- **Fedora Labs** — Astronomy, Design Suite, Games, Jam, Python Classroom, Robotics Suite, Scientific, Security Lab · ARM64: Python Classroom, Scientific
- **Fedora Spins** — Xfce, Cinnamon, Budgie, COSMIC, MATE-Compiz, LXQt, LXDE, i3, Sway, Miracle, KDE Plasma Mobile, Sugar on a Stick · ARM64: Xfce, COSMIC, LXQt, i3, Miracle, KDE Plasma Mobile, Sugar on a Stick
- **GhostBSD** — MATE, Xfce
- **KDE Neon** — User Edition, Mobile Edition
- **Mageia** — Classic Installer (DVD), Live Edition (KDE Plasma), Live Edition (GNOME), Live Edition (Xfce), Network installer
- **MX Linux** — Xfce, Xfce AHS, KDE Plasma, Fluxbox
- **openSUSE Leap** — Leap (DVD), Leap (Net Install), Leap OEM self-install (KDE), Leap OEM self-install (GNOME), Leap Immutable (self-install) · ARM64: Leap (DVD), Leap (Net Install), Leap Immutable (self-install)
- **openSUSE Tumbleweed** — Tumbleweed (DVD), Tumbleweed Live (KDE Plasma), Tumbleweed Live (GNOME), Tumbleweed (Net Install), Tumbleweed Live (Xfce), Tumbleweed Rescue CD, MicroOS, Tumbleweed OEM self-install (KDE), Tumbleweed OEM self-install (GNOME) · ARM64: Tumbleweed (DVD), Tumbleweed Live (KDE Plasma), Tumbleweed Live (GNOME), Tumbleweed (Net Install), Tumbleweed Live (Xfce), Tumbleweed Rescue CD, MicroOS
- **Pardus** — Xfce, GNOME, Server
- **Solus** — Budgie, GNOME, Plasma, Xfce
- **Ultramarine Linux** — Plasma, GNOME, Xfce, Niri · also for ARM64
- **Vanilla OS** — Stable · also for ARM64

**Rolling Release**

- **Arch Linux** — Standard ISO, iPXE netboot (UEFI)
- **Artix Linux** — KDE Plasma (OpenRC), Xfce Edition (OpenRC), Base Edition (OpenRC), Cinnamon Edition (OpenRC), MATE Edition (OpenRC), LXQt Edition (OpenRC), LXDE Edition (OpenRC), Community GTK (OpenRC), Community Qt (OpenRC)
- **Artix Linux (dinit, runit, s6)** — Base Edition (runit), Base Edition (dinit), KDE Plasma (dinit), Xfce Edition (dinit), Cinnamon Edition (dinit), MATE Edition (dinit), LXQt Edition (dinit), LXDE Edition (dinit), Base Edition (s6)
- **EndeavourOS** — Standard
- **Manjaro** — KDE Plasma, GNOME, Xfce, KDE Plasma Minimal, GNOME Minimal, Xfce Minimal
- **Omarchy** — Standard · also for ARM64

**Enthusiast**

- **Chimera Linux** — GNOME, Plasma, Base · also for ARM64
- **Devuan** — Desktop Live, Net Install, Server, Minimal Live, Desktop (offline installer) · ARM64: Netboot Installer
- **Gentoo** — Minimal Install CD, LiveGUI · ARM64: Minimal Install CD
- **GNU Guix System** — Installer
- **NixOS** — Graphical Live Installer (GNOME), Minimal Console Edition · also for ARM64
- **Slackware** — Install DVD (64-bit)
- **Void Linux** — Base (glibc), Xfce (glibc), Base (musl), Xfce (musl) · also for ARM64

**Gaming & Performance**

- **Bazzite** — Desktop Edition (KDE Plasma), Desktop Edition (GNOME), Handheld Edition (Steam Deck / Ally), Handheld Edition (GNOME), NVIDIA Desktop (KDE Plasma), NVIDIA Open Desktop (KDE Plasma), NVIDIA Desktop (GNOME), NVIDIA Open Desktop (GNOME)
- **CachyOS** — Desktop Edition, Handheld Edition
- **Garuda Linux** — Dr460nized (KDE), Dr460nized Gaming Edition, GNOME Edition, KDE Lite, Xfce Edition, Cinnamon Edition, Mokka (KDE), Hyprland Edition, Sway Edition, i3 Edition, COSMIC
- **Nobara Project** — Desktop (KDE Plasma, Tessel or GNOME), Steam HTPC, Steam Handheld
- **PikaOS** — Full (Zoolander or KDE Plasma), Minimal (text installer)
- **SteamOS Recovery** — Steam Deck

**Media & Retro Gaming**

- **Batocera.linux** — x86-64
- **LibreELEC** — Generic PC

**Security & Privacy**

- **CAINE** — Live 64-bit
- **HackerOS** — LTS Edition, Official Edition, Cybersecurity Edition, Gaming Edition, Official: GNOME, Official: Xfce, NVIDIA
- **Kali Linux** — Installer, Net Install, Kali Purple, Live, Installer Everything, Live Everything · ARM64: Installer, Net Install, Live
- **Parrot OS** — Security Edition, Home Edition, Hack The Box Edition, Hyprland, LXQt, MATE · ARM64: Security Edition, Home Edition
- **PureOS** — GNOME, Plasma
- **Qubes OS** — Installer
- **Tails** — Standard ISO

**Server & Enterprise**

- **AlmaLinux OS** — Minimal Install, Full DVD, Boot (Net Install), Live GNOME, Live KDE, DVD (x86_64_v2), Minimal (x86_64_v2), Boot (x86_64_v2) · ARM64: Minimal Install, Full DVD, Boot (Net Install), Live GNOME, Live KDE
- **CentOS Stream** — DVD, Boot, GNOME Live, KDE Live, MAX Live, MIN Live · also for ARM64
- **FreeBSD** — Installer (disc1), Installer with packages (dvd1), Net Install (bootonly) · also for ARM64
- **IPFire** — Installer x86_64 · ARM64: Installer
- **openEuler** — LTS (DVD), LTS (Net Install), Innovation (DVD), Innovation (Net Install), DevStation, Edge (LTS), Embedded (UEFI) · ARM64: LTS (DVD), LTS (Net Install), Innovation (DVD), Innovation (Net Install), DevStation, Edge (LTS)
- **openmediavault** — Installer
- **OPNsense** — Live and Installer
- **Oracle Linux** — Full DVD, Boot · also for ARM64
- **Proxmox** — Virtual Environment, Backup Server, Mail Gateway, Datacenter Manager · ARM64: Virtual Environment
- **Rocky Linux** — DVD, Minimal, Boot, Live Workstation, Live Workstation Lite, Live KDE · also for ARM64
- **Talos Linux** — Bare metal (amd64) · ARM64: Bare metal
- **TrueNAS** — Community Edition
- **Univention Corporate Server** — Installer
- **XCP-ng** — Installer, Net Install

**Rescue & Diagnostics**

- **Clonezilla** — Alternative Stable (Ubuntu Base), Standard Stable (Debian Base)
- **Finnix** — Live
- **Foxclone** — Live
- **FreeDOS** — LiveCD (legacy BIOS)
- **GParted Live** — Live AMD64
- **Grml** — Full, Small · also for ARM64
- **Hiren's BootCD PE** — PE x64
- **hrmpf** — x86_64 · ARM64: Standard
- **MemTest86 (PassMark)** — Free
- **Memtest86+** — 64-bit, 64-bit (GRUB) · ARM64: Standard, GRUB
- **netboot.xyz** — Standard ISO, Secure Boot ISO, UEFI (.efi), UEFI SNP (.efi), Legacy ISO (no USB NIC drivers), Multiarch ISO (x86-64 and ARM64) · ARM64: Standard ISO, Secure Boot ISO, UEFI (.efi), UEFI SNP (.efi)
- **Rescuezilla** — Standard 64-bit
- **ShredOS** — Standard x86-64, Lite x86-64
- **Super GRUB2 Disk** — Hybrid (BIOS and UEFI), 64-bit UEFI, Legacy BIOS, 32-bit UEFI, Multiarch USB image (Secure Boot)
- **SystemRescue** — Live AMD64
- **UEFI Shell** — Shell

**Lightweight**

- **Alpine Linux** — Standard x86_64, Extended x86_64, Virtual x86_64, Xen x86_64 · ARM64: Standard, Virtual
- **antiX** — Full, Core
- **BunsenLabs Linux** — Openbox
- **MiniOS** — Standard, Toolbox, Ultra, Minimum
- **Puppy Linux** — BookwormPup64, FossaPup64, TrixiePup64, ResolutePup64 (Ubuntu 26.04), S15Pup64 (Slackware 15), VoidPup64, TrixiePup64 Retro (X11)
- **Q4OS** — KDE Plasma Live, Trinity Live, Install CD
- **Slax** — 64-bit
- **SparkyLinux** — Xfce Edition, KDE Plasma Edition, LXQt Edition, MATE Edition, MinimalGUI (Openbox), MinimalCLI
- **SparkyLinux Rolling** — Xfce, KDE Plasma, LXQt, MATE, MinimalGUI (Openbox), MinimalCLI, GameOver, Multimedia, Rescue, MinimalGUI (Labwc)
- **Tiny Core Linux** — CorePlus (x86), TinyCore (x86), CorePure64 (x86_64), TinyCorePure64 (x86_64), Core (x86)

**Windows**

- **Windows 10** — English (United States), English (International), Chinese (Simplified), Dutch, French, German, Italian, Japanese, Korean, Polish, Portuguese (Brazil), Russian, Spanish, Turkish, Ukrainian · also for ARM64
- **Windows 10 Enterprise** — English (United States), English (International), Chinese (Simplified), Dutch, French, German, Italian, Japanese, Korean, Polish, Portuguese (Brazil), Russian, Spanish, Turkish, Ukrainian · also for ARM64
- **Windows 11** — English (United States), English (International), Chinese (Simplified), Dutch, French, German, Italian, Japanese, Korean, Polish, Portuguese (Brazil), Russian, Spanish, Turkish, Ukrainian · also for ARM64
- **Windows 11 Enterprise** — English (United States), English (International), Chinese (Simplified), Dutch, French, German, Italian, Japanese, Korean, Polish, Portuguese (Brazil), Russian, Spanish, Turkish, Ukrainian · also for ARM64
- **Windows Server** — 2025, 2022, 2019

</details>

<!-- catalog:end -->

Images whose filename never changes between releases — Bazzite's `-stable`,
`netboot.xyz.iso`, anything `-latest` — download and update fine through the
catalog, but a copy already on a drive can't be told apart from an older one, so
those are never offered for adoption (see below).

Missing a project? Adding one is a small, well-trodden job — the
[CONTRIBUTING.md of VEIM-definitions](https://github.com/Cir0cuit/VEIM-definitions/blob/main/CONTRIBUTING.md)
on GitHub walks through it.

## Keeping the drive up to date

**Check All Updates** asks every project on the drive for its current release.
Rows read **Checking…** while they wait, then each one shows:

| | |
|---|---|
| **Up to date** | The version on the drive is what the project publishes now. |
| **Update to 44** | There is a newer release. The row's button names it, and pressing it downloads that release. **Update All** does so for every such row. |
| **Newer than the catalog's 43** | The drive holds a *later* release than VEIM can find — a beta you fetched yourself, say. Nothing is offered, because it would be a downgrade. |
| **No current release** | The project's download page couldn't be read just now: a mirror is down, or the page has changed. The ISO is fine to boot. VEIM says this instead of guessing, and the row says why. |
| **Check failed** | The project could not be reached. |
| **No longer in the catalog** | VEIM's catalog has dropped this edition. The ISO still boots; VEIM cannot update it. |

The line under the heading sums it up — *2 updates available*, or *all up to
date* — and any single row can be checked on its own. The answers are kept: open
the drive next week and they are still there, with their age. **Options → Check
for Updates When a Drive Opens** asks again by itself when they are more than six
hours old.

Above the list, the drive map shows the drive to scale: a block for each ISO,
as wide as its file and coloured like its logo, then the images VEIM doesn't
manage, everything else on the drive, what downloads in progress have written
so far and still need (hatched), and what is free.
Point at a block to see which ISO it is.

The update button downloads the new release and replaces the old one. The progress
shows on the row itself, with a **Cancel** button; when a mirror does not say how
big the file is, the row reads **size unknown** and
counts the megabytes received. The old ISO stays on the
drive and bootable until the new file has fully arrived, been verified and been
written out to the drive; only then is it swapped in and the old one removed.
What `ventoy.json` sets for the old ISO — persistence, auto install, a
password — goes over to the new one, and so does its `.vcfg`.

**Update All** leaves room to work with: updates that would fit only in their old
ISO's place wait until the others are done, and VEIM then asks about them in one
question.

### Keeping or skipping a version

The **⋯** menu on a row, also on right-click, has **Skip 45**, which hides that
one release, and **Keep This Version**, which holds the ISO where it is for as long
as it is ticked. **Update All** passes over both.

### Is this ISO still intact?

**Verify**, in the same menu, reads the ISO back from the drive and compares it
with the project's checksum or the one VEIM took when it arrived. A damaged ISO
is marked **Damaged** and can be downloaded again. **Verify All** is in the **⋯**
menu at the top of the page. A file whose size has changed since VEIM recorded it
is marked **File changed** without being asked.

### When a project changes its download page

How VEIM finds each project's current release - its *definitions* - is kept
in a [repository of its own](https://github.com/Cir0cuit/VEIM-definitions),
so a recipe a redesigned page has broken is fixed there rather than in a new
VEIM. Every time VEIM starts it asks whether newer definitions have been
published; when they have, it downloads them (about 190 KB), checks them
against their published SHA-256, and uses them from then on. Nothing to
install, nothing to click. Offline, or if a download cannot be used, VEIM
carries on with the definitions it has - at worst the ones it was installed
with. (Run from source, VEIM uses the `definitions/` checkout instead; see
below.)

### Keyboard

| | |
|---|---|
| `Ctrl+F` | Search the catalog, or filter the Downloaded page |
| `Ctrl+1`, `Ctrl+2`, `Ctrl+3` | Downloaded, x86-64 catalog, ARM64 catalog |
| `Ctrl+R` | Check All Updates |
| `Ctrl+U` | Update All |
| `F5` | Read the drive again |

On macOS, use Command instead of Ctrl.

## ISOs you already have

### On your computer

Drop image files on the VEIM window, or choose **Add File…** in the **⋯** menu at
the top of the Downloaded page.
VEIM copies ISO, WIM, IMG, VHD(X), `.vtoy` and `.efi` files onto the drive. An ISO
it recognises joins the list and is kept up to date; anything else goes to the
root of the drive, where Ventoy boots it. Your
original stays where it is, and nothing on the drive is overwritten.

### Already on the drive

Outside `Managed_ISOs/`, VEIM doesn't take ISOs over on sight. When it finds
files it recognises — named exactly the way the project itself names that
download — the library shows an **Adopt ISOs** button with a count, and you
decide.

<div align="center">

![Adopting ISOs](docs/images/adopt.png)

</div>

- **Adopt** — it joins the list, checked and updated like anything VEIM
  downloaded. A file anywhere else on the drive is moved into `Managed_ISOs/`,
  where VEIM keeps what it updates.
- **Leave alone** — VEIM stops asking about it. It stays in the
  **Not managed by VEIM** list below the library, where **Adopt** on its row
  changes your mind.
- Decide later — it comes up again next time.

A renamed, customised or unrecognised ISO is never adopted or updated: it
boots as usual. That's deliberate: a customised Clonezilla mistaken for the
official one would be "updated" — overwritten — at the next check.

### `Managed_ISOs/` holds only what VEIM manages

Whatever else turns up in `Managed_ISOs/` — left there by an earlier version
of VEIM, or dropped in by you — is sorted out when VEIM opens the drive, and
again whenever you come back to the VEIM window. An image VEIM recognises and
can update is adopted (one in a subfolder is moved up into `Managed_ISOs/`
first). A file that changed in the last minute is left for the next pass: it
may still be copying. Everything else — an image it does not recognise or
that you chose to leave alone, any other file, any folder of your own — moves
to the root of the drive, where Ventoy boots it just the same. A file of the
same name already in the root is never overwritten: the newcomer becomes
`name (2).iso`. A dialog then lists each file, what was done with it and why.
Downloads in progress are left alone.

### Images VEIM doesn't manage

Ventoy searches the whole drive, so everything else it boots — ISO, WIM,
IMG, VHD(X), `.vtoy` and `.efi` files, in the root or any folder — is listed
under **Not managed by VEIM**, below the library and on the drive map, where
it is. Folders Ventoy skips (trash folders, any holding a `.ventoyignore`)
are skipped here too. VEIM never checks or updates these, but each row can:

- **Adopt** — shown when VEIM recognises the file, as in the dialog above.
- **Menu Name…** — set the name Ventoy's boot menu shows, written to
  `ventoy/ventoy.json`. Only for files VEIM does not recognise or that you
  chose to leave alone: everything VEIM manages is named for what it is —
  distro, edition and version, such as `Linux Mint Cinnamon 22.3` — and renamed
  with each update.
- **Delete** — remove it from the drive, after asking.

**Remove** on any row of the Downloaded page asks which you mean: **Delete File**, or
**Keep File, Stop Managing**. A kept file moves to the drive root and keeps
booting; VEIM simply stops checking it. That's also the way out for an ISO
adopted by mistake.

### The same ISOs on another drive

**Save List…** in the **⋯** menu at the top of the Downloaded page writes the
editions on this drive to a file.
**Download from List…** reads that file, or the `veim_inventory.json` of another
drive, shows what is in it, and downloads the ones you tick in their current
release.

## Downloads you can rely on

- **Queued.** One download runs at a time and the rest wait in line; **Options
  → Downloads at Once** allows up to four, for a drive that is an SSD. The sidebar
  and the window's title show how far all of them are together. VEIM asks the
  system not to go to sleep while they run.
- **Resumable.** Downloads stream to a `.part` file. If the connection drops,
  VEIM waits and reconnects — 2, 5, 10, then 20 seconds, with the countdown
  shown on the row — and resumes from where it stopped. A link that keeps
  dropping but keeps delivering is never given up on; only four retries in a
  row that get nowhere end in a failure. **Pause** keeps what has arrived, and
  so does closing VEIM: the next time you open the drive, the row reads
  **Interrupted at 63%** and offers **Resume** and **Discard**. Only **Cancel**
  and **Discard** throw the partial file away. VEIM resumes only when the mirror still has the
  same file, and starts over when it does not.
- **Verified.** Where a project publishes a SHA-256, the finished file is
  checked before it becomes a `.iso`. A mismatch is deleted, and the row tells
  you. Where none is published, VEIM checks that what arrived is a disk image
  and not a web page.
- **Written out.** An ISO counts as finished once the system has written it to
  the drive, not once the last byte has left the network.
- **Space-checked.** Free space is confirmed before a single byte is written,
  counting what the downloads already running still have to write, so several
  at once cannot overfill the drive between them. The drive
  map and the sidebar gauge show that space as spoken for, and re-read the
  drive every couple of seconds while anything is downloading. When an update
  would fit only in the old ISO's place, VEIM asks before deleting the old one
  first — and says plainly that a download that then fails leaves neither on
  the drive. A FAT32 drive cannot hold files of 4 GB or more; VEIM says so
  before it downloads one.
- **Always the current release.** VEIM never downloads from a URL it
  remembered. Every transfer starts by reading the project's own release page
  at that moment and taking its current release — the newest by version
  number, never a hardcoded folder, never an older release that happened to be
  reachable when the current one wasn't. Where a project keeps a `latest` link
  pointed at its release (NixOS, Garuda), VEIM follows it to the versioned file
  and records that version. That is what stops a
  "latest" ISO quietly being two years old.
- **Bootable as delivered.** Some projects publish their image compressed
  (`.zip`, `.gz`, `.xz` or `.bz2`). VEIM unpacks it in memory while it arrives,
  so the drive needs room for the image only. Such a download survives a lost
  connection, but cannot be paused, and starts over after VEIM was closed.
- **BitTorrent where there is no other way.** Kali Linux publishes its Live and
  Everything images by BitTorrent only. VEIM asks before the first such
  download: while it runs, others who share the image can see your IP address,
  and VEIM passes parts of it on to them. That ends with the download. VEIM opens
  no port for it. While it runs, the download takes up to the size of the image
  on your computer's disk as well, or about 2 GB when there is less free. The
  finished image is checked against the project's SHA-256 like any other. On
  macOS this needs version 15 or newer.

### Windows 11 and 10

| Entry | Editions in the ISO |
|---|---|
| **Windows 11**, **Windows 10** | Home, Pro, Education |
| **Windows 11 Enterprise**, **Windows 10 Enterprise** | Enterprise, Education, Pro, for volume licences |
| **Windows Server** | Standard and Datacenter, with or without a desktop |

Setup asks which edition to install. Activating it takes a licence for it, as
always.

Windows Server is Microsoft's evaluation image, which runs for 180 days. A licence
turns an installed one into the full version:
`DISM /online /Set-Edition:ServerStandard /ProductKey:<key> /AcceptEula`, or
`ServerDatacenter`.
[Microsoft's guide](https://learn.microsoft.com/windows-server/get-started/upgrade-conversion-options)
has the conditions.

For Windows 11 and 10, VEIM makes the ISO out of the files that Microsoft's own
Media Creation Tool downloads, and checks them against Microsoft's checksum. Those
for Windows 11 are renewed every month with that month's updates, and then VEIM
offers an update.

It takes three steps, with one bar for all of them: downloading, making the ISO on
your computer, and copying it to the drive. The last two take a few minutes. While
it lasts, Windows 11 needs about 16 GB of free space on your computer. If you pause
it or close VEIM, what has been downloaded stays for a week.

A Windows ISO you downloaded from
[Microsoft's page](https://www.microsoft.com/software-download/) can be dropped on
the VEIM window. It is recognised by its name and kept up to date as well.

## On the drive

| | |
|---|---|
| `Managed_ISOs/` | The ISOs VEIM downloads and updates, and nothing else, plus `veim_inventory.json`: what each file is, which version, and which files you asked to be left alone. Delete the JSON and you lose only the list — the ISOs stay on the drive, recognised ones are adopted again, any it cannot recognise by name move to the drive root, and ISOs you left alone are offered again. Unfinished downloads and copies are here too, in files ending in `.part`, and so is `veim_notes.part`, a second copy of what you said about an ISO, such as Keep This Version. A checksum file (`.sha256` and the like) beside a managed ISO stays with it until an update replaces the ISO. |
| `ventoy/ventoy.json` | VEIM writes menu names here, and when it moves a file it updates the entries that name it — persistence, auto install, password and the rest — so they follow. If the file has an `image_list`, which hides every image it does not name, VEIM asks whether to add new ISOs to it. Every other setting in the file is left as it is. Earlier versions of VEIM pointed Ventoy at `Managed_ISOs/` alone and wrote a default theme; opening a drive with this version takes both out again — a search root or theme you set yourself stays. |

Apart from files you add yourself, VEIM writes nowhere else on the drive. On your
computer it keeps its settings, the log, the definitions, the answers of the last checks
and the working files of unfinished Windows and BitTorrent downloads in
`%LOCALAPPDATA%\VEIM`, `~/.local/share/VEIM` or
`~/Library/Application Support/VEIM`. The Windows uninstaller removes that
folder.

## Troubleshooting

**Downloads are slow, or get slower and slower.** Leave **Options → Downloads at
Once** at 1 for a USB stick. Several downloads make it switch between files, which
can bring it down to 1 or 2 MB/s. More than one at a time is for SSDs. A stick also
slows down after many gigabytes in a row and when it gets hot: pause the downloads
and let it cool down. If it is still slow, the mirror may be: VEIM downloads from
each project's official mirror, and some are simply busier than others.

**"Connection lost, retrying in 10 s (3 of 4)."** The link dropped. VEIM waits and
reconnects on its own — 2, 5, 10, then 20 seconds — and resumes from where it
stopped. A download only fails after four retries in a row that get
nowhere. If it does, press **Try Again**: the partial file is still there and the
transfer resumes from it.

**"Damaged data was received."** HTTPS noticed that what arrived is not what the
mirror sent. VEIM normally goes on at once, without a word; this shows only when
hardly anything gets through intact. The cause is on the way to you: the router,
the network or the line. Try another network.

**"No current release."** VEIM could not read that project's download page
just now — a mirror is down, or the page has changed. The ISO on your drive is
fine to boot. Try again later; if it stays that way for days, the recipe
probably needs updating for a redesigned page — please
[open an issue](https://github.com/Cir0cuit/VEIM/issues). The fix arrives
by itself the next time VEIM starts, with no new VEIM to install.

**"Not enough space on the drive."** The figure counts what the downloads
already running still have to write, so a drive that looks half empty can be
fully spoken for. Wait for them to finish, or cancel one. For an update that
would fit only in the old ISO's place, VEIM offers to delete the old one
first — read that dialog before accepting it.

**Microsoft refuses the download, or its download check cannot be reached.** Run
from source without [wimlib](https://wimlib.net/), VEIM asks Microsoft's download
page for the finished ISO. Whoever asks too often is refused for a day or
more. VEIM also has to reach `vlscppe.microsoft.com` and `ov-df.microsoft.com`,
which DNS filters often block. Installing wimlib avoids both.

**"Nobody who shares this ISO is sending it right now."** A download by
BitTorrent found nobody to get it from, or your network does not allow BitTorrent.
What has arrived is kept; try again later, or on another network.

**A download failed its checksum.** The file was deleted on purpose: what
arrived did not match what the project published, and a corrupt ISO fails at
boot in far more confusing ways. Download it again. If it fails twice, try
another network: some connections damage what passes through them. If it fails
there too, the mirror is serving a bad file; that usually fixes itself.

**The drive is not in the list.** Only mounted drives are offered; where the
system does not mount a USB drive by itself, mount it first. The disk your system
runs from is left out. **Browse Folder…** opens any folder. A "small partition"
warning means you picked Ventoy's EFI partition; choose the large one.

**"There is no Ventoy on this drive."** It has no Ventoy partition, so nothing on
it will boot. Install Ventoy on it first,
[from its own site](https://www.ventoy.net/); that erases the drive.

**A row says "Not in the boot menu".** A setting in your own `ventoy.json` keeps
Ventoy from listing that ISO: an `image_list` that does not name it, an
`image_blacklist` that does, or a search folder or depth that leaves it out. For an
`image_list`, **Add to Boot Menu** in the row's **⋯** menu adds it.

**An ISO I copied on isn't offered for adoption.** VEIM adopts only a file
named exactly the way the project publishes it — that is how it knows which
version you have. A renamed or customised ISO, or one from a project not in
the catalog, is left alone on purpose. Images whose filename never changes
(`netboot.xyz.iso`, Bazzite's `-stable`) can't be told apart from older
copies, so they are never adopted either; downloading them through the
catalog instead gives VEIM a version to track.

**The boot menu suddenly shows ISOs from all over the drive.** Earlier
versions of VEIM told Ventoy to look in `Managed_ISOs/` only, which hid
everything else. This version takes that out when it opens the drive, so
Ventoy is back to its own default of searching everywhere. Anything you don't
want in the menu, delete it — or keep it in a folder holding a file named
`.ventoyignore`, which Ventoy skips.

**I edited `ventoy.json` by hand. Will VEIM keep my aliases?** Yes, except for
the ISOs VEIM manages: those are always named for the distro, edition and
version. Every other alias is kept as you wrote it, and follows its file when
VEIM moves one. VEIM drops an alias only when you delete its file with
**Delete**, or when it points into `Managed_ISOs/` at a file that is gone. It
reads the file afresh before each change, so edits made while it is open
survive. A `ventoy.json` VEIM cannot read is never written
over; fix it, and menu names work again.

**Something else went wrong.** **Options → Open Log Folder** shows `veim.log`. It
says what VEIM asked for, what it got back, and why it stopped. **Options →
Report a Problem** opens a new issue on GitHub with the versions filled in;
attach the log to it.

## Themes

Eight themes, picked from **Theme** at the bottom of the sidebar — or **Match
System**, which uses Clean Light or Dark Modern to match your desktop, and
switches when the desktop does.

<div align="center">

<table>
<tr><td align="center"><img src="docs/images/theme-dark-modern.png" alt="Dark Modern"><br><sub>Dark Modern</sub></td><td align="center"><img src="docs/images/theme-amoled-black.png" alt="Amoled Black"><br><sub>Amoled Black</sub></td></tr>
<tr><td align="center"><img src="docs/images/theme-gruvbox-dark.png" alt="Gruvbox Dark"><br><sub>Gruvbox Dark</sub></td><td align="center"><img src="docs/images/theme-cyberpunk.png" alt="Cyberpunk"><br><sub>Cyberpunk</sub></td></tr>
<tr><td align="center"><img src="docs/images/theme-nord.png" alt="Nord"><br><sub>Nord</sub></td><td align="center"><img src="docs/images/theme-dracula.png" alt="Dracula"><br><sub>Dracula</sub></td></tr>
<tr><td align="center"><img src="docs/images/theme-solarized-light.png" alt="Solarized Light"><br><sub>Solarized Light</sub></td><td align="center"><img src="docs/images/theme-clean-light.png" alt="Clean Light"><br><sub>Clean Light</sub></td></tr>
</table>

</div>

## Run from source

Python 3.10 or newer; with 3.14 or newer, the images that need BitTorrent (Kali
Live and Everything) are not listed. Use a virtual environment: most Linux distributions
refuse a system-wide `pip install` ("externally-managed-environment").

```bash
git clone --recurse-submodules https://github.com/Cir0cuit/VEIM
cd VEIM
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

VEIM makes the Windows 11 and 10 ISOs with the C library
[wimlib](https://wimlib.net/). Without it, Windows 11, and Windows 10 for x86-64,
come from Microsoft's download page, and the Enterprise entries and Windows 10 for
ARM64 are not listed. `python packaging/wimlib.py` puts wimlib in place; on Linux and macOS it builds it, which takes a
C compiler, `make` and `pkg-config`.

A source checkout runs the definitions in its `definitions/` submodule rather
than downloading them. `git submodule update --remote definitions` brings them
up to the latest.

On Linux, Qt needs a few X11 libraries that some desktops leave out. Without
them it stops with `Could not load the Qt platform plugin "xcb"`:

```bash
# Debian, Ubuntu, Linux Mint, Pop!_OS
sudo apt install python3-venv libxcb-cursor0 libxcb-icccm4 libxcb-image0 \
    libxcb-keysyms1 libxcb-render-util0 libxkbcommon-x11-0 libegl1

# Fedora
sudo dnf install xcb-util-cursor xcb-util-wm xcb-util-image \
    xcb-util-keysyms xcb-util-renderutil libxkbcommon-x11

# Arch, Manjaro, EndeavourOS
sudo pacman -S xcb-util-cursor xcb-util-wm xcb-util-image \
    xcb-util-keysyms xcb-util-renderutil libxkbcommon-x11
```

`QT_DEBUG_PLUGINS=1 python main.py` names any other library that is missing.
[CONTRIBUTING.md](CONTRIBUTING.md) covers the test suite, the code layout,
adding a distribution or a theme, and how the installers are built.

## License

MIT — see [LICENSE](LICENSE).

Distribution names and logos are trademarks of their respective projects and
are used only to identify them. The rendered logos are in
[`src/assets/icons/`](src/assets/icons/); if you fork and redistribute VEIM,
check each project's trademark policy.
